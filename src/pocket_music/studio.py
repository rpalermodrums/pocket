# SPDX-License-Identifier: AGPL-3.0-only
"""Pocket Studio: one-command local launcher for Clasp + Pocket micro-apps.

Starts Pocket's loopback Clasp gateway on ``127.0.0.1``, auto-discovers mounted
micro-apps (such as a sibling ``pocket-apps/apps`` checkout), optionally opens
the native macOS Finder folder picker when no workspace path is given, opens
the App Shelf (or a chosen app) in the browser, and writes a lightweight
session discovery file at ``~/.pocket/studio.json`` so agents can build
clickable local listening-bench deep links.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlencode

from .clasp import (
    ClaspAppMount,
    ClaspConfig,
    discover_apps_dir,
    load_app_mount,
    make_clasp_server,
    parse_workspace_spec,
)
from .errors import PocketError

SCHEMA = "pocket.studio-session/v1"
DEFAULT_STATE_PATH = Path("~/.pocket/studio.json")


def _normalize_apps_candidate(candidate: Path) -> Path | None:
    resolved = candidate.expanduser().resolve()
    if not resolved.is_dir():
        return None
    if (resolved / "apps").is_dir() and not any(
        child.is_dir() and (child / "index.html").is_file() for child in resolved.iterdir()
    ):
        return (resolved / "apps").resolve()
    return resolved


def discover_default_apps_dirs(
    explicit_apps_dirs: Sequence[str | Path] = (),
    *,
    env: Mapping[str, str] | None = None,
    package_root: Path | None = None,
    cwd: Path | None = None,
) -> tuple[Path, ...]:
    """Resolve micro-app directories from explicit args, env, or sibling checkout."""
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(raw: str | Path, *, allow_nested_apps: bool = False) -> None:
        p = Path(raw).expanduser()
        if allow_nested_apps:
            norm = _normalize_apps_candidate(p)
        else:
            norm = p.resolve() if p.is_dir() else None
        if norm is not None and norm not in seen:
            seen.add(norm)
            found.append(norm)

    for item in explicit_apps_dirs:
        p = Path(item).expanduser()
        if not p.is_dir():
            raise PocketError(
                f"Apps directory does not exist: {item}",
                code="invalid_arguments",
                hint="Pass an existing directory containing micro-app subfolders with index.html.",
            )
        _add(p)

    if found:
        return tuple(found)

    environ = os.environ if env is None else env
    env_dir = environ.get("POCKET_APPS_DIR", "").strip()
    if env_dir:
        _add(env_dir, allow_nested_apps=True)

    repo_root = (
        package_root.resolve()
        if package_root is not None
        else Path(__file__).resolve().parents[2]
    )
    current_dir = cwd.resolve() if cwd is not None else Path.cwd().resolve()

    for candidate in (
        repo_root.parent / "pocket-apps" / "apps",
        current_dir / "pocket-apps" / "apps",
        current_dir.parent / "pocket-apps" / "apps",
    ):
        _add(candidate)

    return tuple(found)


def pick_workspace_folder_macos(
    prompt: str = "Choose your music or project folder for Pocket Studio",
    *,
    runner: Any = subprocess.run,
    platform: str | None = None,
) -> Path:
    """Open the native macOS Finder folder picker and return the chosen Path."""
    plat = sys.platform if platform is None else platform
    if plat != "darwin":
        raise PocketError(
            "No workspace folder provided.",
            code="invalid_arguments",
            hint="Pass a music or project folder path, e.g. `pocket studio ~/Music/my-project`.",
        )
    escaped = prompt.replace("\\", "\\\\").replace('"', '\\"')
    script = f'POSIX path of (choose folder with prompt "{escaped}")'
    try:
        completed = runner(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as err:
        raise PocketError(
            f"Could not launch macOS folder picker: {err}",
            code="io_error",
            hint="Pass a folder path explicitly, e.g. `pocket studio ~/Music/my-project`.",
        ) from err
    if completed.returncode != 0 or not (completed.stdout or "").strip():
        raise PocketError(
            "No workspace folder selected.",
            code="invalid_arguments",
            hint="Pass a folder path explicitly, e.g. `pocket studio ~/Music/my-project`.",
        )
    chosen = Path(completed.stdout.strip()).expanduser().resolve()
    if not chosen.is_dir():
        raise PocketError(
            f"Selected folder is not a directory: {chosen}",
            code="invalid_arguments",
        )
    return chosen


def build_studio_deep_link(
    origin: str,
    app_id: str,
    params: Mapping[str, Any] | None = None,
) -> str:
    """Construct a local Clasp micro-app URL with optional query parameters."""
    base = f"{origin.rstrip('/')}/apps/{app_id.strip('/')}/"
    if not params:
        return base
    cleaned: list[tuple[str, str]] = []
    for key, val in params.items():
        if val is None or val == "":
            continue
        if isinstance(val, bool):
            cleaned.append((str(key), "1" if val else "0"))
        else:
            cleaned.append((str(key), str(val)))
    if not cleaned:
        return base
    return f"{base}?{urlencode(cleaned)}"


AUDITION_STATIONS = ("A", "B", "C", "D")
AUDITION_MODES = ("abx", "ab")
AUDITION_LAB_APP_ID = "audition-lab"


def build_audition_lab_url(
    origin: str,
    audition_plan: str,
    *,
    station: str = "A",
    mode: str = "abx",
    transition: str | None = None,
    app_id: str = AUDITION_LAB_APP_ID,
) -> str:
    """Build a deep link that opens one station of a multi-option audition.

    ``audition_plan`` is a workspace-relative path to an ``audition_plan.json``.
    ``station`` is one of the option stations ``A``-``D`` (case-insensitive), and
    ``mode`` is ``abx`` (blind compare) or ``ab`` (open compare). The link only
    selects what the listener hears first; it records no decision. The target app
    must be mounted in the running studio session (see ``read_studio_session``).
    """
    plan = str(audition_plan).strip()
    if not plan:
        raise PocketError(
            "An audition plan path is required.",
            code="invalid_arguments",
            hint="Pass the workspace-relative path to audition_plan.json.",
        )
    station_id = str(station).strip().upper()
    if station_id not in AUDITION_STATIONS:
        raise PocketError(
            f"Unknown audition station '{station}'.",
            code="invalid_arguments",
            hint=f"Use one of: {', '.join(AUDITION_STATIONS)}.",
        )
    mode_id = str(mode).strip().lower()
    if mode_id not in AUDITION_MODES:
        raise PocketError(
            f"Unknown audition mode '{mode}'.",
            code="invalid_arguments",
            hint=f"Use one of: {', '.join(AUDITION_MODES)}.",
        )
    return build_studio_deep_link(
        origin,
        app_id,
        {
            "audition_plan": plan,
            "station": station_id,
            "mode": mode_id,
            "transition": transition,
        },
    )


def write_studio_session(path: str | Path, payload: Mapping[str, Any]) -> Path:
    """Atomically write the studio session discovery JSON (mode 0600)."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    encoded = (json.dumps(dict(payload), indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".studio-", suffix=".tmp", dir=str(target.parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.write(fd, encoded)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, target)
    finally:
        if fd >= 0:
            os.close(fd)
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def remove_studio_session(path: str | Path, *, expected_pid: int | None = None) -> bool:
    """Remove the studio discovery file if present (and owned by expected_pid when set)."""
    target = Path(path).expanduser()
    if not target.is_file():
        return False
    if expected_pid is not None:
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if data.get("pid") != expected_pid:
                return False
        except (OSError, ValueError):
            return False
    try:
        target.unlink()
        return True
    except OSError:
        return False


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_studio_session(
    path: str | Path = DEFAULT_STATE_PATH,
    *,
    check_alive: bool = True,
) -> dict[str, Any] | None:
    """Return the active studio session record, or None if missing or stale."""
    target = Path(path).expanduser()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    if check_alive:
        pid = data.get("pid")
        if not isinstance(pid, int) or not _pid_is_alive(pid):
            return None
    return data


def start_studio(
    workspaces: Sequence[str] = (),
    *,
    app: str | None = None,
    port: int = 0,
    read_only: bool = False,
    app_dirs: Sequence[str] = (),
    apps_dirs: Sequence[str] = (),
    no_browser: bool = False,
    state_file: str | Path | None = DEFAULT_STATE_PATH,
) -> None:
    """Launch Pocket Studio (Clasp + micro-apps + browser + session discovery)."""
    resolved_workspaces = list(workspaces)
    if not resolved_workspaces:
        chosen = pick_workspace_folder_macos()
        resolved_workspaces = [str(chosen)]

    parsed_workspaces = tuple(
        parse_workspace_spec(spec, idx) for idx, spec in enumerate(resolved_workspaces)
    )
    resolved_apps_dirs = discover_default_apps_dirs(apps_dirs)

    mounts: list[ClaspAppMount] = []
    for apps_root in resolved_apps_dirs:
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
        app_mounts=tuple(mounts),
    )
    server = make_clasp_server(config, port=port)

    if app:
        if app not in server.gateway.app_mounts:
            available = ", ".join(sorted(server.gateway.app_mounts)) or "(none)"
            server.server_close()
            raise PocketError(
                f"Unknown Pocket Studio app '{app}'.",
                code="invalid_arguments",
                hint=f"Mounted apps: {available}. Pass --apps-dir if pocket-apps is in another location.",
            )
        launch_url = build_studio_deep_link(server.origin, app)
    else:
        launch_url = server.origin + "/"

    pid = os.getpid()
    session_record: dict[str, Any] = {
        "schema": SCHEMA,
        "pid": pid,
        "started_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "url": server.origin + "/",
        "launch_url": launch_url,
        "origin": server.origin,
        "port": server.server_port,
        "read_only": config.read_only,
        "workspaces": [
            {"alias": ws.alias, "path": str(ws.root), "read_only": ws.read_only}
            for ws in config.workspaces
        ],
        "apps": [
            {"app_id": m.app_id, "title": m.title, "url": f"{server.origin}/apps/{m.app_id}/"}
            for m in server.gateway.app_mounts.values()
        ],
    }

    written_state: Path | None = None
    if state_file is not None and str(state_file).strip() != "":
        written_state = write_studio_session(state_file, session_record)
        session_record["state_file"] = str(written_state)

    sys.stdout.write(json.dumps(session_record, allow_nan=False) + "\n")
    sys.stdout.flush()

    if not no_browser:
        threading.Thread(target=webbrowser.open, args=(launch_url,), daemon=True).start()

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    previous_sigint = signal.signal(signal.SIGINT, _stop)
    previous_sigterm = signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if written_state is not None:
            remove_studio_session(written_state, expected_pid=pid)
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
