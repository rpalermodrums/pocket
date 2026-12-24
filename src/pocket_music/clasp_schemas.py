# SPDX-License-Identifier: AGPL-3.0-only
"""Zero-dependency strict JSON Schema generation and validation for Clasp.

Clasp shares the exact provider registry (`PUBLIC_CAPABILITIES` plus
`capabilities_list` and `identify_audio`) with Python, CLI and MCP. Schemas and
strict argument checks derive directly from the installed public function
signatures without requiring the optional `agent` (`mcp`/`pydantic`) extra and
without coercing or mutating caller JSON before Pocket hashes it.
"""
from __future__ import annotations

import importlib
import inspect
import math
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from .assets import identify_audio
from .capabilities import PUBLIC_CAPABILITIES, capabilities_list
from .error_contracts import argument_hint

# Matches mcp_server._STRICT_INPUT_OVERRIDES so Clasp and MCP expose the same
# JSON transport contracts for providers whose Python APIs also accept numpy
# arrays, Path objects, tuples or sets.
STRICT_INPUT_OVERRIDES: dict[str, dict[str, Any]] = {
    "aural_groove_feel": {"pcm": None},
    "analyze_groove_feel_and_brightness": {"pcm": None},
    "check_tempo_fold_sanity": {"pcm": None, "ratios": list[float]},
    "detect_tempo_fold_autocorr": {"source": str, "ratios": list[float]},
    "score_bar1_beat1_parity": {"source": str},
    "verify_kick_step0_lock": {"source": str},
    "scan_grid_phase_continuity": {"source": str},
    "resolve_cue_downbeat_zoom_out": {"source": str, "phase_scan": dict | None},
    "certify_recording_phrase_grid": {"source": str, "candidate_bar_steps": list[int]},
    "compute_zero_phase_grid_lock": {"quantize_spans_sec": list[list[float]] | None},
    "build_continuous_tempo_curve": {
        "metric_mod_indices": list[int] | None,
        "slot_starts": list[list[float]] | None,
    },
    "prepare_pitch_locked_slot_media": {
        "output_dir": str,
        "source_path": str,
        "aural_path": str | None,
    },
}


@dataclass(frozen=True)
class ProviderSpec:
    """Resolved public provider metadata and callable."""

    name: str
    module: str
    domain: str
    operation: str
    read_only: bool
    description: str
    function: Any
    requires_request_id: bool
    input_schema: dict[str, Any]
    type_hints: dict[str, Any]
    signature: inspect.Signature


class SchemaValidationError(ValueError):
    """Raised when a Clasp request's provider arguments fail strict validation."""

    def __init__(self, message: str, *, argument: str | None = None, hint: str | None = None):
        super().__init__(message)
        self.argument = argument
        self.hint = hint


def _is_typeddict(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, dict) and hasattr(tp, "__annotations__") and (
        hasattr(tp, "__required_keys__") or hasattr(tp, "__optional_keys__")
    )


def _unwrap_required(tp: Any) -> tuple[Any, bool | None]:
    origin = get_origin(tp)
    if origin is None:
        return tp, None
    name = getattr(origin, "__name__", "") or getattr(origin, "_name", "")
    if name == "Required":
        args = get_args(tp)
        return (args[0] if args else Any), True
    if name == "NotRequired":
        args = get_args(tp)
        return (args[0] if args else Any), False
    if name == "Annotated":
        args = get_args(tp)
        return _unwrap_required(args[0]) if args else (Any, None)
    return tp, None


def _type_to_schema(tp: Any, seen: frozenset[Any] = frozenset()) -> dict[str, Any]:
    """Convert a Python type annotation into a Draft 2020-12 JSON Schema."""
    tp, _ = _unwrap_required(tp)
    if tp is Any or tp is inspect.Parameter.empty or tp is object:
        return {}
    if tp is None or tp is type(None):
        return {"type": "null"}
    if tp is bool:
        return {"type": "boolean"}
    if tp is int:
        return {"type": "integer"}
    if tp is float:
        return {"type": "number"}
    if tp is str:
        return {"type": "string"}
    if tp is dict:
        return {"type": "object"}
    if tp is list or tp is tuple or tp is set:
        return {"type": "array"}

    origin = get_origin(tp)
    args = get_args(tp)

    if origin is Literal:
        values = list(args)
        if len(values) == 1:
            return {"const": values[0]}
        return {"enum": values}

    if origin in (Union, types.UnionType):
        schemas = [_type_to_schema(arg, seen) for arg in args]
        deduped: list[dict[str, Any]] = []
        for item in schemas:
            if item not in deduped:
                deduped.append(item)
        return deduped[0] if len(deduped) == 1 else {"anyOf": deduped}

    if origin in (list, set, frozenset, Sequence):
        item_schema = _type_to_schema(args[0], seen) if args else {}
        return {"type": "array", "items": item_schema} if item_schema else {"type": "array"}

    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            item_schema = _type_to_schema(args[0], seen)
            return {"type": "array", "items": item_schema} if item_schema else {"type": "array"}
        if args:
            return {
                "type": "array",
                "prefixItems": [_type_to_schema(a, seen) for a in args],
                "minItems": len(args),
                "maxItems": len(args),
            }
        return {"type": "array"}

    if origin in (dict, Mapping):
        if len(args) == 2:
            val_schema = _type_to_schema(args[1], seen)
            if val_schema:
                return {"type": "object", "additionalProperties": val_schema}
        return {"type": "object"}

    if _is_typeddict(tp):
        if tp in seen:
            return {"type": "object"}
        next_seen = seen | {tp}
        try:
            hints = get_type_hints(tp, include_extras=True)
        except (NameError, TypeError, AttributeError):
            hints = dict(getattr(tp, "__annotations__", {}))
        required_keys = set(getattr(tp, "__required_keys__", set()))
        properties: dict[str, Any] = {}
        required: list[str] = []
        for field_name, field_type in hints.items():
            unwrapped, explicit_req = _unwrap_required(field_type)
            properties[field_name] = _type_to_schema(unwrapped, next_seen)
            is_req = explicit_req if explicit_req is not None else (field_name in required_keys)
            if is_req:
                required.append(field_name)
        config = getattr(tp, "__pydantic_config__", None) or {}
        additional = config.get("extra") != "forbid"
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": additional,
        }
        if required:
            schema["required"] = sorted(required)
        return schema

    # Path-like or custom nominal classes serialize as strings over JSON.
    if isinstance(tp, type) and tp.__name__ in ("Path", "PurePath", "PosixPath", "WindowsPath"):
        return {"type": "string"}
    return {}


def _validate_value(value: Any, tp: Any, path: str) -> None:
    """Strictly validate a decoded JSON value against a Python type annotation.

    Never coerces or mutates ``value``: booleans are rejected for integers and
    floats, strings are never parsed as numbers, and floats are rejected for
    integers.
    """
    tp, _ = _unwrap_required(tp)
    if tp is Any or tp is inspect.Parameter.empty or tp is object:
        return
    if tp is None or tp is type(None):
        if value is not None:
            raise ValueError(f"{path} must be null")
        return
    if tp is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{path} must be a boolean")
        return
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{path} must be an integer")
        return
    if tp is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{path} must be a finite number")
        return
    if tp is str:
        if not isinstance(value, str):
            raise ValueError(f"{path} must be a string")
        return
    if tp is dict:
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        return
    if tp is list or tp is tuple or tp is set:
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        return

    origin = get_origin(tp)
    args = get_args(tp)

    if origin is Literal:
        for allowed in args:
            if type(value) is type(allowed) and value == allowed:
                return
        raise ValueError(f"{path} must be one of {list(args)!r}")

    if origin in (Union, types.UnionType):
        errors: list[str] = []
        for option in args:
            try:
                _validate_value(value, option, path)
                return
            except ValueError as err:
                errors.append(str(err))
        raise ValueError(f"{path} did not match any allowed type ({'; '.join(errors[:3])})")

    if origin in (list, set, frozenset, Sequence):
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        if args:
            for idx, item in enumerate(value):
                _validate_value(item, args[0], f"{path}[{idx}]")
        return

    if origin is tuple:
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        if len(args) == 2 and args[1] is Ellipsis:
            for idx, item in enumerate(value):
                _validate_value(item, args[0], f"{path}[{idx}]")
            return
        if args:
            if len(value) != len(args):
                raise ValueError(f"{path} must have exactly {len(args)} items")
            for idx, (item, item_tp) in enumerate(zip(value, args, strict=True)):
                _validate_value(item, item_tp, f"{path}[{idx}]")
        return

    if origin in (dict, Mapping):
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        if len(args) == 2:
            for k, v in value.items():
                _validate_value(k, args[0], f"{path}.<key:{k}>")
                _validate_value(v, args[1], f"{path}.{k}")
        return

    if _is_typeddict(tp):
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        try:
            hints = get_type_hints(tp, include_extras=True)
        except (NameError, TypeError, AttributeError):
            hints = dict(getattr(tp, "__annotations__", {}))
        required_keys = set(getattr(tp, "__required_keys__", set()))
        config = getattr(tp, "__pydantic_config__", None) or {}
        if config.get("extra") == "forbid":
            unknown = sorted(set(value) - set(hints))
            if unknown:
                raise ValueError(f"{path} has unexpected field(s): {', '.join(unknown)}")
        for field_name, field_type in hints.items():
            unwrapped, explicit_req = _unwrap_required(field_type)
            is_req = explicit_req if explicit_req is not None else (field_name in required_keys)
            if field_name not in value:
                if is_req:
                    raise ValueError(f"{path} is missing required field '{field_name}'")
                continue
            _validate_value(value[field_name], unwrapped, f"{path}.{field_name}")
        return

    if isinstance(tp, type) and tp.__name__ in ("Path", "PurePath", "PosixPath", "WindowsPath"):
        if not isinstance(value, str):
            raise ValueError(f"{path} must be a string path")
        return


def build_provider_schema(name: str, function: Any) -> tuple[dict[str, Any], dict[str, Any], inspect.Signature]:
    """Build strict Draft 2020-12 input schema and resolved hints for a provider."""
    signature = inspect.signature(function)
    try:
        hints = dict(get_type_hints(function, include_extras=True))
    except (NameError, TypeError, AttributeError):
        hints = {}
    hints.update(STRICT_INPUT_OVERRIDES.get(name, {}))

    properties: dict[str, Any] = {}
    required: list[str] = []
    for param_name, param in signature.parameters.items():
        if param.kind not in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
            continue
        annotation = hints.get(param_name, Any)
        prop_schema = _type_to_schema(annotation)
        if param.default is inspect.Parameter.empty:
            required.append(param_name)
        elif param.default is None or isinstance(param.default, (bool, int, float, str)):
            prop_schema = {**prop_schema, "default": param.default}
        properties[param_name] = prop_schema

    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema, hints, signature


def build_provider_registry() -> dict[str, ProviderSpec]:
    """Return every registered public Pocket provider in canonical discovery order."""
    registry: dict[str, ProviderSpec] = {}
    base_entries: list[tuple[str, str, str, str, bool, str, Any]] = [
        (
            "capabilities_list",
            "capabilities",
            "capability",
            "list",
            True,
            "Discover installed Pocket providers, schemas, profiles and optional tool availability.",
            capabilities_list,
        ),
        (
            "identify_audio",
            "assets",
            "audio",
            "identify",
            True,
            "Identify an exact local recording by its SHA-256 bytes, sample rate, channels and frame count.",
            identify_audio,
        ),
    ]
    for name, module, domain, operation, read_only, description in PUBLIC_CAPABILITIES:
        fn = getattr(importlib.import_module(f".{module}", __package__), name)
        base_entries.append((name, module, domain, operation, read_only, description, fn))

    for name, module, domain, operation, read_only, description, fn in base_entries:
        schema, hints, sig = build_provider_schema(name, fn)
        registry[name] = ProviderSpec(
            name=name,
            module=module,
            domain=domain,
            operation=operation,
            read_only=read_only,
            description=description,
            function=fn,
            requires_request_id="request_id" in sig.parameters,
            input_schema=schema,
            type_hints=hints,
            signature=sig,
        )
    return registry


def validate_provider_arguments(spec: ProviderSpec, arguments: Any) -> dict[str, Any]:
    """Validate arguments strictly against ``spec`` without mutating values."""
    if not isinstance(arguments, dict):
        raise SchemaValidationError(
            "Provider arguments must be a JSON object",
            hint="Pass an 'arguments' JSON object matching the provider's input schema.",
        )
    try:
        bound = spec.signature.bind(**arguments)
    except TypeError as err:
        raise SchemaValidationError(
            f"Invalid {spec.name} arguments: {err}",
            hint=argument_hint(spec.function, arguments),
        ) from err

    for arg_name, value in bound.arguments.items():
        expected = spec.type_hints.get(arg_name, Any)
        try:
            _validate_value(value, expected, arg_name)
        except ValueError as err:
            raise SchemaValidationError(
                f"Invalid {spec.name} argument '{arg_name}': {err}",
                argument=arg_name,
                hint=argument_hint(spec.function, arguments, arg_name),
            ) from err
    return arguments
