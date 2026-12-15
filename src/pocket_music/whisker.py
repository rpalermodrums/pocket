# SPDX-License-Identifier: AGPL-3.0-only
"""Whisker: offline next-record proposals and immutable, compare-and-swap session history.

Heuristics use attributed annotations; they do not certify a musical transition.
No model inference, source decoding, network call, or deck control occurs here.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path

from .errors import PocketError

ON_DECK_VERSION = "1.0.3"
_SESSION = "pocket.on-deck-session/v1"
_INTENT_FIELDS = {"setting", "direction", "target_energy", "tags", "creativity", "max_stretch_percent",
                  "require_local_audio", "avoid_track_ids", "avoid_pairs",
                  "harmonic_character", "target_bpm"}
_HARMONIC_MODES = {"consonant", "modal_jazz", "monk_tension"}
_HARMONIC_SCORES = {
    "consonant": {
        "lock": 1.0,
        "dominant_subdominant": 0.90,
        "whole_step_modal": 0.55,
        "parallel_split_third": 0.45,
        "distant_chromatic": 0.35,
        "tritone_monk_tension": 0.25,
        "key_signature_clash": 0.10,
        "semitone_clash": 0.0,
    },
    "modal_jazz": {
        "whole_step_modal": 1.0,
        "lock": 0.95,
        "dominant_subdominant": 0.88,
        "parallel_split_third": 0.80,
        "distant_chromatic": 0.72,
        "tritone_monk_tension": 0.45,
        "key_signature_clash": 0.20,
        "semitone_clash": 0.05,
    },
    "monk_tension": {
        "tritone_monk_tension": 1.0,
        "parallel_split_third": 0.92,
        "whole_step_modal": 0.80,
        "distant_chromatic": 0.75,
        "dominant_subdominant": 0.65,
        "lock": 0.60,
        "key_signature_clash": 0.30,
        "semitone_clash": 0.15,
    },
}


def _text(value, name, maximum=1000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PocketError(f"{name} must be nonempty text of at most {maximum} characters")
    return value.strip()


def _int(value, name, lower=0, upper=10000):
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        raise PocketError(f"{name} must be an integer in [{lower}, {upper}]")
    return value


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise PocketError(f"{name} must be finite")
    if not low <= value <= high:
        raise PocketError(f"{name} must be in [{low}, {high}]")
    return float(value)


def _strings(value, name):
    if not isinstance(value, (list, tuple, set)) or len(value) > 10000:
        raise PocketError(f"{name} must be a bounded sequence of strings")
    return [_text(v, name) for v in value]


def _intent(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - _INTENT_FIELDS:
        raise PocketError("intent has unsupported fields")
    result = copy.deepcopy(value)
    for key, choices in (("setting", {"warm_up", "peak_time", "after_hours", "open"}),
                         ("direction", {"hold", "lift", "left_turn", "explore"}),
                         ("harmonic_character", _HARMONIC_MODES)):
        if result.get(key) is not None and result[key] not in choices:
            raise PocketError(f"Unsupported {key}")
    for key in ("target_energy", "creativity"):
        if result.get(key) is not None:
            result[key] = _number(result[key], key, 0, 1)
    if result.get("target_bpm") is not None:
        result["target_bpm"] = _number(result["target_bpm"], "target_bpm", 20, 400)
    if result.get("max_stretch_percent") is not None:
        result["max_stretch_percent"] = _number(result["max_stretch_percent"], "max_stretch_percent", 0, 50)
    for key in ("tags", "avoid_track_ids"):
        if key in result:
            result[key] = _strings(result[key], key)
    if "require_local_audio" in result and not isinstance(result["require_local_audio"], bool):
        raise PocketError("require_local_audio must be boolean")
    pairs = result.get("avoid_pairs", [])
    if not isinstance(pairs, list) or len(pairs) > 10000:
        raise PocketError("avoid_pairs must be a bounded list")
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise PocketError("avoid_pairs must contain directed two-track pairs")
        _strings(pair, "avoid_pairs")
    return result


def _profile(track):
    value = track.get("profile") or {}
    if not isinstance(value, dict):
        raise PocketError("profile must be a dictionary")
    if value and value.get("provenance") not in {"user", "agent_hypothesis", "measured"}:
        # Unattributed properties must never silently become evidence.
        return {}
    if not value:
        return {}
    result = dict(value)
    for name in ("energy", "vocal_density", "sub_bass_weight", "syncopation"):
        if result.get(name) is not None:
            result[name] = _number(result[name], name, 0, 1)
    if result.get("spectral_centroid") is not None:
        result["spectral_centroid"] = _number(result["spectral_centroid"], "spectral_centroid", 0, 200000)
    if result.get("integrated_lufs") is not None:
        result["integrated_lufs"] = _number(result["integrated_lufs"], "integrated_lufs", -120, 12)
    if result.get("crest_factor_db") is not None:
        result["crest_factor_db"] = _number(result["crest_factor_db"], "crest_factor_db", 0, 100)
    if result.get("tonal_confidence") is not None:
        result["tonal_confidence"] = _number(result["tonal_confidence"], "tonal_confidence", -1, 1)
    if result.get("four_on_floor_score") is not None:
        result["four_on_floor_score"] = _number(result["four_on_floor_score"], "four_on_floor_score", 0, 1)
    if result.get("triplet_ratio") is not None:
        result["triplet_ratio"] = _number(result["triplet_ratio"], "triplet_ratio", 0, 1)
    if result.get("brightness_db") is not None:
        result["brightness_db"] = _number(result["brightness_db"], "brightness_db", -120, 60)
    if result.get("modulation_detected") is not None and not isinstance(result["modulation_detected"], bool):
        raise PocketError("modulation_detected must be boolean")
    if result.get("key") is not None:
        raw_key = result["key"]
        if not isinstance(raw_key, str) or len(raw_key) > 100:
            raise PocketError("key must be a string of at most 100 characters")
        result["key"] = raw_key.strip() or None
    for chroma_name in ("intro_chroma", "outro_chroma"):
        if result.get(chroma_name) is not None:
            vec = result[chroma_name]
            if not isinstance(vec, list) or len(vec) != 12:
                raise PocketError(f"{chroma_name} must be a 12-element vector")
            result[chroma_name] = [_number(v, chroma_name, 0, 1e9) for v in vec]
    if result.get("bpm") is not None:
        result["bpm"] = _number(result["bpm"], "bpm", 20, 400)
    for name in ("tags", "roles"):
        result[name] = {s.casefold() for s in _strings(result.get(name) or [], name)}
    candidates = result.get("bpm_candidates") or []
    if not isinstance(candidates, list) or len(candidates) > 8:
        raise PocketError("bpm_candidates must have at most eight entries")
    result["bpm_candidates"] = [_number(v, "bpm candidate", 20, 400) for v in candidates]
    return result


def _audio_sha(track):
    audio = track.get("audio") or {}
    return (audio.get("identity") or {}).get("sha256") if audio.get("status") == "identified" else None


def _safe_harmonic_relation(key_a: str, key_b: str) -> dict | None:
    from .aural_harmony import classify_harmonic_relation

    try:
        return classify_harmonic_relation(key_a, key_b)
    except PocketError:
        return None


def _chroma_cos(a: list[float], b: list[float]) -> float | None:
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return None
    dot = sum(float(x) * float(y) for x, y in zip(a, b, strict=True))
    return max(0.0, min(1.0, dot / (na * nb)))


def _tempo_fit_against(values: list[float], targets: list[float], max_stretch: float) -> tuple[list[dict], float | None]:
    if not values or not targets:
        return [], None
    options = []
    for bpm in values:
        for target in targets:
            for ratio in (1, 0.5, 2):
                change = (target / (bpm * ratio) - 1) * 100
                if abs(change) <= max_stretch:
                    options.append({"source_bpm": bpm, "target_bpm": target,
                                    "pulse_ratio": ratio, "stretch_percent": round(change, 4),
                                    "status": "clock_hypothesis_requires_phrase_review"})
    options.sort(key=lambda o: (abs(o["stretch_percent"]), o["pulse_ratio"] != 1, o["source_bpm"]))
    if not options:
        return [{"source_bpm": values[0], "target_bpm": None, "pulse_ratio": None,
                 "stretch_percent": None, "status": "natural_tempo_reset_proposal"}], 0.15
    best = options[0]
    fit = 1 - abs(best["stretch_percent"]) / max(max_stretch, 0.001)
    # Half/double clocks are alternatives, not evidence of a matching musical pulse.
    return options[:3], max(0.25, fit) * (0.75 if best["pulse_ratio"] != 1 else 1)


def _tempos(source, current, max_stretch, target_bpm=None):
    values = list(dict.fromkeys(([source["bpm"]] if source.get("bpm") else [])
                               + source.get("bpm_candidates", [])))
    targets = list(dict.fromkeys(([current["bpm"]] if current.get("bpm") else [])
                                + current.get("bpm_candidates", [])))
    if not values:
        return [], None
    if targets:
        options, pair_fit = _tempo_fit_against(values, targets, max_stretch)
        if target_bpm is not None and pair_fit is not None:
            _, target_fit = _tempo_fit_against(values, [target_bpm], max(max_stretch, 12.0))
            if target_fit is not None:
                return options, 0.7 * pair_fit + 0.3 * target_fit
        return options, pair_fit
    if target_bpm is not None:
        return _tempo_fit_against(values, [target_bpm], max(max_stretch, 12.0))
    return [], None


def rank_next_tracks(tracks, current_track_id=None, *, played_ids=(), intent=None, limit=6):
    """Return deterministic, diverse proposals. Score is a heuristic, not probability.

    Input tracks are prepared catalogue dictionaries. This pure hot path neither
    validates files on disk nor converts Spotify metadata into acoustic evidence.
    """
    _int(limit, "limit", 1, 128)
    if not isinstance(tracks, list) or len(tracks) > 10000:
        raise PocketError("tracks must contain at most 10,000 prepared records")
    intent = _intent(intent)
    by_id = {}
    for track in tracks:
        if not isinstance(track, dict):
            raise PocketError("Each track must be a dictionary")
        track_id = _text(track.get("track_id"), "track_id")
        if track_id != track["track_id"]:
            raise PocketError("track_id must not contain surrounding whitespace")
        if track_id in by_id:
            raise PocketError("Duplicate track_id")
        if track.get("available") is not None and not isinstance(track["available"], bool):
            raise PocketError("available must be boolean")
        by_id[track_id] = track
    if current_track_id is not None and current_track_id not in by_id:
        raise PocketError("Current track is not in this bag")
    played = set(_strings(played_ids, "played_ids"))
    current_track = by_id.get(current_track_id, {})
    current = _profile(current_track)
    excluded = played | set(intent.get("avoid_track_ids", [])) | {current_track_id}
    excluded |= {p[1] for p in intent.get("avoid_pairs", []) if p[0] == current_track_id}
    direction = intent.get("direction", "explore")
    target = intent.get("target_energy")
    if target is None and current.get("energy") is not None and direction in {"hold", "lift"}:
        target = min(1, current["energy"] + (0.15 if direction == "lift" else 0))
    if target is None:
        target = {"warm_up": 0.35, "peak_time": 0.8, "after_hours": 0.45}.get(intent.get("setting"))
    if target is None and current.get("energy") is not None:
        target = current["energy"]
    tags = {s.casefold() for s in intent.get("tags", [])}
    max_stretch = intent.get("max_stretch_percent")
    max_stretch = 6 if max_stretch is None else max_stretch
    options = []
    for track_id, track in by_id.items():
        if track_id in excluded or track.get("available") is False:
            continue
        if intent.get("require_local_audio") and not _audio_sha(track):
            continue
        profile = _profile(track)
        energy = profile.get("energy")
        reasons, unknowns, components = [], [], {}
        if energy is not None and target is not None:
            components["energy"] = (0.3, max(0, 1 - abs(energy - target)))
            reasons.append(f"Annotated energy {energy:.2f}; requested target {target:.2f}.")
        elif energy is None:
            unknowns.append("Energy is unannotated.")
        tag_ref = tags or current.get("tags", set())
        if profile.get("tags") and tag_ref:
            shared = sorted(profile["tags"] & tag_ref)
            overlap = len(shared) / len(profile["tags"] | tag_ref)
            components["tags"] = (0.25, overlap)
            if shared:
                reasons.append("Shared annotated tags: " + ", ".join(shared[:4]) + ".")
        else:
            overlap = None
            unknowns.append("Comparable sound tags are unavailable.")
        tempo_options, tempo_fit = _tempos(profile, current, max_stretch, target_bpm=intent.get("target_bpm"))
        if tempo_fit is not None:
            components["tempo"] = (0.25, tempo_fit)
            reasons.append("Tempo treatments use supplied annotations; pulse interpretation remains open.")
        else:
            unknowns.append("Comparable tempo evidence is unavailable.")
        roles = profile.get("roles", set())
        if roles:
            components["roles"] = (0.1, 0.7)
        harmonic_rel = None
        harmonic_clash = False
        chroma_clash = False
        extra_unknowns = []
        if current.get("key") and profile.get("key"):
            harmonic_rel = _safe_harmonic_relation(current["key"], profile["key"])
            if harmonic_rel is not None:
                mode = intent.get("harmonic_character") or "consonant"
                components["harmony"] = (0.25, _HARMONIC_SCORES[mode][harmonic_rel["relation"]])
                reasons.append(
                    f"Harmonic relation {harmonic_rel['relation']} "
                    f"({harmonic_rel['key_a']} -> {harmonic_rel['key_b']}, mode={mode}); requires audition."
                )
                if harmonic_rel["friction_level"] == "high_friction":
                    harmonic_clash = True
                    extra_unknowns.append(
                        f"Harmonic {harmonic_rel['relation']} "
                        f"({harmonic_rel['key_a']} -> {harmonic_rel['key_b']}); carve mids or use hard cut."
                    )
        if current.get("outro_chroma") is not None and profile.get("intro_chroma") is not None:
            from .aural_harmony import assess_chroma_dissonance

            diss = assess_chroma_dissonance(current["outro_chroma"], profile["intro_chroma"])
            cos = _chroma_cos(current["outro_chroma"], profile["intro_chroma"])
            if diss["acoustic_clash"]:
                chroma_score = 0.10
                chroma_clash = True
                extra_unknowns.append("Outro/intro chroma distributions show acoustic clash; audition overlap.")
            else:
                chroma_score = max(
                    0.0,
                    min(1.0, 0.65 * diss["shared_diatonic_fit"] + 0.35 * (cos if cos is not None else diss["shared_diatonic_fit"])),
                )
                reasons.append(f"Outro/intro chroma fit {chroma_score:.2f}; requires overlap audition.")
            components["outro_intro_chroma"] = (0.15, chroma_score)
        if current.get("sub_bass_weight") is not None and profile.get("sub_bass_weight") is not None:
            cur_sub, cand_sub = current["sub_bass_weight"], profile["sub_bass_weight"]
            sub_score = max(0.0, 1.0 - abs(cand_sub - cur_sub))
            if cur_sub >= 0.35 and cand_sub < 0.15:
                sub_score = max(0.0, sub_score * 0.5 - 0.15)
                extra_unknowns.append("Low sub-bass weight relative to current track (sub-desert risk).")
            components["sub_bass"] = (0.10, sub_score)
        if current.get("spectral_centroid") is not None and profile.get("spectral_centroid") is not None:
            oct_diff = abs(
                math.log2(max(profile["spectral_centroid"], 20.0) / max(current["spectral_centroid"], 20.0))
            )
            components["timbre"] = (0.10, max(0.0, 1.0 - min(1.0, oct_diff / 2.5)))
        if current.get("syncopation") is not None and profile.get("syncopation") is not None:
            components["groove"] = (0.10, max(0.0, 1.0 - abs(profile["syncopation"] - current["syncopation"])))
        subdivision_pivot_required = False
        if current.get("triplet_ratio") is not None and profile.get("triplet_ratio") is not None:
            cur_tri = current["triplet_ratio"]
            cand_tri = profile["triplet_ratio"]
            two_sided = (cur_tri <= 0.36 and cand_tri >= 0.56) or (cur_tri >= 0.56 and cand_tri <= 0.36)
            if two_sided:
                subdivision_pivot_required = True
                sub_score = max(0.0, min(0.25, 1.0 - 1.5 * abs(cand_tri - cur_tri)))
                extra_unknowns.append(
                    "Straight-16th vs triplet/shuffle feel switch (subdivision_pivot required; avoid simultaneous > 2.8 kHz hats)."
                )
            else:
                sub_score = max(0.0, 1.0 - abs(cand_tri - cur_tri))
                reasons.append(f"Compatible subdivision feel (triplet_ratio {cand_tri:.2f}).")
            components["subdivision_feel"] = (0.12, sub_score)
        if current.get("four_on_floor_score") is not None and profile.get("four_on_floor_score") is not None:
            fof_score = max(0.0, 1.0 - abs(profile["four_on_floor_score"] - current["four_on_floor_score"]))
            components["four_on_floor"] = (0.08, fof_score)
        if current.get("brightness_db") is not None and profile.get("brightness_db") is not None:
            bright_diff = abs(profile["brightness_db"] - current["brightness_db"])
            components["brightness"] = (0.08, max(0.0, 1.0 - min(1.0, bright_diff / 18.0)))
            if bright_diff > 10.0:
                extra_unknowns.append(
                    f"Large spectral brightness step ({bright_diff:.1f} dB); consider smoother chapter contour."
                )
        if energy is not None and current.get("energy") is not None and energy - current["energy"] > 0.08:
            lane = "lift"
        elif (overlap is not None and overlap < 0.15) or roles & {"texture", "bridge", "left_turn"}:
            lane = "left_turn"
        elif current_track_id is None and energy is not None and target is not None and energy > target + 0.1:
            lane = "lift"
        else:
            lane = "hold"
        if lane == "left_turn" and overlap is not None:
            creativity = intent.get("creativity")
            components["contrast"] = (0.05 + 0.15 * (0.5 if creativity is None else creativity), 1 - overlap)
            reasons.append("Contrasting annotated sound offers a change of direction.")
        similarity = None
        if current_track.get("embedding") and track.get("embedding"):
            from .music_embeddings import matching_cosine
            similarity = matching_cosine(current_track["embedding"], track["embedding"],
                                         _audio_sha(current_track), _audio_sha(track))
            if similarity is not None:
                components["embedding"] = (0.1, (similarity + 1) / 2)
                reasons.append("Cached local-audio semantic similarity; not a mix-compatibility score.")
        if not _audio_sha(track):
            unknowns.append("No identified local recording; catalogue identity only.")
        if not profile:
            unknowns.append("No attributed musical profile; title/artist are not analyzed as sound.")
        unknowns.append("Pulse/beat-one alignment, phrase completion and percussion overlap require review.")
        unknowns.extend(extra_unknowns)
        known_weight = sum(w for w, _ in components.values())
        # Missing fields are not treated as perfect matches or silently imputed.
        raw = sum(w * v for w, v in components.values())
        score = 0.1 + 0.85 * raw / max(1, known_weight)
        if direction == lane:
            score += 0.03
        candidate_vocals = profile.get("vocal_density")
        current_vocals = current.get("vocal_density")
        dense = (candidate_vocals is not None and current_vocals is not None
                 and candidate_vocals > 0.6 and current_vocals > 0.6)
        reset = bool(tempo_options and tempo_options[0]["status"] == "natural_tempo_reset_proposal")
        # Clock incompatibility and vocal overlap can coexist. Neither warning
        # should disappear because the other selected the treatment branch.
        treatment = ("test a natural-tempo reset or texture bridge" if reset else
                     "test a foreground exchange" if dense else
                     "test an intro/body overlap")
        if dense:
            treatment += "; avoid prolonged foreground vocal overlap"
        if harmonic_clash or chroma_clash:
            treatment += "; carve mids or use hard cut for harmonic clash"
        if subdivision_pivot_required:
            treatment += "; use subdivision_pivot (darken outgoing > 2.8 kHz hats before swap)"
        treatment += ("; let any outgoing spoken or sung phrase finish before removing it"
                      "; plan one bass owner and complementary high-percussion ownership")
        options.append({"track_id": track_id, "title": track.get("title", track_id),
                        "artists": copy.deepcopy(track.get("artists", [])), "score": round(min(score, 1), 6),
                        "lane": lane, "reasons": reasons[:6], "unknowns": unknowns[:8],
                        "tempo_options": tempo_options,
                        "proposed_transition": {"treatment": treatment, "basis": "annotation_and_cached_evidence",
                                                "status": "proposal_not_auditioned"},
                        "evidence": {"profile_provenance": profile.get("provenance"),
                                     "feature_count": len(components), "semantic_cosine": similarity,
                                     "components": {k: round(v, 6) for k, (_, v) in components.items()},
                                     **({"harmonic_relation": harmonic_rel} if harmonic_rel is not None else {}),
                                     "score_meaning": "bounded_heuristic_not_probability"}})
    options.sort(key=lambda o: (-o["score"], o["track_id"]))
    if limit == 1:
        return options[:1]
    # Offer genuinely available lanes, without fabricating candidates or duplicates.
    selected = options[:1]
    for lane in ("hold", "lift", "left_turn"):
        if len(selected) >= limit:
            break
        if not any(o["lane"] == lane for o in selected):
            candidate = next((o for o in options if o["lane"] == lane), None)
            if candidate is not None:
                selected.append(candidate)
    used = {o["track_id"] for o in selected}
    selected += [o for o in options if o["track_id"] not in used][:limit - len(selected)]
    return selected


def _load_bag(handle):
    from .record_bag import load_record_bag
    return load_record_bag(handle)


def _bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _read_revision(path):
    try:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if path.with_suffix(".sha256").read_text().strip() != digest:
            raise PocketError("Session revision hash mismatch")
        value = json.loads(raw)
        if value.get("schema") != _SESSION:
            raise PocketError("Unsupported session schema")
        return value, digest
    except (OSError, ValueError, TypeError) as exc:
        raise PocketError(f"Cannot verify session revision: {exc}") from exc


def _read_session(folder):
    paths = sorted((folder / "revisions").glob("[0-9][0-9][0-9][0-9][0-9][0-9].json"))
    if not paths:
        raise PocketError("No complete Whisker session found")
    # Verify the immutable hash chain, including earlier human/agent decisions.
    previous_hash = None
    for revision, path in enumerate(paths):
        value, digest = _read_revision(path)
        if path.stem != f"{revision:06d}" or value.get("revision") != revision:
            raise PocketError("Session history has a missing or invalid revision")
        if value.get("previous_sha256") != previous_hash:
            raise PocketError("Session history chain mismatch")
        previous_hash = digest
    return value, digest


def _snapshot(folder, state, digest):
    return {**copy.deepcopy(state), "session_dir": str(folder), "sha256": digest}


def _write_revision(folder, state):
    payload = _bytes(state)
    digest = hashlib.sha256(payload).hexdigest()
    base = folder / "revisions" / f"{state['revision']:06d}"
    # Publish JSON last: readers see complete immutable revisions only.
    with base.with_suffix(".sha256").open("x") as stream:
        stream.write(digest + "\n")
    temporary = base.with_suffix(".pending")
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, base.with_suffix(".json"))
    temporary.unlink()
    return digest


def prepare_session(bag_handle, output_dir, *, current_track_id=None, intent=None, embedding_index=None):
    """Prepare local state once. output_dir must be new; no implicit model work."""
    bag = _load_bag(bag_handle)
    clean_intent = _intent(intent)
    tracks = bag["tracks"]
    if current_track_id is not None and current_track_id not in {t["track_id"] for t in tracks}:
        raise PocketError("Current track is not in this bag")
    index = None
    if embedding_index is not None:
        from .music_embeddings import load_embedding_index
        index = load_embedding_index(embedding_index)
    folder = Path(output_dir).expanduser().resolve()
    try:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "revisions").mkdir()
        if index is not None:
            payload = _bytes(index)
            with (folder / "embeddings.json").open("xb") as stream:
                stream.write(payload)
            index = {"path": "embeddings.json", "sha256": hashlib.sha256(payload).hexdigest()}
        state = {"schema": _SESSION, "revision": 0, "previous_sha256": None,
                 "bag": copy.deepcopy(bag_handle), "current_track_id": current_track_id,
                 "played_ids": [current_track_id] if current_track_id else [], "skipped_ids": [],
                 "intent": clean_intent, "embedding_index": index,
                 "history": [{"action": "prepare", "at": datetime.now(UTC).isoformat(),
                              "track_id": current_track_id}], "status": "prepared_no_deck_control"}
        digest = _write_revision(folder, state)
    except OSError as exc:
        raise PocketError(f"Cannot create session: {exc.strerror or exc}") from exc
    return _snapshot(folder, state, digest)


def session_snapshot(session_dir):
    """Read the current immutable snapshot and validate its bag and history."""
    folder = Path(session_dir).expanduser().resolve()
    state, digest = _read_session(folder)
    _load_bag(state["bag"])
    return _snapshot(folder, state, digest)


def _expect(state, digest, revision, expected_hash):
    if revision is not None:
        _int(revision, "expected_revision")
        if state["revision"] != revision:
            raise PocketError("Session changed; reload its current revision")
    if expected_hash is not None and expected_hash != digest:
        raise PocketError("Session hash changed; reload its current snapshot")


def session_options(session_dir, *, limit=6, expected_revision=None, expected_sha256=None):
    folder = Path(session_dir).expanduser().resolve()
    state, digest = _read_session(folder)
    _expect(state, digest, expected_revision, expected_sha256)
    bag = _load_bag(state["bag"])
    tracks = copy.deepcopy(bag["tracks"])
    embedding_status = "not_prepared_annotation_fallback"
    if state.get("embedding_index"):
        from .music_embeddings import apply_embedding_index
        index_path = folder / state["embedding_index"]["path"]
        try:
            raw = index_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != state["embedding_index"]["sha256"]:
                raise PocketError("Prepared embedding index changed")
            tracks = apply_embedding_index(tracks, json.loads(raw))
            embedding_status = "prepared_local_audio_only_no_inference"
        except (OSError, ValueError) as exc:
            raise PocketError(f"Cannot verify prepared embedding index: {exc}") from exc
    options = rank_next_tracks(tracks, state["current_track_id"],
                               played_ids=list(dict.fromkeys(state["played_ids"] + state["skipped_ids"])),
                               intent=state["intent"], limit=limit)
    return {"schema": "pocket.on-deck-options/v1", "session_dir": str(folder),
            "revision": state["revision"], "sha256": digest, "current_track_id": state["current_track_id"],
            "embedding_status": embedding_status, "options": options,
            "status": "proposals_only_manual_choice_required"}


def update_session(session_dir, *, expected_revision, expected_sha256, action,
                   track_id=None, intent=None, note=None):
    """Append a manual choice/skip/intent event with revision+hash CAS checks."""
    _int(expected_revision, "expected_revision")
    _text(expected_sha256, "expected_sha256", 64)
    if action not in {"choose", "skip", "intent"}:
        raise PocketError("action must be choose, skip or intent")
    if action == "intent" and (intent is None or track_id is not None):
        raise PocketError("intent action requires intent and no track_id")
    if action in {"choose", "skip"} and (track_id is None or intent is not None):
        raise PocketError("choose/skip require track_id and no intent")
    if note is not None:
        note = _text(note, "note", 2000)
    folder = Path(session_dir).expanduser().resolve()
    lock = folder / ".write-lock"
    try:
        lock.mkdir()
    except OSError as exc:
        raise PocketError("Session is busy or unavailable; reload before retrying") from exc
    try:
        state, digest = _read_session(folder)
        _expect(state, digest, expected_revision, expected_sha256)
        bag = _load_bag(state["bag"])
        event = {"action": action, "at": datetime.now(UTC).isoformat()}
        if action in {"choose", "skip"}:
            track_id = _text(track_id, "track_id")
            track = next((t for t in bag["tracks"] if t["track_id"] == track_id), None)
            if track is None or track.get("available") is False:
                raise PocketError("Chosen/skipped track is absent or unavailable")
            event["track_id"] = track_id
            if action == "choose":
                # A human may explicitly replay a record; automatic options exclude it.
                state["current_track_id"] = track_id
                if track_id not in state["played_ids"]:
                    state["played_ids"].append(track_id)
                state["skipped_ids"] = [v for v in state["skipped_ids"] if v != track_id]
            else:
                if track_id == state["current_track_id"]:
                    raise PocketError("Cannot skip the currently playing track")
                if track_id not in state["skipped_ids"]:
                    state["skipped_ids"].append(track_id)
        else:
            state["intent"] = _intent(intent)
            event["intent"] = copy.deepcopy(state["intent"])
        if note is not None:
            event["note"] = note
        state["history"].append(event)
        state["revision"] += 1
        if state["revision"] > 10000:
            raise PocketError("Session history limit reached; prepare a new session")
        state["previous_sha256"] = digest
        new_hash = _write_revision(folder, state)
        return _snapshot(folder, state, new_hash)
    except OSError as exc:
        raise PocketError(f"Cannot append session event: {exc.strerror or exc}") from exc
    finally:
        lock.rmdir()


_CHAPTER_ORDER = (
    "four_on_floor",
    "straight_groove",
    "broken_syncopated",
    "triplet_shuffle",
    "unannotated",
)


def _classify_track_feel(profile: dict) -> dict:
    tri = profile.get("triplet_ratio")
    fof = profile.get("four_on_floor_score")
    bright = profile.get("brightness_db")
    if tri is None:
        sub_class = None
    elif tri <= 0.36:
        sub_class = "straight_16th"
    elif tri >= 0.56:
        sub_class = "triplet_shuffle"
    else:
        sub_class = "neutral"

    if sub_class == "triplet_shuffle":
        feel_class = "triplet_shuffle"
    elif fof is not None and fof >= 0.22:
        feel_class = "four_on_floor"
    elif fof is not None and fof <= 0.05:
        feel_class = "broken_syncopated"
    elif fof is not None or sub_class is not None:
        feel_class = "straight_groove"
    else:
        feel_class = "unannotated"

    return {
        "four_on_floor_score": round(fof, 4) if fof is not None else None,
        "triplet_ratio": round(tri, 4) if tri is not None else None,
        "brightness_db": round(bright, 3) if bright is not None else None,
        "subdivision_class": sub_class,
        "feel_class": feel_class,
    }


def _evaluate_feel_transitions(ordered_rows: list[dict], max_pivot_fraction: float) -> dict:
    total = max(0, len(ordered_rows) - 1)
    pivots = 0
    pivot_indices: list[int] = []
    for idx in range(total):
        a_tri = ordered_rows[idx]["triplet_ratio"]
        b_tri = ordered_rows[idx + 1]["triplet_ratio"]
        if (
            a_tri is not None
            and b_tri is not None
            and ((a_tri <= 0.36 and b_tri >= 0.56) or (a_tri >= 0.56 and b_tri <= 0.36))
        ):
            pivots += 1
            pivot_indices.append(idx)
    fraction = round(pivots / float(total), 4) if total > 0 else 0.0
    warnings: list[dict] = []
    if total > 0 and (pivots / float(total)) > max_pivot_fraction:
        warnings.append(
            {
                "code": "IMP-29_excessive_subdivision_pivot",
                "severity": "advisory",
                "blocking": False,
                "subdivision_pivot_count": pivots,
                "total_transitions": total,
                "fraction": fraction,
                "threshold": max_pivot_fraction,
                "transition_indices": pivot_indices,
                "message": (
                    f"{pivots}/{total} transitions ({100.0 * pivots / total:.1f}%) "
                    f"trigger subdivision_pivot (> {100.0 * max_pivot_fraction:.0f}% threshold); "
                    "cluster tracks into coherent straight-4/4 vs broken/triplet groove chapters "
                    "along a smooth brightness_db contour."
                ),
            }
        )
    return {
        "track_ids": [r["track_id"] for r in ordered_rows],
        "total_transitions": total,
        "subdivision_pivot_count": pivots,
        "subdivision_pivot_fraction": fraction,
        "advisory_warnings": warnings,
    }


def cluster_groove_chapters(
    tracks: list[dict],
    *,
    max_pivot_fraction: float = 0.25,
) -> dict:
    """IMP-29: Analyze groove-feel & brightness transitions and propose feel-coherent chapters.

    Preserves the deterministic input baseline untouched alongside the proposed
    clustered ordering. Never mutates human verdicts, decodes audio, or runs
    model/network inference.
    """
    if not isinstance(tracks, list) or not tracks or len(tracks) > 10000:
        raise PocketError("tracks must contain from 1 to 10,000 prepared records")
    if isinstance(max_pivot_fraction, bool) or not isinstance(max_pivot_fraction, (int, float)):
        raise PocketError("max_pivot_fraction must be a finite number in (0, 1]")
    max_pivot = float(max_pivot_fraction)
    if not math.isfinite(max_pivot) or not (0.0 < max_pivot <= 1.0):
        raise PocketError("max_pivot_fraction must be in (0, 1]")

    seen: set[str] = set()
    rows: list[dict] = []
    for track in tracks:
        if not isinstance(track, dict):
            raise PocketError("Each track must be a dictionary")
        track_id = _text(track.get("track_id"), "track_id")
        if track_id != track["track_id"]:
            raise PocketError("track_id must not contain surrounding whitespace")
        if track_id in seen:
            raise PocketError("Duplicate track_id")
        seen.add(track_id)
        if track.get("available") is not None and not isinstance(track["available"], bool):
            raise PocketError("available must be boolean")
        profile = _profile(track)
        feel = _classify_track_feel(profile)
        rows.append(
            {
                "track_id": track_id,
                "title": track.get("title", track_id),
                "bpm": profile.get("bpm"),
                **feel,
                "profile_provenance": profile.get("provenance"),
            }
        )

    baseline = _evaluate_feel_transitions(rows, max_pivot)

    grouped: dict[str, list[dict]] = {chapter: [] for chapter in _CHAPTER_ORDER}
    for row in rows:
        grouped[row["feel_class"]].append(row)

    chapters: list[dict] = []
    clustered_rows: list[dict] = []
    for chapter_name in _CHAPTER_ORDER:
        members = grouped[chapter_name]
        if not members:
            continue
        members_sorted = sorted(
            members,
            key=lambda r: (
                r["brightness_db"] is None,
                r["brightness_db"] if r["brightness_db"] is not None else 0.0,
                -(r["four_on_floor_score"] if r["four_on_floor_score"] is not None else 0.0),
                r["bpm"] if r["bpm"] is not None else 0.0,
                r["track_id"],
            ),
        )
        clustered_rows.extend(members_sorted)
        brights = [r["brightness_db"] for r in members_sorted if r["brightness_db"] is not None]
        fofs = [r["four_on_floor_score"] for r in members_sorted if r["four_on_floor_score"] is not None]
        tris = [r["triplet_ratio"] for r in members_sorted if r["triplet_ratio"] is not None]
        chapters.append(
            {
                "chapter_id": f"ch_{len(chapters) + 1:02d}_{chapter_name}",
                "feel_class": chapter_name,
                "track_ids": [r["track_id"] for r in members_sorted],
                "track_count": len(members_sorted),
                "mean_brightness_db": round(sum(brights) / len(brights), 3) if brights else None,
                "mean_four_on_floor_score": round(sum(fofs) / len(fofs), 4) if fofs else None,
                "mean_triplet_ratio": round(sum(tris) / len(tris), 4) if tris else None,
            }
        )

    clustered = {
        **_evaluate_feel_transitions(clustered_rows, max_pivot),
        "chapters": chapters,
    }

    return {
        "schema": "pocket.whisker-groove-chapters/v1",
        "status": "proposal_only_not_auditioned",
        "automatic_edit_authorized": False,
        "baseline": baseline,
        "clustered": clustered,
        "tracks": rows,
    }
