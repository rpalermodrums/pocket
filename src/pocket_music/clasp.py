# SPDX-License-Identifier: AGPL-3.0-only
"""Clasp: Pocket's thin local loopback gateway boundary (pocket.clasp/v1).

Clasp gives focused official and community micro-applications one explicit,
schema-validated local boundary to Pocket without importing internal Python
modules or bypassing workspace scoping, attribution or error contracts.

Security boundary: Clasp binds strictly to ``127.0.0.1``, validates ``Host``,
``Origin`` and ``Sec-Fetch-Site`` headers, requires a per-process CSRF token
(for same-origin browser apps) or bearer token (for local clients) on every
provider call, scopes every filesystem path strictly inside authorized
workspace roots and returns ``pocket.error/v3`` envelopes on every refusal.
It protects the local browser and app boundary; it is not an OS sandbox against
another local process running under the same user account.
"""
from __future__ import annotations

import copy
import hmac
import json
import os
import re
import secrets
import signal
import stat
import sys
import threading
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .capabilities import capabilities_list
from .clasp_schemas import (
    ProviderSpec,
    SchemaValidationError,
    build_provider_registry,
    validate_provider_arguments,
)
from .error_contracts import SCHEMA_V3, error_envelope
from .errors import PocketError
from .loopback import RequestRefused, read_json

SCHEMA = "pocket.clasp/v1"
RESULT_SCHEMA = "pocket.clasp-result/v1"
APP_MANIFEST_SCHEMA = "pocket.clasp-app/v1"
# Budget for base64-encoded 15 MiB scratch WAV (~20 MiB base64) plus JSON request envelope.
DEFAULT_MAX_BODY_BYTES = 22 * 1024 * 1024
MAX_AUDIT_ENTRIES = 200
MAX_LISTING_ENTRIES = 500
MAX_LISTING_DEPTH = 4

CLASP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; media-src 'self'; "
    "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)

_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_RANGE_RE = re.compile(r"^bytes=(\d{0,18})-(\d{0,18})$")
_ABS_PATH_RE = re.compile(r"(?<![\w.>-])/[^\s'\"`<>()\[\]{}]+")

_PATH_EXACT_KEYS = frozenset({
    "path",
    "paths",
    "source",
    "source_als",
    "saved_als",
    "roots",
    "plugin_roots",
    "aural_path_a",
    "aural_path_b",
    "python_executable",
    "executable",
})
_PATH_SUFFIXES = ("_path", "_paths", "_dir", "_dirs", "_root", "_roots", "_file", "_files", "_executable")
_WRITE_DEST_KEYS = frozenset({
    "output_dir",
    "output_path",
    "json_out_path",
    "promotion_dir",
    "bridge_dir",
    "runtime_dir",
    "aural_work_dir",
})
_CONDITIONAL_WRITE_KEYS = frozenset({"store_root", "note_store_root", "session_dir"})

_AUDIO_EXTENSIONS = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
}
_WORKSPACE_FILE_KINDS = {
    ".aural": "aural",
    ".wav": "audio",
    ".flac": "audio",
    ".ogg": "audio",
    ".mp3": "audio",
    ".m4a": "audio",
    ".aif": "audio",
    ".aiff": "audio",
    ".mid": "midi",
    ".midi": "midi",
    ".als": "live_set",
    ".musicxml": "score",
    ".xml": "score",
    ".abc": "score",
    ".json": "json",
}
_STATIC_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ttf": "font/ttf",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

_WEB_ROOT = Path(__file__).parent / "web" / "clasp"
_ACTIVE_CLASP_ROOTS: ContextVar[tuple[str, ...] | None] = ContextVar("_ACTIVE_CLASP_ROOTS", default=None)


def enforce_clasp_read_path(path: str | Path, *, field_name: str = "manifest path") -> Path:
    """Confine manifest-referenced filesystem reads strictly to authorized Clasp workspaces when active."""
    raw = str(path)
    if not raw or "\x00" in raw:
        raise PocketError(f"Invalid empty or NUL path for '{field_name}'", code="invalid_arguments")
    resolved_str = os.path.realpath(os.path.normpath(os.path.expanduser(raw)))
    active_roots = _ACTIVE_CLASP_ROOTS.get()
    if active_roots is not None and not any(
        resolved_str == root or resolved_str.startswith(root + os.sep) for root in active_roots
    ):
        raise ClaspRefusal(
            403,
            "invalid_arguments",
            f"Manifest-referenced path '{field_name}' escapes authorized Clasp workspace",
            hint="Keep all manifest-referenced audio and render files inside an authorized Clasp workspace.",
        )
    return Path(resolved_str)


class ClaspRefusal(Exception):
    """A structured gateway refusal translated directly into pocket.error/v3."""

    def __init__(self, status: int, code: str, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.hint = hint


@dataclass(frozen=True)
class ClaspWorkspace:
    """One authorized root directory visible through Clasp."""

    alias: str
    root: Path
    read_only: bool = False


@dataclass(frozen=True)
class ClaspAppMount:
    """One mounted static micro-application served on Clasp's loopback origin."""

    app_id: str
    title: str
    description: str
    root: Path
    entry: str = "index.html"
    builtin: bool = False
    version: str = "0.1.0"
    domains: tuple[str, ...] = ()
    badge: str = ""


@dataclass(frozen=True)
class ClaspConfig:
    """Immutable runtime configuration for a Clasp gateway instance."""

    workspaces: tuple[ClaspWorkspace, ...]
    read_only: bool = False
    allowed_domains: tuple[str, ...] | None = None
    allowed_providers: tuple[str, ...] | None = None
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    actor_kind_policy: Literal["any", "human_only", "agent_only"] = "any"
    app_mounts: tuple[ClaspAppMount, ...] = ()
    include_builtin_apps: bool = True
    enable_test_tap: bool = False
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    bearer_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    agent_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))


def parse_workspace_spec(spec: str, index: int = 0) -> ClaspWorkspace:
    """Parse ``[alias=]path[:ro]`` into a validated ``ClaspWorkspace``."""
    raw = spec.strip()
    if not raw:
        raise PocketError("Workspace specification must not be empty", code="invalid_arguments")
    read_only = False
    if raw.endswith(":ro"):
        read_only = True
        raw = raw[:-3]
    if "=" in raw:
        alias, path_text = raw.split("=", 1)
        alias = alias.strip().lower()
    else:
        path_text = raw
        alias = "default" if index == 0 else f"workspace-{index}"
    if not _ALIAS_RE.match(alias):
        raise PocketError(
            f"Invalid workspace alias '{alias}': use lowercase letters, digits, '-' or '_'",
            code="invalid_arguments",
        )
    root = Path(path_text).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise PocketError(
            f"Authorized workspace '{alias}' must already exist as a directory",
            code="io_error",
            hint="Create the workspace directory before starting Clasp, or point --workspace at an existing folder.",
        )
    return ClaspWorkspace(alias=alias, root=root, read_only=read_only)


def load_app_mount(app_id: str, directory: str | Path, *, builtin: bool = False) -> ClaspAppMount:
    """Validate and load a static micro-app directory (optional manifest.json)."""
    clean_id = app_id.strip().lower()
    if not _ALIAS_RE.match(clean_id):
        raise PocketError(
            f"Invalid app id '{app_id}': use lowercase letters, digits, '-' or '_'",
            code="invalid_arguments",
        )
    root = Path(directory).expanduser().resolve()
    if not root.is_dir():
        raise PocketError(f"App directory for '{clean_id}' does not exist", code="io_error")
    title = clean_id.replace("-", " ").title()
    description = "Mounted Clasp micro-application."
    entry = "index.html"
    version = "0.1.0"
    domains: tuple[str, ...] = ()
    badge = "Official" if builtin else "Community"

    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        if manifest_path.is_symlink() or not manifest_path.resolve().is_relative_to(root):
            raise PocketError(f"App manifest for '{clean_id}' escapes its directory", code="invalid_arguments")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise PocketError(f"Invalid manifest.json for app '{clean_id}': {err}", code="invalid_arguments") from err
        if not isinstance(manifest, dict):
            raise PocketError(f"manifest.json for '{clean_id}' must be a JSON object", code="invalid_arguments")
        schema = manifest.get("schema")
        if schema is not None and schema != APP_MANIFEST_SCHEMA:
            raise PocketError(
                f"Unsupported app manifest schema '{schema}' (expected '{APP_MANIFEST_SCHEMA}')",
                code="unsupported_profile",
            )
        if isinstance(manifest.get("title"), str) and manifest["title"].strip():
            title = manifest["title"].strip()
        if isinstance(manifest.get("description"), str):
            description = manifest["description"].strip()
        if isinstance(manifest.get("entry"), str) and manifest["entry"].strip():
            entry = manifest["entry"].strip().lstrip("/")
        if isinstance(manifest.get("version"), str) and manifest["version"].strip():
            version = manifest["version"].strip()
        if isinstance(manifest.get("badge"), str) and manifest["badge"].strip():
            badge = manifest["badge"].strip()
        raw_domains = manifest.get("domains")
        if isinstance(raw_domains, list) and all(isinstance(d, str) for d in raw_domains):
            domains = tuple(raw_domains)

    entry_file = (root / entry).resolve()
    if not entry_file.is_relative_to(root) or not entry_file.is_file():
        raise PocketError(
            f"App '{clean_id}' entry file '{entry}' must exist inside the app directory",
            code="io_error",
        )
    return ClaspAppMount(
        app_id=clean_id,
        title=title,
        description=description,
        root=root,
        entry=entry,
        builtin=builtin,
        version=version,
        domains=domains,
        badge=badge,
    )


def discover_apps_dir(directory: str | Path, *, builtin: bool = False) -> tuple[ClaspAppMount, ...]:
    """Discover every static micro-app folder (containing index.html) inside ``directory``."""
    root = Path(directory).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise PocketError(
            "Apps directory must already exist as a folder",
            code="io_error",
            hint="Pass --apps-dir pointing to an existing folder containing micro-app subdirectories.",
        )
    mounts: list[ClaspAppMount] = []
    for child in sorted(root.iterdir()):
        if child.name.startswith(".") or child.is_symlink():
            continue
        if child.is_dir() and (child / "index.html").is_file():
            mounts.append(load_app_mount(child.name, child, builtin=builtin))
    return tuple(mounts)


def discover_builtin_apps() -> tuple[ClaspAppMount, ...]:
    """Discover built-in official micro-apps shipped under ``web/clasp/apps/``."""
    apps_dir = _WEB_ROOT / "apps"
    if not apps_dir.is_dir():
        return ()
    return discover_apps_dir(apps_dir, builtin=True)


def _is_path_key(key: str) -> bool:
    return key in _PATH_EXACT_KEYS or key.endswith(_PATH_SUFFIXES) or "_path_" in key


def _sanitize_error_message(message: str, workspaces: tuple[ClaspWorkspace, ...]) -> str:
    """Replace workspace prefixes with opaque aliases and redact stray host paths."""
    cleaned = message
    for ws in sorted(workspaces, key=lambda item: len(str(item.root)), reverse=True):
        cleaned = cleaned.replace(str(ws.root), f"<workspace:{ws.alias}>")
    cleaned = _ABS_PATH_RE.sub("<path>", cleaned)
    return cleaned


def _http_status_for_error(code: str, exc: Exception) -> int:
    if isinstance(exc, FileNotFoundError):
        return 404
    if isinstance(exc, FileExistsError):
        return 409
    if code in ("idempotency_conflict", "request_not_complete", "stale_revision"):
        return 409
    if code in ("unsupported_profile", "locked_field"):
        return 422
    return 400


class ClaspGateway:
    """Stateful coordinator for one Clasp loopback server."""

    def __init__(self, config: ClaspConfig):
        if not config.workspaces:
            raise PocketError(
                "Clasp requires at least one authorized workspace directory",
                code="invalid_arguments",
                hint="Pass --workspace /path/to/folder when starting Clasp.",
            )
        seen_aliases: set[str] = set()
        for ws in config.workspaces:
            if ws.alias in seen_aliases:
                raise PocketError(f"Duplicate workspace alias '{ws.alias}'", code="invalid_arguments")
            seen_aliases.add(ws.alias)

        mounts: dict[str, ClaspAppMount] = {}
        if config.include_builtin_apps:
            for m in discover_builtin_apps():
                mounts[m.app_id] = m
        for m in config.app_mounts:
            if m.app_id in mounts:
                raise PocketError(f"Duplicate app id '{m.app_id}'", code="invalid_arguments")
            mounts[m.app_id] = m

        self.config = config
        self.workspaces_by_alias = {ws.alias: ws for ws in config.workspaces}
        self.default_workspace = config.workspaces[0]
        self.app_mounts = mounts
        self.providers: dict[str, ProviderSpec] = build_provider_registry()
        self._audit_lock = threading.Lock()
        self._audit: deque[dict[str, Any]] = deque(maxlen=MAX_AUDIT_ENTRIES)

    def _provider_policy(self, spec: ProviderSpec) -> tuple[bool, str | None]:
        if self.config.read_only and not spec.read_only:
            return False, "Gateway is running in read-only mode"
        if self.config.allowed_providers is not None and spec.name not in self.config.allowed_providers:
            return False, "Provider is not in this Clasp gateway's allowlist"
        if (
            self.config.allowed_domains is not None
            and spec.domain not in self.config.allowed_domains
            and spec.name != "capabilities_list"
        ):
            return False, f"Domain '{spec.domain}' is not enabled on this Clasp gateway"
        return True, None

    def info(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "package_version": __version__,
            "error_schema": SCHEMA_V3,
            "read_only": self.config.read_only,
            "actor_kind_policy": self.config.actor_kind_policy,
            "allowed_domains": list(self.config.allowed_domains) if self.config.allowed_domains is not None else None,
            "allowed_providers": (
                list(self.config.allowed_providers) if self.config.allowed_providers is not None else None
            ),
            "workspaces": [
                {"alias": ws.alias, "label": ws.root.name or ws.alias, "read_only": ws.read_only}
                for ws in self.config.workspaces
            ],
            "default_workspace": self.default_workspace.alias,
            "provider_count": len(self.providers),
            "test_tap_enabled": self.config.enable_test_tap,
            "apps": [
                {
                    "app_id": m.app_id,
                    "title": m.title,
                    "description": m.description,
                    "url": f"/apps/{m.app_id}/",
                    "version": m.version,
                    "builtin": m.builtin,
                    "badge": m.badge,
                    "domains": list(m.domains),
                }
                for m in self.app_mounts.values()
            ],
        }

    def capabilities(self, *, domain: str | None = None, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        try:
            result = capabilities_list(domain=domain, limit=limit, cursor=cursor)
        except (PocketError, ValueError, TypeError) as exc:
            env = error_envelope(exc, version="v3")
            raise ClaspRefusal(
                _http_status_for_error(env["code"], exc),
                env["code"],
                _sanitize_error_message(env["message"], self.config.workspaces),
                hint=env.get("hint"),
            ) from exc
        annotated = copy.deepcopy(result)
        for entry in annotated.get("capabilities", []):
            name = entry.get("public_tool") or entry.get("name")
            spec = self.providers.get(name) if isinstance(name, str) else None
            if spec is not None:
                allowed, reason = self._provider_policy(spec)
                entry["gateway_allowed"] = allowed
                if reason is not None:
                    entry["gateway_reason"] = reason
        annotated["clasp_schema"] = SCHEMA
        return annotated

    def list_providers(self, *, domain: str | None = None, read_only: bool | None = None) -> dict[str, Any]:
        items = []
        domains = sorted({spec.domain for spec in self.providers.values()})
        for spec in self.providers.values():
            if domain is not None and spec.domain != domain:
                continue
            if read_only is not None and spec.read_only != read_only:
                continue
            allowed, reason = self._provider_policy(spec)
            items.append({
                "name": spec.name,
                "domain": spec.domain,
                "operation": spec.operation,
                "read_only": spec.read_only,
                "requires_request_id": spec.requires_request_id,
                "description": spec.description,
                "gateway_allowed": allowed,
                **({"gateway_reason": reason} if reason is not None else {}),
            })
        return {
            "schema": "pocket.clasp-providers/v1",
            "total": len(items),
            "domains": domains,
            "providers": items,
        }

    def provider_detail(self, name: str) -> dict[str, Any]:
        spec = self.providers.get(name)
        if spec is None:
            raise ClaspRefusal(
                404,
                "invalid_request",
                f"Unknown Pocket provider '{name}'",
                hint="Call GET /clasp/v1/providers to list available provider names.",
            )
        allowed, reason = self._provider_policy(spec)
        return {
            "schema": "pocket.clasp-provider/v1",
            "name": spec.name,
            "domain": spec.domain,
            "operation": spec.operation,
            "read_only": spec.read_only,
            "requires_request_id": spec.requires_request_id,
            "description": spec.description,
            "gateway_allowed": allowed,
            **({"gateway_reason": reason} if reason is not None else {}),
            "input_schema": spec.input_schema,
        }

    def _resolve_workspace(self, alias: str | None) -> ClaspWorkspace:
        if alias is None:
            return self.default_workspace
        if not isinstance(alias, str) or alias not in self.workspaces_by_alias:
            raise ClaspRefusal(
                400,
                "invalid_arguments",
                f"Unknown workspace alias '{alias}'",
                hint="Choose one of the workspace aliases reported by GET /clasp/v1/info.",
            )
        return self.workspaces_by_alias[alias]

    def _scope_single_path(
        self,
        raw: str,
        default_ws: ClaspWorkspace,
        *,
        is_write_dest: bool,
        field_name: str,
    ) -> str:
        if not raw or "\x00" in raw:
            raise ClaspRefusal(
                400,
                "invalid_arguments",
                f"Path argument '{field_name}' must be a non-empty valid path",
                hint="Supply a relative path inside your authorized Clasp workspace.",
            )
        if os.path.isabs(raw):
            resolved_str = os.path.realpath(os.path.normpath(raw))
        else:
            default_root_str = os.path.realpath(str(default_ws.root))
            resolved_str = os.path.realpath(os.path.normpath(os.path.join(default_root_str, raw)))
            if not (resolved_str == default_root_str or resolved_str.startswith(default_root_str + os.sep)):
                raise ClaspRefusal(
                    403,
                    "invalid_arguments",
                    f"Path argument '{field_name}' escapes authorized Clasp workspace",
                    hint="Supply paths strictly inside an authorized Clasp workspace root.",
                )

        # Check every authorized workspace containing this path so an overlapping
        # read-only mount inside a writable parent can never be bypassed.
        containing: list[ClaspWorkspace] = []
        for ws in self.config.workspaces:
            ws_root_str = os.path.realpath(str(ws.root))
            if resolved_str == ws_root_str or resolved_str.startswith(ws_root_str + os.sep):
                containing.append(ws)

        if not containing:
            raise ClaspRefusal(
                403,
                "invalid_arguments",
                f"Path argument '{field_name}' escapes authorized Clasp workspace",
                hint="Supply paths strictly inside an authorized Clasp workspace root.",
            )
        if is_write_dest:
            if self.config.read_only:
                raise ClaspRefusal(
                    403,
                    "unsupported_profile",
                    f"Gateway is running in read-only mode; cannot write '{field_name}'",
                    hint="Omit optional write output paths or restart Clasp without --read-only.",
                )
            ro_matches = [ws for ws in containing if ws.read_only]
            if ro_matches:
                raise ClaspRefusal(
                    403,
                    "unsupported_profile",
                    f"Workspace '{ro_matches[0].alias}' is mounted read-only; cannot write '{field_name}'",
                    hint="Target a writable workspace alias or restart Clasp without ':ro' on that workspace.",
                )
        return resolved_str

    def _scope_value(
        self,
        value: Any,
        key: str,
        default_ws: ClaspWorkspace,
        spec: ProviderSpec,
    ) -> Any:
        if value is None:
            return None
        if (key == "executable" or key.endswith("_executable")) and isinstance(value, str):
            param = spec.signature.parameters.get(key)
            default_exec = param.default if (param is not None and isinstance(param.default, str)) else None
            if default_exec is not None and value == default_exec:
                return value
            raise ClaspRefusal(
                403,
                "invalid_arguments",
                f"Executable override '{key}' is not permitted through Clasp",
                hint=(
                    f"Omit '{key}' or keep its default '{default_exec}' when calling through Clasp."
                    if default_exec is not None
                    else f"Custom host executable '{key}' cannot be invoked through Clasp."
                ),
            )
        is_write_dest = (key in _WRITE_DEST_KEYS) or (not spec.read_only and key in _CONDITIONAL_WRITE_KEYS)
        if isinstance(value, str):
            return self._scope_single_path(value, default_ws, is_write_dest=is_write_dest, field_name=key)
        if isinstance(value, list):
            return [
                self._scope_single_path(item, default_ws, is_write_dest=is_write_dest, field_name=f"{key}[{i}]")
                if isinstance(item, str)
                else self._scope_container(item, default_ws, spec)
                for i, item in enumerate(value)
            ]
        if isinstance(value, dict):
            # Dictionaries such as deck_render_paths map labels -> file paths.
            if key.endswith(("_paths", "_files", "_dirs")):
                return {
                    k: (
                        self._scope_single_path(v, default_ws, is_write_dest=is_write_dest, field_name=f"{key}.{k}")
                        if isinstance(v, str)
                        else self._scope_container(v, default_ws, spec)
                    )
                    for k, v in value.items()
                }
            return self._scope_container(value, default_ws, spec)
        return value

    def _scope_container(self, node: Any, default_ws: ClaspWorkspace, spec: ProviderSpec) -> Any:
        if isinstance(node, list):
            return [self._scope_container(item, default_ws, spec) for item in node]
        if not isinstance(node, dict):
            return node
        # Immutable store-relative artifact handles carry artifact_uri, never host paths.
        if node.get("schema") == "pocket.artifact-handle/v1":
            return copy.deepcopy(node)
        out: dict[str, Any] = {}
        for k, v in node.items():
            if _is_path_key(k):
                out[k] = self._scope_value(v, k, default_ws, spec)
            else:
                out[k] = self._scope_container(v, default_ws, spec)
        return out

    def _enforce_attribution(
        self,
        arguments: dict[str, Any],
        declared_actor_kind: str | None,
        effective_policy: Literal["any", "human_only", "agent_only"],
    ) -> str | None:
        if declared_actor_kind is not None and declared_actor_kind not in ("human", "agent"):
            raise ClaspRefusal(
                400,
                "invalid_arguments",
                "Request actor_kind must be 'human' or 'agent'",
                hint="Pass actor_kind as 'human' or 'agent', or omit it.",
            )
        found_kinds: set[str] = set()

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                ak = node.get("actor_kind")
                if isinstance(ak, str):
                    found_kinds.add(ak)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(arguments)
        if declared_actor_kind is not None:
            if found_kinds and any(k != declared_actor_kind for k in found_kinds):
                raise ClaspRefusal(
                    400,
                    "invalid_arguments",
                    "Conflicting actor_kind between Clasp envelope and provider arguments",
                    hint="Keep the request actor_kind and argument attribution.actor_kind identical.",
                )
            found_kinds.add(declared_actor_kind)

        if effective_policy == "agent_only" and "human" in found_kinds:
            raise ClaspRefusal(
                403,
                "unsupported_profile",
                "Agent-scoped Clasp clients cannot submit actor_kind 'human'",
                hint="Use actor_kind 'agent' for automated calls; human listening reports require a human session.",
            )
        if effective_policy == "human_only" and "agent" in found_kinds:
            raise ClaspRefusal(
                403,
                "unsupported_profile",
                "Human-only Clasp sessions cannot submit actor_kind 'agent'",
                hint="Use actor_kind 'human' or authenticate with an agent-scoped token.",
            )
        if declared_actor_kind is not None:
            return declared_actor_kind
        if len(found_kinds) == 1:
            return next(iter(found_kinds))
        return None

    def _record_audit(
        self,
        *,
        provider: str,
        read_only: bool,
        actor_kind: str | None,
        request_id: str | None,
        status: int,
        error_code: str | None,
        duration_ms: float,
    ) -> None:
        entry = {
            "timestamp_ms": int(time.time() * 1000),
            "provider": provider,
            "read_only": read_only,
            "actor_kind": actor_kind,
            "request_id": request_id,
            "status": status,
            "ok": error_code is None,
            "error_code": error_code,
            "duration_ms": round(duration_ms, 2),
        }
        with self._audit_lock:
            self._audit.append(entry)

    def audit_entries(self, *, limit: int = 50) -> dict[str, Any]:
        bounded = max(1, min(limit, MAX_AUDIT_ENTRIES))
        with self._audit_lock:
            items = list(self._audit)[-bounded:]
        return {"schema": "pocket.clasp-audit/v1", "count": len(items), "entries": items}

    def invoke(
        self,
        provider_name: str,
        payload: dict[str, Any],
        *,
        client_policy: Literal["any", "human_only", "agent_only"] = "any",
    ) -> dict[str, Any]:
        started = time.monotonic()
        spec = self.providers.get(provider_name)
        if spec is None:
            raise ClaspRefusal(
                404,
                "invalid_request",
                f"Unknown Pocket provider '{provider_name}'",
                hint="Call GET /clasp/v1/providers to list available provider names.",
            )

        request_id = None
        actor_kind = None
        try:
            allowed, reason = self._provider_policy(spec)
            if not allowed:
                raise ClaspRefusal(
                    403,
                    "unsupported_profile",
                    reason or f"Provider '{provider_name}' is not allowed on this Clasp gateway",
                    hint="Inspect GET /clasp/v1/info to see this gateway's read-only and domain policy.",
                )

            unknown_envelope = sorted(set(payload) - {"arguments", "workspace", "actor_kind"})
            if unknown_envelope:
                raise ClaspRefusal(
                    400,
                    "invalid_arguments",
                    f"Unexpected Clasp request field(s): {', '.join(unknown_envelope)}",
                    hint="Send only 'arguments' and optional 'workspace' and 'actor_kind' fields.",
                )
            raw_args = payload.get("arguments", {})
            workspace_alias = payload.get("workspace")
            declared_actor_kind = payload.get("actor_kind")
            if isinstance(raw_args, dict) and isinstance(raw_args.get("request_id"), str):
                request_id = raw_args["request_id"]

            # Effective policy combines gateway-level policy and token-level policy.
            effective_policy = self.config.actor_kind_policy
            if client_policy != "any":
                if effective_policy != "any" and effective_policy != client_policy:
                    raise ClaspRefusal(
                        403,
                        "unsupported_profile",
                        "Client token attribution policy conflicts with gateway policy",
                        hint="Use a client token matching this Clasp gateway's actor_kind_policy.",
                    )
                effective_policy = client_policy

            default_ws = self._resolve_workspace(workspace_alias)
            validate_provider_arguments(spec, raw_args)
            actor_kind = self._enforce_attribution(raw_args, declared_actor_kind, effective_policy)
            scoped_args = self._scope_container(raw_args, default_ws, spec)

            roots_token = _ACTIVE_CLASP_ROOTS.set(tuple(os.path.realpath(str(ws.root)) for ws in self.config.workspaces))
            try:
                result = spec.function(**scoped_args)
            finally:
                _ACTIVE_CLASP_ROOTS.reset(roots_token)
            elapsed = (time.monotonic() - started) * 1000.0
            self._record_audit(
                provider=provider_name,
                read_only=spec.read_only,
                actor_kind=actor_kind,
                request_id=request_id,
                status=200,
                error_code=None,
                duration_ms=elapsed,
            )
            return {
                "schema": RESULT_SCHEMA,
                "provider": provider_name,
                "workspace": default_ws.alias,
                "ok": True,
                "result": result,
            }
        except ClaspRefusal as refusal:
            elapsed = (time.monotonic() - started) * 1000.0
            self._record_audit(
                provider=provider_name,
                read_only=spec.read_only,
                actor_kind=actor_kind,
                request_id=request_id,
                status=refusal.status,
                error_code=refusal.code,
                duration_ms=elapsed,
            )
            raise
        except SchemaValidationError as err:
            elapsed = (time.monotonic() - started) * 1000.0
            self._record_audit(
                provider=provider_name,
                read_only=spec.read_only,
                actor_kind=actor_kind,
                request_id=request_id,
                status=400,
                error_code="invalid_arguments",
                duration_ms=elapsed,
            )
            raise ClaspRefusal(400, "invalid_arguments", str(err), hint=err.hint) from err
        except (PocketError, OSError, TypeError, ValueError) as exc:
            env = error_envelope(exc, version="v3")
            status = _http_status_for_error(env["code"], exc)
            elapsed = (time.monotonic() - started) * 1000.0
            self._record_audit(
                provider=provider_name,
                read_only=spec.read_only,
                actor_kind=actor_kind,
                request_id=request_id,
                status=status,
                error_code=env["code"],
                duration_ms=elapsed,
            )
            raise ClaspRefusal(
                status,
                env["code"],
                _sanitize_error_message(env["message"], self.config.workspaces),
                hint=env.get("hint"),
            ) from exc

    def list_workspace_files(
        self,
        *,
        workspace: str | None = None,
        subpath: str = "",
        kind: str | None = None,
        max_depth: int = 2,
        limit: int = 200,
    ) -> dict[str, Any]:
        ws = self._resolve_workspace(workspace)
        bounded_depth = max(0, min(max_depth, MAX_LISTING_DEPTH))
        bounded_limit = max(1, min(limit, MAX_LISTING_ENTRIES))

        ws_root_str = os.path.realpath(str(ws.root))
        base_str = ws_root_str
        if subpath:
            if "\x00" in subpath or os.path.isabs(subpath):
                raise ClaspRefusal(
                    403,
                    "invalid_arguments",
                    "Directory listing escapes authorized Clasp workspace",
                    hint="Pass a relative 'dir' inside the chosen workspace.",
                )
            candidate = os.path.realpath(os.path.normpath(os.path.join(ws_root_str, subpath)))
            if candidate == ws_root_str:
                base_str = ws_root_str
            else:
                if not candidate.startswith(ws_root_str + os.sep):
                    raise ClaspRefusal(
                        403,
                        "invalid_arguments",
                        "Directory listing escapes authorized Clasp workspace",
                        hint="Pass a relative 'dir' inside the chosen workspace.",
                    )
                base_str = candidate
        base = Path(base_str)
        if not os.path.isdir(base_str):
            raise ClaspRefusal(
                404,
                "io_error",
                "Requested workspace folder does not exist",
                hint="Choose an existing folder inside the workspace.",
            )

        entries: list[dict[str, Any]] = []
        truncated = False

        def scan(folder: Path, depth: int) -> None:
            nonlocal truncated
            try:
                children = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return
            for child in children:
                if len(entries) >= bounded_limit:
                    truncated = True
                    return
                if child.name.startswith("."):
                    continue
                if child.is_symlink():
                    continue
                resolved = child.resolve()
                if not resolved.is_relative_to(ws.root):
                    continue
                rel = resolved.relative_to(ws.root).as_posix()
                if resolved.is_dir():
                    is_store = (resolved / "artifacts").is_dir() or (resolved / "requests").is_dir()
                    entry_kind = "store" if is_store else "directory"
                    if kind is None or kind == entry_kind:
                        entries.append({
                            "path": rel,
                            "name": resolved.name,
                            "kind": entry_kind,
                            "size_bytes": None,
                        })
                    if depth < bounded_depth and not is_store:
                        scan(resolved, depth + 1)
                elif resolved.is_file():
                    file_kind = _WORKSPACE_FILE_KINDS.get(resolved.suffix.lower())
                    if file_kind is None:
                        continue
                    if kind is not None and kind != file_kind:
                        continue
                    try:
                        size = resolved.stat().st_size
                    except OSError:
                        size = 0
                    entries.append({
                        "path": rel,
                        "name": resolved.name,
                        "kind": file_kind,
                        "size_bytes": size,
                        "playable": resolved.suffix.lower() in _AUDIO_EXTENSIONS,
                    })

        scan(base, 0)
        return {
            "schema": "pocket.clasp-workspace-files/v1",
            "workspace": ws.alias,
            "read_only": ws.read_only,
            "dir": base.relative_to(ws.root).as_posix() if base != ws.root else "",
            "truncated": truncated,
            "entries": entries,
        }

    def resolve_media_file(self, workspace: str | None, relpath: str) -> tuple[Path, str]:
        ws = self._resolve_workspace(workspace)
        clean = unquote(relpath).lstrip("/")
        if not clean or "\x00" in clean:
            raise ClaspRefusal(400, "invalid_arguments", "Missing audio file path")
        ws_root_str = os.path.realpath(str(ws.root))
        full = os.path.realpath(os.path.normpath(os.path.join(ws_root_str, clean)))
        if not full.startswith(ws_root_str + os.sep):
            raise ClaspRefusal(
                403,
                "invalid_arguments",
                "Media path escapes authorized Clasp workspace",
                hint="Request audio files strictly inside an authorized workspace.",
            )
        if not os.path.isfile(full):
            raise ClaspRefusal(404, "io_error", "Audio file not found in workspace")
        ext = os.path.splitext(full)[1].lower()
        content_type = _AUDIO_EXTENSIONS.get(ext)
        if content_type is None:
            raise ClaspRefusal(
                403,
                "unsupported_profile",
                "Only verified local audio formats can be streamed from /workspace/media",
                hint="Stream .wav, .flac, .ogg, .mp3, .m4a or .aiff files from the workspace.",
            )
        return Path(full), content_type


def _safe_header_value(value: str) -> str:
    if "\r" in value or "\n" in value:
        raise PocketError("HTTP header values must not contain CR or LF characters", code="invalid_request")
    return value


def _send_clasp(
    handler: BaseHTTPRequestHandler,
    status: int,
    body: bytes | dict[str, Any],
    content_type: str = "application/json; charset=utf-8",
    headers: tuple[tuple[str, str], ...] = (),
) -> None:
    payload = body if isinstance(body, bytes) else json.dumps(body, allow_nan=False).encode("utf-8")
    safe_ct = _safe_header_value(content_type)
    handler.send_response(status)
    handler.send_header("Content-Type", safe_ct)
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy", CLASP_CSP)
    for name, value in headers:
        handler.send_header(_safe_header_value(name), _safe_header_value(value))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(payload)


def _send_v3_error(
    handler: BaseHTTPRequestHandler,
    status: int,
    code: str,
    message: str,
    *,
    hint: str | None = None,
    error_class: str = "PocketError",
) -> None:
    env = error_envelope(PocketError(message, code=code, hint=hint), code=code, version="v3", hint=hint)
    env["error"] = error_class
    _send_clasp(handler, status, env)


def _inject_csrf_meta(html_bytes: bytes, csrf_token: str) -> bytes:
    """Inject the per-process CSRF meta tag into same-origin HTML documents."""
    text = html_bytes.decode("utf-8")
    meta = f'<meta name="pocket-clasp-csrf" content="{csrf_token}">'
    if "__POCKET_CLASP_CSRF__" in text:
        return text.replace("__POCKET_CLASP_CSRF__", csrf_token).encode("utf-8")
    lower = text.lower()
    idx = lower.find("</head>")
    if idx != -1:
        return (text[:idx] + f"  {meta}\n" + text[idx:]).encode("utf-8")
    return (meta + "\n" + text).encode("utf-8")


def _serve_static_file(
    handler: BaseHTTPRequestHandler,
    root: Path,
    relpath: str,
    *,
    csrf_token: str,
) -> None:
    clean = unquote(relpath).lstrip("/")
    if not clean:
        clean = "index.html"
    if "\x00" in clean or os.path.isabs(clean):
        _send_v3_error(handler, 404, "io_error", "Static asset not found")
        return
    root_str = os.path.realpath(str(root))
    full = os.path.realpath(os.path.normpath(os.path.join(root_str, clean)))
    if not full.startswith(root_str + os.sep):
        _send_v3_error(handler, 404, "io_error", "Static asset not found")
        return
    ext = os.path.splitext(full)[1].lower()
    content_type = _STATIC_CONTENT_TYPES.get(ext)
    if content_type is None:
        _send_v3_error(handler, 403, "unsupported_profile", "Disallowed static asset type")
        return
    if not os.path.isfile(full):
        _send_v3_error(handler, 404, "io_error", "Static asset not found")
        return
    with open(full, "rb") as stream:
        data = stream.read()
    if ext == ".html":
        data = _inject_csrf_meta(data, csrf_token)
    _send_clasp(handler, 200, data, content_type=content_type)


def _serve_audio_file(handler: BaseHTTPRequestHandler, path: Path, content_type: str) -> None:
    total = path.stat().st_size
    range_header = handler.headers.get("Range")
    if not range_header:
        _send_clasp(
            handler,
            200,
            path.read_bytes(),
            content_type=content_type,
            headers=(("Accept-Ranges", "bytes"),),
        )
        return
    match = _RANGE_RE.match(range_header.strip())
    if not match or total == 0:
        _send_clasp(
            handler,
            416,
            b"",
            content_type=content_type,
            headers=(("Content-Range", f"bytes */{total}"), ("Accept-Ranges", "bytes")),
        )
        return
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        _send_clasp(
            handler,
            416,
            b"",
            content_type=content_type,
            headers=(("Content-Range", f"bytes */{total}"),),
        )
        return
    if not start_s:
        suffix = int(end_s)
        if suffix == 0:
            _send_clasp(handler, 416, b"", content_type=content_type, headers=(("Content-Range", f"bytes */{total}"),))
            return
        start = max(0, total - suffix)
        end = total - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else total - 1
    if start >= total or end < start:
        _send_clasp(handler, 416, b"", content_type=content_type, headers=(("Content-Range", f"bytes */{total}"),))
        return
    end = min(end, total - 1)
    length = end - start + 1
    with path.open("rb") as stream:
        stream.seek(start)
        chunk = stream.read(length)
    _send_clasp(
        handler,
        206,
        chunk,
        content_type=content_type,
        headers=(
            ("Accept-Ranges", "bytes"),
            ("Content-Range", f"bytes {start}-{end}/{total}"),
        ),
    )


class ClaspHTTPServer(ThreadingHTTPServer):
    """Loopback-only HTTP server hosting a ``ClaspGateway``."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, server_address: tuple[str, int], handler_cls: type[BaseHTTPRequestHandler], gateway: ClaspGateway):
        super().__init__(server_address, handler_cls)
        self.gateway = gateway
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"


def make_clasp_server(config: ClaspConfig, *, host: str = "127.0.0.1", port: int = 0) -> ClaspHTTPServer:
    """Create a loopback-only Clasp HTTP server without starting its loop."""
    if host != "127.0.0.1":
        raise PocketError(
            "Clasp only binds to loopback 127.0.0.1",
            code="unsupported_profile",
            hint="Use host='127.0.0.1'. Clasp is a local boundary, not a network server.",
        )
    gateway = ClaspGateway(config)

    class Handler(BaseHTTPRequestHandler):
        server: ClaspHTTPServer

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _check_loopback_headers(self) -> bool:
            if self.headers.get("Host") != self.server.authority:
                _send_v3_error(self, 403, "invalid_request", "Unexpected local Host header")
                return False
            supplied_origin = self.headers.get("Origin")
            if supplied_origin is not None and supplied_origin != self.server.origin:
                _send_v3_error(
                    self,
                    403,
                    "invalid_request",
                    "Cross-origin requests are refused by Clasp",
                    hint="Send requests from the same Clasp loopback origin or as a non-browser local client with a bearer token.",
                )
                return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                _send_v3_error(self, 403, "invalid_request", "Cross-site requests are refused by Clasp")
                return False
            return True

        def _authorize_post(self) -> Literal["any", "human_only", "agent_only"] | None:
            origin = self.headers.get("Origin")
            auth = self.headers.get("Authorization", "")
            csrf = self.headers.get("X-Pocket-CSRF", "").encode("latin-1", "replace")
            if auth.startswith("Bearer "):
                if origin is not None:
                    _send_v3_error(
                        self,
                        403,
                        "invalid_request",
                        "Browser-origin requests must use X-Pocket-CSRF rather than Authorization Bearer",
                    )
                    return None
                supplied_bearer = auth[7:].strip().encode("latin-1", "replace")
                if hmac.compare_digest(supplied_bearer, gateway.config.bearer_token.encode("utf-8")):
                    return "any"
                if hmac.compare_digest(supplied_bearer, gateway.config.agent_token.encode("utf-8")):
                    return "agent_only"
                _send_v3_error(
                    self,
                    403,
                    "invalid_request",
                    "Invalid Clasp bearer token",
                    hint="Read the active session token from the Clasp startup output or --token-file.",
                )
                return None
            if origin == self.server.origin and hmac.compare_digest(csrf, gateway.config.csrf_token.encode("utf-8")):
                return "any"
            _send_v3_error(
                self,
                403,
                "invalid_request",
                "Missing or invalid Clasp session token",
                hint="Refresh the local page for a fresh X-Pocket-CSRF token, or send Authorization: Bearer <token>.",
            )
            return None

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            if not self._check_loopback_headers():
                return
            parsed = urlsplit(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path == "/clasp/v1/info":
                    _send_clasp(self, 200, gateway.info())
                    return
                if path == "/clasp/v1/capabilities":
                    domain = qs.get("domain", [None])[0]
                    cursor = qs.get("cursor", [None])[0]
                    limit_raw = qs.get("limit", ["50"])[0]
                    try:
                        limit = int(limit_raw)
                    except ValueError as err:
                        raise ClaspRefusal(400, "invalid_arguments", "Query parameter 'limit' must be an integer") from err
                    _send_clasp(self, 200, gateway.capabilities(domain=domain, limit=limit, cursor=cursor))
                    return
                if path == "/clasp/v1/providers":
                    domain = qs.get("domain", [None])[0]
                    ro_raw = qs.get("read_only", [None])[0]
                    ro: bool | None = None
                    if ro_raw is not None:
                        if ro_raw.lower() == "true":
                            ro = True
                        elif ro_raw.lower() == "false":
                            ro = False
                        else:
                            raise ClaspRefusal(
                                400,
                                "invalid_arguments",
                                "Query parameter 'read_only' must be 'true' or 'false'",
                            )
                    _send_clasp(self, 200, gateway.list_providers(domain=domain, read_only=ro))
                    return
                if path.startswith("/clasp/v1/providers/"):
                    name = unquote(path[len("/clasp/v1/providers/"):]).strip("/")
                    _send_clasp(self, 200, gateway.provider_detail(name))
                    return
                if path == "/clasp/v1/workspace/files":
                    ws = qs.get("workspace", [None])[0]
                    sub = qs.get("dir", [""])[0]
                    kind = qs.get("kind", [None])[0]
                    try:
                        max_depth = int(qs.get("max_depth", ["2"])[0])
                        limit = int(qs.get("limit", ["200"])[0])
                    except ValueError as err:
                        raise ClaspRefusal(400, "invalid_arguments", "max_depth and limit must be integers") from err
                    _send_clasp(
                        self,
                        200,
                        gateway.list_workspace_files(
                            workspace=ws,
                            subpath=sub,
                            kind=kind,
                            max_depth=max_depth,
                            limit=limit,
                        ),
                    )
                    return
                if path.startswith("/clasp/v1/workspace/media/"):
                    rest = path[len("/clasp/v1/workspace/media/"):]
                    ws = qs.get("workspace", [None])[0]
                    audio_path, content_type = gateway.resolve_media_file(ws, rest)
                    _serve_audio_file(self, audio_path, content_type)
                    return
                if path == "/clasp/v1/audit":
                    try:
                        limit = int(qs.get("limit", ["50"])[0])
                    except ValueError as err:
                        raise ClaspRefusal(400, "invalid_arguments", "limit must be an integer") from err
                    _send_clasp(self, 200, gateway.audit_entries(limit=limit))
                    return
                if path == "/clasp/v1/client.mjs":
                    _serve_static_file(self, _WEB_ROOT, "client.mjs", csrf_token=gateway.config.csrf_token)
                    return
                if path == "/clasp/v1/test-tap-worklet.js":
                    if not gateway.config.enable_test_tap:
                        _send_v3_error(
                            self,
                            404,
                            "invalid_request",
                            "Diagnostic AudioWorklet tap is disabled on this Clasp gateway",
                            hint="Start Clasp with --enable-test-tap (enable_test_tap=True) during automated browser tests.",
                        )
                        return
                    _serve_static_file(self, _WEB_ROOT, "test_tap_worklet.js", csrf_token=gateway.config.csrf_token)
                    return
                if path == "/" or path in ("/index.html", "/clasp.css", "/clasp.js", "/pocket-ui.css", "/pip.svg", "/AtkinsonHyperlegibleNext.ttf"):
                    rel = "index.html" if path == "/" else path.lstrip("/")
                    if rel == "pip.svg" and not (_WEB_ROOT / rel).is_file():
                        _serve_static_file(self, _WEB_ROOT.parent, "pip.svg", csrf_token=gateway.config.csrf_token)
                        return
                    if rel == "AtkinsonHyperlegibleNext.ttf" and not (_WEB_ROOT / rel).is_file():
                        repo_fonts = Path(__file__).resolve().parents[2] / "assets" / "fonts"
                        if (repo_fonts / rel).is_file():
                            _serve_static_file(self, repo_fonts, rel, csrf_token=gateway.config.csrf_token)
                            return
                    _serve_static_file(self, _WEB_ROOT, rel, csrf_token=gateway.config.csrf_token)
                    return
                if path.startswith("/apps/"):
                    rest = path[len("/apps/"):]
                    parts = rest.split("/", 1)
                    app_id = parts[0]
                    mount = gateway.app_mounts.get(app_id)
                    if mount is None:
                        _send_v3_error(self, 404, "io_error", f"Unknown mounted app '{app_id}'")
                        return
                    if len(parts) == 1:
                        self.send_response(302)
                        self.send_header("Location", f"/apps/{mount.app_id}/")
                        self.end_headers()
                        return
                    sub = parts[1] or mount.entry
                    _serve_static_file(self, mount.root, sub, csrf_token=gateway.config.csrf_token)
                    return
                _send_v3_error(self, 404, "invalid_request", f"Unknown Clasp route '{path}'")
            except ClaspRefusal as refusal:
                _send_v3_error(self, refusal.status, refusal.code, str(refusal), hint=refusal.hint)

        def do_POST(self) -> None:
            if not self._check_loopback_headers():
                return
            client_policy = self._authorize_post()
            if client_policy is None:
                return
            parsed = urlsplit(self.path)
            path = parsed.path
            if not path.startswith("/clasp/v1/providers/"):
                _send_v3_error(self, 404, "invalid_request", f"Unknown Clasp POST route '{path}'")
                return
            provider_name = unquote(path[len("/clasp/v1/providers/"):]).strip("/")
            try:
                body = read_json(self, gateway.config.max_body_bytes)
            except RequestRefused as refused:
                code = "invalid_arguments" if refused.status in (400, 413, 415) else "invalid_request"
                _send_v3_error(self, refused.status, code, str(refused))
                return
            try:
                receipt = gateway.invoke(provider_name, body, client_policy=client_policy)
                _send_clasp(self, 200, receipt)
            except ClaspRefusal as refusal:
                _send_v3_error(self, refusal.status, refusal.code, str(refusal), hint=refusal.hint)

    return ClaspHTTPServer((host, port), Handler, gateway)


def _write_token_file(path: str | Path, token: str) -> None:
    target = Path(path).expanduser()
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PocketError("Token file must be a regular file", code="invalid_arguments")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.ftruncate(fd, 0)
        os.write(fd, (token + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def start_clasp(
    workspaces: list[str] | tuple[str, ...],
    *,
    port: int = 0,
    read_only: bool = False,
    allowed_domains: list[str] | tuple[str, ...] | None = None,
    allowed_providers: list[str] | tuple[str, ...] | None = None,
    app_dirs: list[str] | tuple[str, ...] = (),
    apps_dirs: list[str] | tuple[str, ...] = (),
    actor_kind_policy: Literal["any", "human_only", "agent_only"] = "any",
    token_file: str | None = None,
    agent_token_file: str | None = None,
    print_token: bool = False,
    enable_test_tap: bool = False,
) -> None:
    """Start the blocking loopback Clasp gateway until interrupted (Ctrl-C)."""
    parsed_workspaces = tuple(parse_workspace_spec(spec, idx) for idx, spec in enumerate(workspaces))
    mounts: list[ClaspAppMount] = []
    for apps_root in apps_dirs:
        mounts.extend(discover_apps_dir(apps_root, builtin=False))
    for raw_app in app_dirs:
        if "=" not in raw_app:
            raise PocketError(
                "Pass --app-dir as <app_id>=<directory>",
                code="invalid_arguments",
                hint="Example: --app-dir my-app=./path/to/app",
            )
        app_id, app_path = raw_app.split("=", 1)
        mounts.append(load_app_mount(app_id, app_path, builtin=False))

    config = ClaspConfig(
        workspaces=parsed_workspaces,
        read_only=read_only,
        allowed_domains=tuple(allowed_domains) if allowed_domains else None,
        allowed_providers=tuple(allowed_providers) if allowed_providers else None,
        actor_kind_policy=actor_kind_policy,
        app_mounts=tuple(mounts),
        enable_test_tap=enable_test_tap,
    )
    server = make_clasp_server(config, port=port)
    if token_file:
        _write_token_file(token_file, config.bearer_token)
    if agent_token_file:
        _write_token_file(agent_token_file, config.agent_token)

    startup = {
        "schema": SCHEMA,
        "url": server.origin + "/",
        "origin": server.origin,
        "port": server.server_port,
        "read_only": config.read_only,
        "workspaces": [ws.alias for ws in config.workspaces],
        "apps": [
            {"app_id": m.app_id, "title": m.title, "url": f"{server.origin}/apps/{m.app_id}/"}
            for m in server.gateway.app_mounts.values()
        ],
    }
    if print_token:
        startup["bearer_token"] = config.bearer_token
        startup["agent_token"] = config.agent_token

    sys.stdout.write(json.dumps(startup, allow_nan=False) + "\n")
    sys.stdout.flush()

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    previous_sigint = signal.signal(signal.SIGINT, _stop)
    previous_sigterm = signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
