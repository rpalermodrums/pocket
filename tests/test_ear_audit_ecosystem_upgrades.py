# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for the 5 post-ear-training-audit Pocket ecosystem upgrades:
1. Split-register jazz harmony crossover (130.8-174.6 Hz), CQT overtone peeling, and rootless/shell disambiguation.
2. Weight-free deterministic polyphonic note hypotheses (aural_build, aural_enrich, and -24 dBFS headroom resilience).
3. Unpulsed / sustained-audio confidence gating in Chalk tempo & swing profiling.
4. Extended deterministic jazz voicing profiles (close_ear_reference, sixth_dim_drop2, upper_structure_triad, quartal_functional).
5. Bounded scratch WAV ingest (user_recording & synthesized_reference) across Python/CLI/MCP/Clasp + opt-in AudioWorklet test tap.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import subprocess
import sys
import threading
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import pocket_music
from pocket_music.aural_build import aural_build
from pocket_music.aural_enrich import aural_enrich
from pocket_music.aural_store import aural_query
from pocket_music.aural_tools import aural_validate
from pocket_music.chalk import chalk_transcribe
from pocket_music.chalk_analysis import analyze_musical_profile, estimate_tempo_and_feel
from pocket_music.clasp import DEFAULT_MAX_BODY_BYTES, ClaspConfig, ClaspWorkspace, make_clasp_server
from pocket_music.errors import PocketError
from pocket_music.harmony_progression import harmony_progression_create, harmony_progression_edit, harmony_progression_query
from pocket_music.harmony_voicing import (
    ALL_VOICING_PROFILES,
    EXTENDED_VOICING_PROFILES,
    VOICING_PROFILES,
    harmony_voicing_propose,
)
from pocket_music.material import material_query
from pocket_music.mcp_server import build_server
from pocket_music.midi_reference_render import midi_reference_render
from pocket_music.scratch_ingest import workspace_ingest_scratch_wav
from pocket_music.time_maps import musical_time

SR = 48000


def _attr(actor: str = "musician", kind: str = "human") -> dict:
    return {"actor": actor, "actor_kind": kind, "statement": "Regression test", "uncertainty": []}


def _synth_rhodes_chord(
    upper_midis: list[int],
    dur_sec: float,
    *,
    bass_midi: int | None = None,
    gain: float = 0.06,
    sr: int = SR,
) -> np.ndarray:
    """Synthesize a realistic Rhodes + upright bass chord with strong 2f/3f harmonics at studio headroom."""
    n = round(dur_sec * sr)
    t = np.arange(n, dtype=np.float64) / float(sr)
    sig = np.zeros(n, dtype=np.float64)
    if bass_midi is not None:
        fb = 440.0 * (2.0 ** ((bass_midi - 69.0) / 12.0))
        sig += (1.0 * np.sin(2 * np.pi * fb * t) + 0.62 * np.sin(2 * np.pi * 2 * fb * t) + 0.34 * np.sin(2 * np.pi * 3 * fb * t)) * np.exp(-t / 1.8) * 1.35
    for m in upper_midis:
        f = 440.0 * (2.0 ** ((m - 69.0) / 12.0))
        sig += (1.0 * np.sin(2 * np.pi * f * t) + 0.40 * np.sin(2 * np.pi * 2 * f * t) + 0.22 * np.sin(2 * np.pi * 3 * f * t)) * np.exp(-t / 1.5) * 0.75
    atk = min(300, n // 12)
    if atk > 0:
        sig[:atk] *= np.linspace(0.0, 1.0, atk)
        sig[-atk:] *= np.linspace(1.0, 0.0, atk)
    pk = max(float(np.max(np.abs(sig))), 1e-9)
    mono = (sig / pk) * gain
    return np.column_stack([mono, mono])


def test_workstream1_rootless_shell_bbmaj7_disambiguation_and_c3_crossover(tmp_path):
    # 1. Bb2 (MIDI 46, 116.5 Hz) + [D4(62), F4(65), A4(69)] shell/rootless Bbmaj7 (NOT F6!)
    c_bbmaj7 = _synth_rhodes_chord([62, 65, 69], 1.6, bass_midi=46, gain=0.075)
    # 2. D3 (MIDI 50, 146.83 Hz — inside former [130.8, 164.8) Hz dead zone!) + [F4(65), A4(69), C5(72)] -> Dm7 (NOT F!)
    c_dm7_c3zone = _synth_rhodes_chord([65, 69, 72], 1.6, bass_midi=50, gain=0.075)
    # 3. Genuine slash chord: G2 (MIDI 43) + [F4(65), A4(69), C5(72)] -> F/G (or G7sus4)
    c_slash = _synth_rhodes_chord([65, 69, 72], 1.6, bass_midi=43, gain=0.075)

    pcm = np.vstack([c_bbmaj7, c_dm7_c3zone, c_slash])
    wav = tmp_path / "ws1.wav"
    sf.write(wav, pcm, SR, subtype="DOUBLE")

    base = str(tmp_path / "base.aural")
    aural_build(path=str(wav), output_path=base, profile="signal")
    out = str(tmp_path / "jazz.aural")
    bb_key = {"tonic": {"step": "B", "alter": -1}, "mode": "major"}
    aural_enrich(
        path=base,
        audio_path=str(wav),
        output_path=out,
        harmony_profile="jazz_v1",
        beat_grid={"mode": "beat_grid_frames", "frames": [0, round(1.6 * SR), round(3.2 * SR), len(pcm)]},
        key_context=bb_key,
    )
    assert aural_validate(path=out)["valid"] is True

    chords = aural_query(path=out, start_frame=0, end_frame=len(pcm), layer="harmony.chord")["rows"]
    assert len(chords) == 3
    assert chords[0]["value"]["label"] == "Bbmaj7"
    assert chords[1]["value"]["bass_salient"] is True
    assert chords[1]["value"]["label"] == "Dm7"
    assert chords[2]["value"]["label"] in ("F/G", "G7sus4")


def test_workstream2_weight_free_polyphonic_notes_at_quiet_headroom(tmp_path):
    # -24 dBFS peak headroom (gain=0.063), previously wiped out by hardcoded 0.004 VQT floor!
    chord_a = _synth_rhodes_chord([60, 64, 67, 71], 1.4, bass_midi=48, gain=0.063)
    chord_b = _synth_rhodes_chord([62, 65, 69, 72], 1.4, bass_midi=50, gain=0.063)
    pcm = np.vstack([chord_a, chord_b])
    wav = tmp_path / "quiet_poly.wav"
    sf.write(wav, pcm, SR, subtype="FLOAT")

    built_path = str(tmp_path / "poly_build.aural")
    res = aural_build(path=str(wav), output_path=built_path, profile="signal", include_polyphonic_notes=True)
    assert aural_validate(path=built_path)["valid"] is True
    assert res["polyphonic_notes"]["counts"]["pitch.note"] >= 8

    rows = aural_query(path=built_path, start_frame=0, end_frame=len(pcm), layer="pitch.note")["rows"]
    assert all(r["basis"] == "hypothesis" for r in rows)
    assert all(r["value"]["automatic_edit_authorized"] is False for r in rows)
    first_half_midis = {r["value"]["midi_note"] for r in rows if r["start_frame"] < round(0.7 * SR)}
    assert {48, 60, 64, 67, 71} <= first_half_midis

    # Also verify aural_enrich(..., include_polyphonic_notes=True, analyze_master=False)
    sig_only = str(tmp_path / "sig_only.aural")
    enr_poly = str(tmp_path / "enr_poly.aural")
    aural_build(path=str(wav), output_path=sig_only, profile="signal")
    enr_res = aural_enrich(
        path=sig_only,
        audio_path=str(wav),
        output_path=enr_poly,
        analyze_master=False,
        include_polyphonic_notes=True,
    )
    assert aural_validate(path=enr_poly)["valid"] is True
    assert enr_res["passes"][0]["analysis"]["counts"]["pitch.note"] >= 8


def test_workstream3_unpulsed_sustained_chord_abstains_from_false_swing(tmp_path):
    # Two static ear-training chords (tonic anchor + target chord = 2 attacks total across 4.6s)
    anchor = _synth_rhodes_chord([62, 65, 69], 2.2, bass_midi=46, gain=0.075)
    gap = np.zeros((round(0.1 * SR), 2), dtype=np.float64)
    target = _synth_rhodes_chord([60, 65, 69, 74], 2.3, bass_midi=45, gain=0.075)
    pcm = np.vstack([anchor, gap, target])
    wav = tmp_path / "two_chords.wav"
    sf.write(wav, pcm, SR, subtype="PCM_16")

    tf = estimate_tempo_and_feel(pcm, SR)
    assert tf["pulse_detected"] is False
    assert tf["tempo_bpm"] is None
    assert tf["feel"] == "unpulsed"
    assert tf["is_swing"] is False
    assert tf["swing_ratio"] is None

    prof = analyze_musical_profile(str(wav))
    assert prof["tempo_and_feel"]["pulse_detected"] is False
    assert prof["tempo_and_feel"]["tempo_bpm"] is None
    assert prof["style_hypotheses"][0]["style"] == "sustained_or_rubato_harmony"
    assert prof["instrumentation"]["bass_present"] is True

    chalk_out = str(tmp_path / "two_chords.aural")
    tr = chalk_transcribe(output_path=chalk_out, audio_path=str(wav), tonal_focus=True, extract_harmony=True)
    assert tr["clock_basis"] == "proportional_unpulsed_fallback"
    assert tr["parts"][0]["id"] == "piano"
    assert tr["parts"][0]["raw_note_count"] >= 7


def test_workstream4_extended_jazz_voicing_profiles_and_reference_render(tmp_path):
    assert len(VOICING_PROFILES) == 4
    assert len(EXTENDED_VOICING_PROFILES) == 4
    assert len(ALL_VOICING_PROFILES) == 8

    store = str(tmp_path / "store")
    tm_h = musical_time(
        "create",
        store,
        request_id="req-tm",
        definition={
            "source_context": {
                "schema": "pocket.time-context/v1",
                "context_id": "ear-ref-clock-108",
                "attribution": "Synthetic test clock",
            },
            "domain_qn": {"start": {"n": 0, "d": 1}, "end": {"n": 12, "d": 1}},
            "tempo": [{"at_qn": {"n": 0, "d": 1}, "bpm": {"n": 108, "d": 1}, "interpolation": "step"}],
            "host_origin": {"arrangement_qn": {"n": 0, "d": 1}, "host_seconds": {"n": 0, "d": 1}},
        },
    )["artifacts"]["time_map"]

    prog_h = harmony_progression_create(
        store,
        "req-prog-ext",
        {
            "label": "Dm7 - G7(b9,13) - Cmaj7(#11)",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 12, "d": 1}},
            "key_regions": [
                {
                    "id": "kr1",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 12, "d": 1}],
                    "key": {"tonic": {"step": "C", "alter": 0}, "mode": "major"},
                    "basis": "authored",
                    "attribution": _attr(),
                }
            ],
            "spans": [
                {
                    "span_id": "s1",
                    "start_qn": {"n": 0, "d": 1},
                    "end_qn": {"n": 4, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "D", "alter": 0}, "quality": "m7", "extensions": ["9"]},
                    "basis": "authored",
                    "attribution": _attr(),
                },
                {
                    "span_id": "s2",
                    "start_qn": {"n": 4, "d": 1},
                    "end_qn": {"n": 8, "d": 1},
                    "chord": {
                        "kind": "chord",
                        "root": {"step": "G", "alter": 0},
                        "quality": "7",
                        "extensions": ["13"],
                        "alterations": ["b9"],
                        "upper_structure": {"root": {"step": "E", "alter": 0}, "quality": "maj"},
                    },
                    "basis": "authored",
                    "attribution": _attr(),
                },
                {
                    "span_id": "s3",
                    "start_qn": {"n": 8, "d": 1},
                    "end_qn": {"n": 12, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "C", "alter": 0}, "quality": "maj7", "alterations": ["#11"]},
                    "basis": "authored",
                    "attribution": _attr(),
                },
            ],
        },
    )["artifacts"]["progression"]

    res = harmony_voicing_propose(
        store,
        "req-vp-8",
        {
            "label": "All 8 voicing profiles",
            "progression": prog_h,
            "voicing_profiles": list(ALL_VOICING_PROFILES),
            "register_bounds": {"bass_midi": [36, 53], "comp_midi": [48, 84]},
        },
    )
    assert res["candidate_count"] == 8
    by_prof = {c["voicing_profile"]: c for c in res["candidates"]}
    for p in EXTENDED_VOICING_PROFILES:
        assert by_prof[p]["abstained_spans"] == []
        assert by_prof[p]["generated_note_count"] >= 12

    # Verify close_ear_reference/v1 preserves all 5 tones of Dm9 (D, F, A, C, E) on span 1
    close_ev = material_query(by_prof["close_ear_reference/v1"]["material"], store, query="events")["records"]
    s1_pcs = {n["pitch"]["midi_note"] % 12 for n in close_ev if n["onset"]["n"] == 0}
    assert s1_pcs == {2, 5, 9, 0, 4}

    # Verify upper_structure_triad/v1 voices E major triad {E=4, G#=8, B=11} above {B=11, F=5} guide shell on G7(b9,13)
    ust_ev = material_query(by_prof["upper_structure_triad/v1"]["material"], store, query="events")["records"]
    s2_comp = sorted(n["pitch"]["midi_note"] for n in ust_ev if n["onset"]["n"] == 4 and n["role_ref"] == "comp")
    assert len(s2_comp) == 5
    assert [m % 12 for m in s2_comp[-3:]] == [4, 8, 11]

    # Verify quartal_functional/v1 avoids minor-3rd Bb (10) on G7 (span 2) and voices F-B-E-A {5, 11, 4, 9}
    qf_ev = material_query(by_prof["quartal_functional/v1"]["material"], store, query="events")["records"]
    s2_qf_pcs = [n["pitch"]["midi_note"] % 12 for n in sorted(qf_ev, key=lambda x: x["pitch"]["midi_note"]) if n["onset"]["n"] == 4 and n["role_ref"] == "comp"]
    assert s2_qf_pcs == [5, 11, 4, 9]

    # Render UST candidate through midi_reference_render
    rnd = midi_reference_render(
        store,
        "req-rnd-ust",
        by_prof["upper_structure_triad/v1"]["material"],
        tm_h,
        sample_rate=48000,
        channels=2,
    )
    assert rnd["artifacts"]["audio"]["sha256"]

    # Verify transpose_all transposes explicit upper_structure.root (G7 w/ E maj -> A7 w/ F# maj)
    tr_prog_h = harmony_progression_edit(
        store,
        "req-prog-tr-ust",
        prog_h,
        [{"op": "transpose_all", "diatonic_steps": 1, "chromatic_semitones": 2}],
        _attr(),
    )["artifacts"]["progression"]
    tr_spans = harmony_progression_query(store, tr_prog_h, section="spans")["items"]
    tr_s2 = next(sp for sp in tr_spans if sp["span_id"] == "s2")
    assert tr_s2["chord"]["root"] == {"step": "A", "alter": 0}
    assert tr_s2["chord"]["upper_structure"] == {"root": {"step": "F", "alter": 1}, "quality": "maj"}

    tr_ust = harmony_voicing_propose(
        store,
        "req-vp-ust-tr",
        {
            "label": "Transposed UST",
            "progression": tr_prog_h,
            "voicing_profiles": ["upper_structure_triad/v1"],
            "register_bounds": {"bass_midi": [36, 53], "comp_midi": [48, 84]},
        },
    )["candidates"][0]
    tr_ust_ev = material_query(tr_ust["material"], store, query="events")["records"]
    tr_s2_comp = sorted(n["pitch"]["midi_note"] for n in tr_ust_ev if n["onset"]["n"] == 4 and n["role_ref"] == "comp")
    assert [m % 12 for m in tr_s2_comp[-3:]] == [6, 10, 1]  # F#, A#, C# over A7 guide shell!


def test_workstream5_scratch_wav_ingest_clasp_mcp_cli_and_test_tap(tmp_path):
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    ro_dir = tmp_path / "readonly_ws"
    ro_dir.mkdir()

    pcm = _synth_rhodes_chord([62, 65, 69], 1.5, bass_midi=46, gain=0.12)
    buf = io.BytesIO()
    sf.write(buf, pcm, SR, format="WAV", subtype="PCM_16")
    wav_bytes = buf.getvalue()
    b64 = base64.b64encode(wav_bytes).decode("ascii")

    # 1. Direct Python library call (synthesized_reference) + CLI & MCP registration check
    assert callable(pocket_music.workspace_ingest_scratch_wav)
    mcp_tools = set(build_server()._tool_manager._tools.keys())
    assert "workspace_ingest_scratch_wav" in mcp_tools

    direct_store = str(ws_dir / "direct-store")
    r_direct = workspace_ingest_scratch_wav(
        store_root=direct_store,
        request_id="ingest-direct-1",
        wav_base64=b64,
        source_origin="synthesized_reference",
        attribution=_attr("ear-app", "agent"),
        label="Bb Major 7th Prompt",
    )
    assert Path(r_direct["capture_path"]).read_bytes() == wav_bytes
    assert r_direct["asset"]["frames"] == len(pcm)

    # CLI parity check
    cli_spec = tmp_path / "cli_ingest.json"
    cli_spec.write_text(
        json.dumps({
            "store_root": str(ws_dir / "cli-store"),
            "request_id": "ingest-cli-1",
            "wav_base64": b64,
            "source_origin": "user_recording",
            "attribution": _attr("student", "human"),
        }),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", "workspace-ingest-scratch-wav", "--spec", str(cli_spec)],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["source_origin"] == "user_recording"

    # Non-WAV / corrupt bytes refused cleanly
    with pytest.raises(PocketError):
        workspace_ingest_scratch_wav(
            store_root=direct_store,
            request_id="ingest-bad",
            wav_base64=base64.b64encode(b"not-a-riff-wave-file-at-all-12345678901234567890").decode("ascii"),
            source_origin="user_recording",
            attribution=_attr(),
        )

    # 2. Clasp HTTP loopback round-trip + CSRF/RO guards + opt-in AudioWorklet test tap
    cfg_default = ClaspConfig(
        workspaces=(
            ClaspWorkspace(alias="main", root=ws_dir, read_only=False),
            ClaspWorkspace(alias="ro", root=ro_dir, read_only=True),
        ),
        enable_test_tap=False,
    )
    srv_default = make_clasp_server(cfg_default, port=0)
    th1 = threading.Thread(target=srv_default.serve_forever, daemon=True)
    th1.start()
    def _http_req(srv, method: str, path: str, *, body: bytes | None = None, headers: dict | None = None):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=20)
        try:
            try:
                c.request(method, path, body=body, headers=headers or {})
            except (BrokenPipeError, ConnectionResetError):
                # Early 4xx header rejection (e.g. missing CSRF before reading large body) may close write half early
                pass
            r = c.getresponse()
            data = r.read()
            return r.status, dict(r.getheaders()), data
        finally:
            c.close()

    try:
        # Test tap is 404 when enable_test_tap=False
        st_tap_off, _, _ = _http_req(srv_default, "GET", "/clasp/v1/test-tap-worklet.js", headers={"Host": srv_default.authority})
        assert st_tap_off == 404

        # Missing CSRF is refused (403)
        body_ok = json.dumps({
            "workspace": "main",
            "arguments": {
                "store_root": "clasp-ear-store",
                "request_id": "clasp-ingest-1",
                "wav_base64": f"data:audio/wav;base64,{b64}",
                "source_origin": "user_recording",
                "attribution": _attr("singer", "human"),
                "label": "Sung take",
            },
        }).encode("utf-8")
        st_nocsrf, _, _ = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/workspace_ingest_scratch_wav",
            body=body_ok,
            headers={"Host": srv_default.authority, "Origin": srv_default.origin, "Content-Type": "application/json"},
        )
        assert st_nocsrf == 403

        # Read-only workspace is refused (403)
        body_ro = json.dumps({
            "workspace": "ro",
            "arguments": {
                "store_root": "clasp-ear-store",
                "request_id": "clasp-ingest-ro",
                "wav_base64": b64,
                "source_origin": "user_recording",
                "attribution": _attr("singer", "human"),
            },
        }).encode("utf-8")
        st_ro, _, _ = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/workspace_ingest_scratch_wav",
            body=body_ro,
            headers={
                "Host": srv_default.authority,
                "Origin": srv_default.origin,
                "X-Pocket-CSRF": cfg_default.csrf_token,
                "Content-Type": "application/json",
            },
        )
        assert st_ro == 403

        # Valid CSRF ingest succeeds and immediately pipes into chalk_transcribe over Clasp!
        st_ing, _, ing_raw = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/workspace_ingest_scratch_wav",
            body=body_ok,
            headers={
                "Host": srv_default.authority,
                "Origin": srv_default.origin,
                "X-Pocket-CSRF": cfg_default.csrf_token,
                "Content-Type": "application/json",
            },
        )
        ing_json = json.loads(ing_raw.decode("utf-8"))
        assert st_ing == 200 and ing_json["ok"] is True
        rel_media = f"clasp-ear-store/{ing_json['result']['store_relative_path']}"

        # Stream ingested WAV via HTTP 206 Range request
        st_206, _, hdr_bytes = _http_req(
            srv_default,
            "GET",
            f"/clasp/v1/workspace/media/{rel_media}",
            headers={"Host": srv_default.authority, "Range": "bytes=0-43"},
        )
        assert st_206 == 206 and hdr_bytes[:4] == b"RIFF"

        # Pipe ingested WAV directly into chalk_transcribe over Clasp!
        body_chalk = json.dumps({
            "workspace": "main",
            "arguments": {
                "audio_path": rel_media,
                "output_path": "clasp-ear-store/take.aural",
                "tonal_focus": True,
                "extract_harmony": True,
            },
        }).encode("utf-8")
        st_chk, _, chk_raw = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/chalk_transcribe",
            body=body_chalk,
            headers={
                "Host": srv_default.authority,
                "Origin": srv_default.origin,
                "X-Pocket-CSRF": cfg_default.csrf_token,
                "Content-Type": "application/json",
            },
        )
        chk_json = json.loads(chk_raw.decode("utf-8"))
        assert st_chk == 200 and chk_json["ok"] is True
        assert chk_json["result"]["chord_change_count"] >= 1
        assert chk_json["result"]["parts"][0]["id"] == "piano"

        body_ins = json.dumps({
            "workspace": "main",
            "arguments": {
                "path": "clasp-ear-store/take.aural",
            },
        }).encode("utf-8")
        st_ins, _, ins_raw = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/chalk_inspect",
            body=body_ins,
            headers={
                "Host": srv_default.authority,
                "Origin": srv_default.origin,
                "X-Pocket-CSRF": cfg_default.csrf_token,
                "Content-Type": "application/json",
            },
        )
        ins_json = json.loads(ins_raw.decode("utf-8"))
        assert st_ins == 200 and ins_json["ok"] is True
        assert ins_json["result"]["harmony_analysis"]["progression_preview"][0] == "Bbmaj7"

        # Verify near-15-MiB scratch WAV (e.g. 35s @ 48 kHz stereo FLOAT = ~13.44 MB raw -> ~17.92 MB base64)
        # passes default ClaspConfig.max_body_bytes (22 MiB) without premature read_json truncation
        assert DEFAULT_MAX_BODY_BYTES >= 22 * 1024 * 1024
        large_frames = 35 * SR  # 1,680,000 stereo float32 frames = 13,440,000 bytes + WAV header
        large_pcm = np.zeros((large_frames, 2), dtype=np.float32)
        large_pcm[:2048, :] = 0.05
        large_buf = io.BytesIO()
        sf.write(large_buf, large_pcm, SR, format="WAV", subtype="FLOAT")
        large_b64 = base64.b64encode(large_buf.getvalue()).decode("ascii")
        assert len(large_b64) > 17 * 1024 * 1024
        body_large = json.dumps({
            "workspace": "main",
            "arguments": {
                "store_root": "clasp-ear-store",
                "request_id": "clasp-ingest-large-float",
                "wav_base64": large_b64,
                "source_origin": "user_recording",
                "attribution": _attr("singer", "human"),
                "label": "35s stereo float take",
            },
        }).encode("utf-8")
        st_lg, _, lg_raw = _http_req(
            srv_default,
            "POST",
            "/clasp/v1/providers/workspace_ingest_scratch_wav",
            body=body_large,
            headers={
                "Host": srv_default.authority,
                "Origin": srv_default.origin,
                "X-Pocket-CSRF": cfg_default.csrf_token,
                "Content-Type": "application/json",
            },
        )
        lg_json = json.loads(lg_raw.decode("utf-8"))
        assert st_lg == 200 and lg_json["ok"] is True
        assert lg_json["result"]["asset"]["frames"] == large_frames
    finally:
        srv_default.shutdown()
        srv_default.server_close()

    # 3. Verify opt-in enable_test_tap=True serves AudioWorklet JS with strict CSP header
    cfg_tap = ClaspConfig(workspaces=(ClaspWorkspace(alias="main", root=ws_dir),), enable_test_tap=True)
    srv_tap = make_clasp_server(cfg_tap, port=0)
    th2 = threading.Thread(target=srv_tap.serve_forever, daemon=True)
    th2.start()
    try:
        conn2 = http.client.HTTPConnection("127.0.0.1", srv_tap.server_port, timeout=10)
        conn2.request("GET", "/clasp/v1/test-tap-worklet.js", headers={"Host": srv_tap.authority})
        r_tap = conn2.getresponse()
        js_src = r_tap.read().decode("utf-8")
        assert r_tap.status == 200
        assert "registerProcessor" in js_src
        assert "script-src 'self'" in (r_tap.getheader("Content-Security-Policy") or "")
        conn2.close()
    finally:
        srv_tap.shutdown()
        srv_tap.server_close()
