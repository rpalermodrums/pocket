# SPDX-License-Identifier: AGPL-3.0-only
"""Real loopback tests for Clasp (pocket.clasp/v1): contracts, scoping, attribution and media."""
from __future__ import annotations

import http.client
import json
import math
import struct
import threading
import wave
from pathlib import Path

import pytest

from pocket_music.capabilities import PUBLIC_CAPABILITIES
from pocket_music.clasp import (
    APP_MANIFEST_SCHEMA,
    RESULT_SCHEMA,
    SCHEMA,
    ClaspConfig,
    ClaspWorkspace,
    load_app_mount,
    make_clasp_server,
    parse_workspace_spec,
)
from pocket_music.error_contracts import CODES, SCHEMA_V3
from pocket_music.errors import PocketError


def _write_sine_wav(path: Path, *, sample_rate: int = 44100, duration_s: float = 0.5, freq: float = 440.0) -> Path:
    n_frames = int(sample_rate * duration_s)
    samples = [int(0.4 * 32767 * math.sin(2.0 * math.pi * freq * i / sample_rate)) for i in range(n_frames)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{n_frames}h", *samples))
    return path


def _assert_valid_v3_error(payload: dict) -> None:
    assert isinstance(payload, dict)
    assert payload.get("schema") == SCHEMA_V3
    assert payload.get("code") in CODES
    assert isinstance(payload.get("error"), str) and payload["error"]
    assert isinstance(payload.get("message"), str) and payload["message"]
    assert set(payload) <= {"schema", "code", "error", "message", "hint"}
    if "hint" in payload:
        assert isinstance(payload["hint"], str) and 1 <= len(payload["hint"]) <= 280


def _serve(config: ClaspConfig):
    server = make_clasp_server(config, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _call(server, path: str, *, data=None, headers=None, method=None, auth="csrf"):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    req_headers: dict[str, str] = {}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
        if auth == "csrf":
            req_headers["Origin"] = server.origin
            req_headers["X-Pocket-CSRF"] = server.gateway.config.csrf_token
        elif auth == "bearer":
            req_headers["Authorization"] = f"Bearer {server.gateway.config.bearer_token}"
        elif auth == "agent":
            req_headers["Authorization"] = f"Bearer {server.gateway.config.agent_token}"
    if headers:
        for k, v in headers.items():
            if v is None:
                req_headers.pop(k, None)
            else:
                req_headers[k] = v
    body = json.dumps(data).encode("utf-8") if data is not None else None
    conn.request(method or ("POST" if body is not None else "GET"), path, body=body, headers=req_headers)
    resp = conn.getresponse()
    raw = resp.read()
    ctype = resp.headers.get("Content-Type", "")
    parsed = json.loads(raw) if raw and "application/json" in ctype else raw
    status, resp_headers = resp.status, dict(resp.headers)
    conn.close()
    return status, parsed, resp_headers


@pytest.fixture
def clasp_env(tmp_path: Path):
    ws_main = tmp_path / "music"
    ws_ro = tmp_path / "library"
    ws_outside = tmp_path / "outside"
    ws_main.mkdir()
    ws_ro.mkdir()
    ws_outside.mkdir()
    _write_sine_wav(ws_main / "tone.wav")
    _write_sine_wav(ws_ro / "ref.wav", freq=220.0)
    _write_sine_wav(ws_outside / "secret.wav", freq=880.0)
    (ws_main / "notes.txt").write_text("private text\n", encoding="utf-8")

    config = ClaspConfig(
        workspaces=(
            ClaspWorkspace("default", ws_main.resolve(), read_only=False),
            ClaspWorkspace("library", ws_ro.resolve(), read_only=True),
        ),
        include_builtin_apps=False,
    )
    server, thread = _serve(config)
    yield server, ws_main, ws_ro, ws_outside
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_clasp_refuses_non_loopback_host(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    config = ClaspConfig(workspaces=(ClaspWorkspace("default", ws.resolve()),), include_builtin_apps=False)
    with pytest.raises(PocketError, match="127.0.0.1"):
        make_clasp_server(config, host="0.0.0.0")


def test_info_capabilities_and_provider_registry_parity(clasp_env):
    server, ws_main, _, _ = clasp_env
    status, info, headers = _call(server, "/clasp/v1/info")
    assert status == 200
    assert info["schema"] == SCHEMA
    assert info["error_schema"] == SCHEMA_V3
    assert [w["alias"] for w in info["workspaces"]] == ["default", "library"]
    assert str(ws_main) not in json.dumps(info)
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"

    status, caps, _ = _call(server, "/clasp/v1/capabilities")
    assert status == 200
    assert caps["clasp_schema"] == SCHEMA

    status, providers, _ = _call(server, "/clasp/v1/providers")
    assert status == 200
    names = {p["name"] for p in providers["providers"]}
    expected = {row[0] for row in PUBLIC_CAPABILITIES} | {"capabilities_list", "identify_audio"}
    assert expected <= names

    status, detail, _ = _call(server, "/clasp/v1/providers/harmony_progression_create")
    assert status == 200
    assert detail["input_schema"]["additionalProperties"] is False
    assert set(detail["input_schema"]["required"]) == {"store_root", "request_id", "definition"}
    assert detail["requires_request_id"] is True


def test_loopback_security_guards_host_origin_csrf_and_bearer(clasp_env):
    server, _, _, _ = clasp_env
    # Wrong Host header
    status, body, _ = _call(server, "/clasp/v1/info", headers={"Host": "evil.example:80"})
    assert status == 403
    _assert_valid_v3_error(body)

    # Foreign Origin on GET
    status, body, _ = _call(server, "/clasp/v1/info", headers={"Origin": "https://evil.example"})
    assert status == 403
    _assert_valid_v3_error(body)

    # Cross-site Sec-Fetch-Site
    status, body, _ = _call(server, "/clasp/v1/info", headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403
    _assert_valid_v3_error(body)

    # Missing CSRF on POST
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "tone.wav"}},
        auth="none",
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # Bad bearer token
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "tone.wav"}},
        auth="none",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # Valid bearer token (non-browser, no Origin) works
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "tone.wav"}},
        auth="bearer",
    )
    assert status == 200
    assert body["schema"] == RESULT_SCHEMA
    assert body["ok"] is True
    assert body["result"]["sample_rate"] == 44100

    # Bearer token combined with Origin is refused (browser must use CSRF)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "tone.wav"}},
        auth="bearer",
        headers={"Origin": server.origin},
    )
    assert status == 403
    _assert_valid_v3_error(body)


def test_strict_schema_validation_rejects_coercion_and_unknown_args(clasp_env):
    server, _, _, _ = clasp_env
    # Unknown argument
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/capabilities_list",
        data={"arguments": {"not_a_real_param": True}},
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"
    assert "hint" in body

    # String instead of integer (no silent coercion)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/capabilities_list",
        data={"arguments": {"limit": "10"}},
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"
    assert "limit" in body["hint"]

    # Boolean instead of integer
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/capabilities_list",
        data={"arguments": {"limit": True}},
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"


def test_workspace_scoping_blocks_traversal_absolute_symlinks_and_ro_writes(clasp_env):
    server, ws_main, _, ws_outside = clasp_env
    # Traversal with ..
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "../outside/secret.wav"}},
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert str(ws_outside) not in json.dumps(body)

    # Absolute path outside workspace
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": str(ws_outside / "secret.wav")}},
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # Symlink inside workspace pointing outside workspace
    escape_link = ws_main / "escape.wav"
    escape_link.symlink_to(ws_outside / "secret.wav")
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"arguments": {"path": "escape.wav"}},
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # Symlinked directory pointing outside workspace for a write destination
    escape_dir = ws_main / "escape_dir"
    escape_dir.symlink_to(ws_outside)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/aural_build",
        data={"arguments": {"path": "tone.wav", "output_path": "escape_dir/out.aural", "profile": "signal"}},
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert not (ws_outside / "out.aural").exists()

    # Read from read-only library workspace succeeds
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/identify_audio",
        data={"workspace": "library", "arguments": {"path": "ref.wav"}},
    )
    assert status == 200
    assert body["workspace"] == "library"

    # Write into read-only library workspace is refused
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/aural_build",
        data={"workspace": "library", "arguments": {"path": "ref.wav", "output_path": "out.aural", "profile": "signal"}},
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert body["code"] == "unsupported_profile"


def _sample_progression(actor_kind: str = "human", label: str = "ii-V Sketch") -> dict:
    attr = {"actor": "musician", "actor_kind": actor_kind, "statement": "authored sketch", "uncertainty": []}
    return {
        "label": label,
        "clock": {"space": "arrangement_qn", "length_qn": {"n": 8, "d": 1}, "pickup_qn": {"n": 0, "d": 1}},
        "key_regions": [
            {
                "id": "kr-1",
                "span_qn": [{"n": 0, "d": 1}, {"n": 8, "d": 1}],
                "key": {"tonic": {"step": "C", "alter": 0}, "mode": "major"},
                "basis": "authored",
                "attribution": attr,
            }
        ],
        "spans": [
            {
                "span_id": "ch-1",
                "start_qn": {"n": 0, "d": 1},
                "end_qn": {"n": 4, "d": 1},
                "chord": {"kind": "chord", "root": {"step": "D", "alter": 0}, "quality": "m7"},
                "basis": "authored",
                "attribution": attr,
            },
            {
                "span_id": "ch-2",
                "start_qn": {"n": 4, "d": 1},
                "end_qn": {"n": 8, "d": 1},
                "chord": {"kind": "chord", "root": {"step": "G", "alter": 0}, "quality": "7"},
                "basis": "authored",
                "attribution": attr,
            },
        ],
    }


def test_agent_token_cannot_forge_human_attribution(clasp_env):
    server, _, _, _ = clasp_env
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={
            "arguments": {
                "store_root": "store",
                "request_id": "req-forge-1",
                "definition": _sample_progression("human"),
            }
        },
        auth="agent",
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert body["code"] == "unsupported_profile"

    # Same call with actor_kind="agent" succeeds
    agent_prog = _sample_progression("agent")
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={
            "actor_kind": "agent",
            "arguments": {
                "store_root": "store",
                "request_id": "req-agent-1",
                "definition": agent_prog,
            },
        },
        auth="agent",
    )
    assert status == 200, body
    assert body["ok"] is True

    # Conflicting envelope actor_kind vs nested attribution.actor_kind is refused
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={
            "actor_kind": "human",
            "arguments": {
                "store_root": "store",
                "request_id": "req-conflict-kind",
                "definition": agent_prog,
            },
        },
        auth="csrf",
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"


def test_end_to_end_idempotency_aural_and_audit(clasp_env):
    server, ws_main, _, _ = clasp_env
    # Build and inspect an AURAL edition through Clasp
    status, built, _ = _call(
        server,
        "/clasp/v1/providers/aural_build",
        data={"arguments": {"path": "tone.wav", "output_path": "tone.aural", "profile": "signal"}},
    )
    assert status == 200, built
    assert (ws_main / "tone.aural").is_file()

    status, inspected, _ = _call(
        server,
        "/clasp/v1/providers/aural_inspect",
        data={"arguments": {"path": "tone.aural"}},
    )
    assert status == 200, inspected
    assert inspected["result"]["schema"] == "pocket.aural-inspect/v1"
    assert built["result"]["source"]["sha256"] in json.dumps(inspected["result"])

    # Harmony progression idempotent replay + conflict detection (409)
    prog_def = _sample_progression("human", label="ii-V")
    status1, r1, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={"arguments": {"store_root": "store", "request_id": "req-idem-1", "definition": prog_def}},
    )
    assert status1 == 200, r1
    status2, r2, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={"arguments": {"store_root": "store", "request_id": "req-idem-1", "definition": prog_def}},
    )
    assert status2 == 200, r2
    assert r1["result"]["artifacts"]["progression"] == r2["result"]["artifacts"]["progression"]

    # Changed inputs with same request_id -> 409 idempotency_conflict
    changed = _sample_progression("human", label="Different title")
    status3, err3, _ = _call(
        server,
        "/clasp/v1/providers/harmony_progression_create",
        data={"arguments": {"store_root": "store", "request_id": "req-idem-1", "definition": changed}},
    )
    assert status3 == 409, err3
    _assert_valid_v3_error(err3)
    assert err3["code"] == "idempotency_conflict"

    # request_status works through Clasp
    status4, st, _ = _call(
        server,
        "/clasp/v1/providers/request_status",
        data={"arguments": {"store_root": "store", "request_id": "req-idem-1"}},
    )
    assert status4 == 200
    assert st["result"]["status"] == "ok"

    # Audit log recorded the calls
    status5, audit, _ = _call(server, "/clasp/v1/audit?limit=10")
    assert status5 == 200
    assert audit["count"] >= 5
    assert any(e["provider"] == "aural_build" and e["ok"] is True for e in audit["entries"])
    assert any(e["error_code"] == "idempotency_conflict" for e in audit["entries"])


def test_workspace_files_and_audio_range_streaming(clasp_env):
    server, ws_main, _, ws_outside = clasp_env
    (ws_main / ".hidden.wav").write_bytes(b"hidden")
    (ws_main / "link.wav").symlink_to(ws_outside / "secret.wav")

    status, listing, _ = _call(server, "/clasp/v1/workspace/files")
    assert status == 200
    paths = [e["path"] for e in listing["entries"]]
    assert "tone.wav" in paths
    assert ".hidden.wav" not in paths
    assert "link.wav" not in paths
    assert "notes.txt" not in paths

    # Full audio stream
    status, wav_bytes, headers = _call(server, "/clasp/v1/workspace/media/tone.wav")
    assert status == 200
    assert headers["Content-Type"] == "audio/wav"
    assert headers["Accept-Ranges"] == "bytes"
    assert wav_bytes == (ws_main / "tone.wav").read_bytes()

    # Partial byte range stream
    status, chunk, headers = _call(
        server,
        "/clasp/v1/workspace/media/tone.wav",
        headers={"Range": "bytes=0-43"},
    )
    assert status == 206
    assert len(chunk) == 44
    assert headers["Content-Range"].startswith("bytes 0-43/")

    # Invalid range
    status, _, _ = _call(
        server,
        "/clasp/v1/workspace/media/tone.wav",
        headers={"Range": "bytes=99999999-999999999"},
    )
    assert status == 416

    # Non-audio file refused
    status, err, _ = _call(server, "/clasp/v1/workspace/media/notes.txt")
    assert status == 403
    _assert_valid_v3_error(err)

    # Symlink escape refused
    status, err, _ = _call(server, "/clasp/v1/workspace/media/link.wav")
    assert status == 403
    _assert_valid_v3_error(err)


def test_read_only_gateway_and_domain_allowlist(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _write_sine_wav(ws / "a.wav")
    config = ClaspConfig(
        workspaces=(ClaspWorkspace("default", ws.resolve()),),
        read_only=True,
        allowed_domains=("audio",),
        include_builtin_apps=False,
    )
    server, thread = _serve(config)
    try:
        # Read-only audio call allowed
        status, _, _ = _call(server, "/clasp/v1/providers/identify_audio", data={"arguments": {"path": "a.wav"}})
        assert status == 200

        # Mutating audio call refused by read-only
        status, err, _ = _call(
            server,
            "/clasp/v1/providers/aural_build",
            data={"arguments": {"path": "a.wav", "output_path": "a.aural", "profile": "signal"}},
        )
        assert status == 403
        _assert_valid_v3_error(err)
        assert err["code"] == "unsupported_profile"

        # Disallowed domain refused
        status, err, _ = _call(
            server,
            "/clasp/v1/providers/harmony_progression_query",
            data={"arguments": {"store_root": "store", "progression": {"schema": "pocket.artifact-handle/v1", "artifact_uri": "x", "sha256": "0" * 64, "artifact_schema": "y"}}},
        )
        assert status == 403
        _assert_valid_v3_error(err)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_community_app_mount_csrf_injection_and_sdk_serving(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    app_dir = tmp_path / "custom-app"
    app_dir.mkdir()
    (app_dir / "manifest.json").write_text(
        json.dumps({
            "schema": APP_MANIFEST_SCHEMA,
            "title": "My Custom Tuner",
            "description": "Community test micro-app",
            "version": "1.0.0",
            "domains": ["audio"],
        }),
        encoding="utf-8",
    )
    (app_dir / "index.html").write_text("<!doctype html><html><head><title>Tuner</title></head><body>Hi</body></html>", encoding="utf-8")
    (app_dir / "app.js").write_text("export const ok = true;\n", encoding="utf-8")

    mount = load_app_mount("my-tuner", app_dir)
    config = ClaspConfig(
        workspaces=(ClaspWorkspace("default", ws.resolve()),),
        app_mounts=(mount,),
        include_builtin_apps=False,
    )
    server, thread = _serve(config)
    try:
        # Index page injects CSRF meta tag
        status, html, headers = _call(server, "/")
        assert status == 200
        assert f'content="{config.csrf_token}"'.encode() in html
        assert "default-src 'self'" in headers["Content-Security-Policy"]

        # Browser SDK served cleanly
        status, sdk, headers = _call(server, "/clasp/v1/client.mjs")
        assert status == 200
        assert "text/javascript" in headers["Content-Type"]
        assert b"export class ClaspClient" in sdk

        # Mounted app HTML served with CSRF tag
        status, app_html, _ = _call(server, "/apps/my-tuner/")
        assert status == 200
        assert b"Tuner" in app_html
        assert f'content="{config.csrf_token}"'.encode() in app_html

        # Mounted app info appears in /clasp/v1/info
        status, info, _ = _call(server, "/clasp/v1/info")
        assert status == 200
        assert [a["app_id"] for a in info["apps"]] == ["my-tuner"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_all_registered_provider_path_parameters_are_scoped():
    from pocket_music.clasp import _is_path_key
    from pocket_music.clasp_schemas import build_provider_registry

    registry = build_provider_registry()
    missed = []
    for name, spec in registry.items():
        for param, param_obj in spec.signature.parameters.items():
            if param == "profile" or param.endswith("_profile") or (param.endswith("_profiles") and "path" not in param):
                continue
            if param_obj.annotation in (bool, "bool"):
                continue
            if any(tok in param for tok in ("path", "dir", "root", "file", "als", "executable")) and not _is_path_key(param):
                missed.append((name, param))
    assert missed == [], f"Unscoped path-like provider parameters: {missed}"


def test_audit_crate_candidates_scopes_paths_list(clasp_env):
    server, _, _, ws_outside = clasp_env
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/audit_crate_candidates",
        data={"arguments": {"paths": ["tone.wav", str(ws_outside / "outside.wav")]}},
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"


def test_aural_harmonic_compatibility_scopes_aural_path_a_and_b(clasp_env):
    server, _, _, ws_outside = clasp_env
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/aural_harmonic_compatibility",
        data={
            "arguments": {
                "aural_path_a": str(ws_outside / "outside_a.aural"),
                "aural_path_b": "tone.aural",
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"

    status, body, _ = _call(
        server,
        "/clasp/v1/providers/aural_harmonic_compatibility",
        data={
            "arguments": {
                "aural_path_a": "tone.aural",
                "aural_path_b": "../outside/outside_b.aural",
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"


def test_overlapping_readonly_workspace_blocks_writes_via_parent(tmp_path: Path):
    parent = tmp_path / "studio"
    child_ro = parent / "library"
    child_ro.mkdir(parents=True)
    _write_sine_wav(parent / "lead.wav")

    config = ClaspConfig(
        workspaces=(
            ClaspWorkspace("default", parent.resolve(), read_only=False),
            ClaspWorkspace("library", child_ro.resolve(), read_only=True),
        ),
        include_builtin_apps=False,
    )
    server, thread = _serve(config)
    try:
        # Relative path through writable parent targeting read-only child
        status, body, _ = _call(
            server,
            "/clasp/v1/providers/aural_build",
            data={"arguments": {"path": "lead.wav", "output_path": "library/blocked.aural", "profile": "signal"}},
        )
        assert status == 403
        _assert_valid_v3_error(body)
        assert body["code"] == "unsupported_profile"
        assert not (child_ro / "blocked.aural").exists()

        # Absolute path targeting read-only child
        status, body, _ = _call(
            server,
            "/clasp/v1/providers/aural_build",
            data={"arguments": {"path": "lead.wav", "output_path": str(child_ro / "blocked2.aural"), "profile": "signal"}},
        )
        assert status == 403
        _assert_valid_v3_error(body)
        assert body["code"] == "unsupported_profile"
        assert not (child_ro / "blocked2.aural").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_write_token_file_tightens_existing_permissions(tmp_path: Path):
    import os
    import stat

    from pocket_music.clasp import _write_token_file

    token_file = tmp_path / "clasp.token"
    token_file.write_text("old-token\n", encoding="utf-8")
    os.chmod(token_file, 0o644)
    _write_token_file(token_file, "fresh-secret")
    mode = stat.S_IMODE(token_file.stat().st_mode)
    assert mode == 0o600
    assert token_file.read_text(encoding="utf-8") == "fresh-secret\n"

    # Symlink target must be refused
    target = tmp_path / "real.token"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.token"
    link.symlink_to(target)
    with pytest.raises(OSError):
        _write_token_file(link, "should-fail")


def test_parse_workspace_spec(tmp_path: Path):
    ws = tmp_path / "demo"
    ws.mkdir()
    parsed = parse_workspace_spec(f"studio={ws}:ro")
    assert parsed.alias == "studio"
    assert parsed.root == ws.resolve()
    assert parsed.read_only is True


def test_discover_apps_dir_mounts_subfolders_and_skips_symlinks(tmp_path: Path):
    from pocket_music.clasp import discover_apps_dir

    apps_root = tmp_path / "apps"
    apps_root.mkdir()
    for name in ("alpha", "beta"):
        sub = apps_root / name
        sub.mkdir()
        (sub / "index.html").write_text(f"<!doctype html><html><body>{name}</body></html>", encoding="utf-8")
    (apps_root / ".hidden").mkdir()
    (apps_root / ".hidden" / "index.html").write_text("hidden", encoding="utf-8")
    outside = tmp_path / "outside-app"
    outside.mkdir()
    (outside / "index.html").write_text("outside", encoding="utf-8")
    (apps_root / "linked").symlink_to(outside)

    mounts = discover_apps_dir(apps_root)
    assert [m.app_id for m in mounts] == ["alpha", "beta"]


def test_cli_clasp_parser_options(tmp_path: Path):
    from pocket_music.cli import parser

    ws = tmp_path / "ws"
    ws.mkdir()
    parsed = parser().parse_args([
        "clasp",
        "--workspace",
        f"studio={ws}",
        "--apps-dir",
        str(ws),
        "--port",
        "0",
        "--read-only",
        "--allow-domain",
        "audio",
        "--actor-kind-policy",
        "human_only",
    ])
    assert parsed.command == "clasp"
    assert parsed.workspace == [f"studio={ws}"]
    assert parsed.apps_dirs == [str(ws)]
    assert parsed.read_only is True
    assert parsed.allow_domains == ["audio"]
    assert parsed.actor_kind_policy == "human_only"


def test_clasp_blocks_executable_overrides_and_manifest_workspace_escapes(clasp_env):
    server, ws_main, _, ws_outside = clasp_env
    _write_sine_wav(ws_main / "full_set_render.wav", duration_s=10.0)
    (ws_main / "evil.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    bm_ok = ws_main / "bm_ok.json"
    bm_ok.write_text(
        json.dumps({
            "slots": [
                {"label": "S1", "native_bpm": 128.0, "arr_start_beat": 0.0, "arr_end_beat": 16.0, "collected_file": "tone.wav"},
            ],
            "aux_clips": [],
        }),
        encoding="utf-8",
    )
    ap_ok = ws_main / "ap_ok.json"
    ap_ok.write_text(
        json.dumps({"full_set_render_path": "full_set_render.wav", "transitions": []}),
        encoding="utf-8",
    )

    # 1. Host binary override (/bin/sh) on ffmpeg_executable is refused (403)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/set_export_deliverables",
        data={
            "arguments": {
                "build_manifest_path": "bm_ok.json",
                "audition_plan_path": "ap_ok.json",
                "output_dir": "deliv_blocked_1",
                "title": "Blocked",
                "ffmpeg_executable": "/bin/sh",
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # 2. Workspace-local script override (evil.sh) on ffmpeg_executable is also refused (403)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/set_export_deliverables",
        data={
            "arguments": {
                "build_manifest_path": "bm_ok.json",
                "audition_plan_path": "ap_ok.json",
                "output_dir": "deliv_blocked_2",
                "title": "Blocked",
                "ffmpeg_executable": "evil.sh",
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)

    # 3. Default ffmpeg_executable ("ffmpeg") is allowed through Clasp
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/set_export_deliverables",
        data={
            "arguments": {
                "build_manifest_path": "bm_ok.json",
                "audition_plan_path": "ap_ok.json",
                "output_dir": "deliv_ok",
                "title": "Allowed",
                "ffmpeg_executable": "ffmpeg",
            }
        },
    )
    assert status == 200, body
    assert body["result"]["schema"] == "pocket.set-deliverables/v1"

    # 4. Re-exporting over existing deliverables is refused cleanly with valid v3 error (no silent overwrite)
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/set_export_deliverables",
        data={
            "arguments": {
                "build_manifest_path": "bm_ok.json",
                "audition_plan_path": "ap_ok.json",
                "output_dir": "deliv_ok",
                "title": "Allowed",
            }
        },
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "io_error"

    # 5. audition_plan.json referencing full_set_render_path outside Clasp workspace is refused (403)
    ap_escape = ws_main / "ap_escape.json"
    ap_escape.write_text(
        json.dumps({"full_set_render_path": str(ws_outside / "secret.wav"), "transitions": []}),
        encoding="utf-8",
    )
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/set_export_deliverables",
        data={
            "arguments": {
                "build_manifest_path": "bm_ok.json",
                "audition_plan_path": "ap_escape.json",
                "output_dir": "deliv_escape",
                "title": "Escape",
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)
    assert str(ws_outside) not in json.dumps(body)

    # 6. audit_complex_set_execution refuses manifest collected_file / source_path escaping workspace (403)
    for bad_clip in (
        {"label": "EscapeCF", "native_bpm": 128.0, "arr_start_beat": 0.0, "arr_end_beat": 16.0, "collected_file": "../outside/secret.wav"},
        {"label": "EscapeSP", "native_bpm": 128.0, "arr_start_beat": 0.0, "arr_end_beat": 16.0, "source_path": str(ws_outside / "secret.wav")},
    ):
        bm_escape = ws_main / "bm_escape.json"
        bm_escape.write_text(json.dumps({"slots": [bad_clip, bad_clip], "aux_clips": []}), encoding="utf-8")
        status, body, _ = _call(
            server,
            "/clasp/v1/providers/audit_complex_set_execution",
            data={"arguments": {"build_manifest_path": "bm_escape.json"}},
        )
        assert status == 403
        _assert_valid_v3_error(body)
        assert str(ws_outside) not in json.dumps(body)

    # 7. check_seam_energy scopes nested slots/aux_clips source_path and emits valid v3 error on empty slots
    status, body, _ = _call(
        server,
        "/clasp/v1/providers/check_seam_energy",
        data={
            "arguments": {
                "slots": [{"source_path": str(ws_outside / "secret.wav"), "native_bpm": 120.0, "duration_beats": 16.0}],
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)

    status, body, _ = _call(
        server,
        "/clasp/v1/providers/check_seam_energy",
        data={
            "arguments": {
                "slots": [{"source_path": "tone.wav", "native_bpm": 120.0, "duration_beats": 16.0}],
                "aux_clips": [{"source_path": "../outside/secret.wav", "arr_start_beat": 0.0, "duration_beats": 8.0}],
            }
        },
    )
    assert status == 403
    _assert_valid_v3_error(body)

    status, body, _ = _call(
        server,
        "/clasp/v1/providers/check_seam_energy",
        data={"arguments": {"slots": []}},
    )
    assert status == 400
    _assert_valid_v3_error(body)
    assert body["code"] == "invalid_arguments"


def test_set_render_audit_json_out_path_readonly_and_overwrite_gating(tmp_path: Path):
    from test_set_render_audit import _make_fixture

    ws_rw = tmp_path / "rw"
    ws_ro = tmp_path / "ro"
    ws_out = tmp_path / "outside"
    ws_rw.mkdir()
    ws_ro.mkdir()
    ws_out.mkdir()

    b_rw, a_rw = _make_fixture(ws_rw)
    _make_fixture(ws_ro)

    config = ClaspConfig(
        workspaces=(
            ClaspWorkspace("default", ws_rw.resolve(), read_only=False),
            ClaspWorkspace("library", ws_ro.resolve(), read_only=True),
        ),
        include_builtin_apps=False,
    )
    server, thread = _serve(config)
    try:
        # 1. Read-only workspace succeeds when json_out_path is omitted/None
        status, body, _ = _call(
            server,
            "/clasp/v1/providers/set_render_audit",
            data={
                "workspace": "library",
                "arguments": {"build_dir": "build", "audition_dir": "audition", "json_out_path": None},
            },
        )
        assert status == 200, body
        assert body["result"]["schema"] == "pocket.set-render-audit/v1"

        # 2. Read-only workspace refuses non-None json_out_path with 403
        status, err, _ = _call(
            server,
            "/clasp/v1/providers/set_render_audit",
            data={
                "workspace": "library",
                "arguments": {"build_dir": "build", "audition_dir": "audition", "json_out_path": "audit.json"},
            },
        )
        assert status == 403, err
        _assert_valid_v3_error(err)
        assert err["code"] == "unsupported_profile"
        assert not (ws_ro / "audit.json").exists()

        # 3. Traversal outside workspace via json_out_path is refused with 403
        status, err, _ = _call(
            server,
            "/clasp/v1/providers/set_render_audit",
            data={
                "arguments": {
                    "build_dir": "build",
                    "audition_dir": "audition",
                    "json_out_path": "../outside/escaped.json",
                }
            },
        )
        assert status == 403, err
        _assert_valid_v3_error(err)
        assert err["code"] == "invalid_arguments"
        assert not (ws_out / "escaped.json").exists()

        # 4. Writable workspace writes fresh json_out_path once, then refuses overwrite
        status, ok_body, _ = _call(
            server,
            "/clasp/v1/providers/set_render_audit",
            data={
                "arguments": {
                    "build_dir": str(b_rw.relative_to(ws_rw)),
                    "audition_dir": str(a_rw.relative_to(ws_rw)),
                    "json_out_path": "audit_out.json",
                }
            },
        )
        assert status == 200, ok_body
        written_bytes = (ws_rw / "audit_out.json").read_bytes()
        assert len(written_bytes) > 50

        status, dup_err, _ = _call(
            server,
            "/clasp/v1/providers/set_render_audit",
            data={
                "arguments": {
                    "build_dir": "build",
                    "audition_dir": "audition",
                    "json_out_path": "audit_out.json",
                }
            },
        )
        assert status == 400, dup_err
        _assert_valid_v3_error(dup_err)
        assert (ws_rw / "audit_out.json").read_bytes() == written_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # 5. Global read_only=True gateway also allows json_out_path=None and blocks non-None json_out_path
    ro_gw_config = ClaspConfig(
        workspaces=(ClaspWorkspace("default", ws_rw.resolve(), read_only=False),),
        read_only=True,
        include_builtin_apps=False,
    )
    server_ro, thread_ro = _serve(ro_gw_config)
    try:
        status, body, _ = _call(
            server_ro,
            "/clasp/v1/providers/set_render_audit",
            data={"arguments": {"build_dir": "build", "audition_dir": "audition"}},
        )
        assert status == 200, body

        status, err, _ = _call(
            server_ro,
            "/clasp/v1/providers/set_render_audit",
            data={"arguments": {"build_dir": "build", "audition_dir": "audition", "json_out_path": "blocked.json"}},
        )
        assert status == 403, err
        _assert_valid_v3_error(err)
        assert err["code"] == "unsupported_profile"
        assert not (ws_rw / "blocked.json").exists()
    finally:
        server_ro.shutdown()
        server_ro.server_close()
        thread_ro.join(timeout=2)
