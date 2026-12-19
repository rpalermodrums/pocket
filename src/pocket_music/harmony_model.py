# SPDX-License-Identifier: AGPL-3.0-only
"""Pure canonical harmonic model shared across Pocket Core and AURAL.

Zero I/O and zero store access. Defines diatonic pitch spellings, written pitch
reconciliation against MIDI note numbers, structured chord grammar, canonical
symbol formatting, pitch-class/guide-tone projection, and diatonic transposition.
"""
from __future__ import annotations

from .errors import PocketError

STEPS: dict[str, int] = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
STEP_ORDER: tuple[str, ...] = ("C", "D", "E", "F", "G", "A", "B")
STEP_INDEX: dict[str, int] = {step: idx for idx, step in enumerate(STEP_ORDER)}

QUALITIES: tuple[str, ...] = (
    "maj",
    "min",
    "dim",
    "aug",
    "sus2",
    "sus4",
    "5",
    "6",
    "m6",
    "maj7",
    "m7",
    "7",
    "m7b5",
    "dim7",
    "m_maj7",
    "aug7",
    "aug_maj7",
    "7sus4",
    "7sus2",
    "7alt",
)
_QUALITY_SET = frozenset(QUALITIES)
_SEVENTH_QUALITIES = frozenset(
    {"maj7", "m7", "7", "m7b5", "dim7", "m_maj7", "aug7", "aug_maj7", "7sus4", "7sus2", "7alt"}
)

EXTENSIONS: tuple[str, ...] = ("9", "11", "13")
_EXTENSION_ORDER = {ext: idx for idx, ext in enumerate(EXTENSIONS)}

ALTERATIONS: tuple[str, ...] = ("b5", "#5", "b9", "#9", "#11", "b13")
_ALTERATION_ORDER = {alt: idx for idx, alt in enumerate(ALTERATIONS)}

OMISSIONS: tuple[str, ...] = ("root", "3", "5", "7")
_OMISSION_ORDER = {om: idx for idx, om in enumerate(OMISSIONS)}

MODES: tuple[str, ...] = (
    "major",
    "minor",
    "dorian",
    "phrygian",
    "lydian",
    "mixolydian",
    "aeolian",
    "locrian",
    "melodic_minor",
    "harmonic_minor",
    "atonal_none",
)
_MODE_SET = frozenset(MODES)

TECHNIQUE_TAGS: tuple[str, ...] = (
    "tritone_sub",
    "modal_interchange",
    "secondary_dominant",
    "backdoor_dominant",
    "pedal_point",
    "chromatic_bass",
    "line_cliche",
    "deceptive_resolution",
    "coltrane_changes",
    "diminished_passing",
    "upper_structure",
    "quartal_reharm",
    "slash_inversion",
    "harmonic_rhythm_expansion",
    "harmonic_rhythm_compression",
    "diatonic_substitution",
    "tacet_break",
    "other",
)
_TECHNIQUE_TAG_SET = frozenset(TECHNIQUE_TAGS)

_INTERVAL_LABELS: tuple[str, ...] = (
    "P1",
    "m2/b9",
    "M2/9",
    "m3/#9",
    "M3",
    "P4/11",
    "TT/#11/b5",
    "P5",
    "m6/b13/#5",
    "M6/13",
    "m7",
    "M7",
)

# Neutral pitch-class spelling table when no key_context is supplied.
NEUTRAL_PC_SPELLINGS: tuple[dict[str, object], ...] = (
    {"step": "C", "alter": 0},
    {"step": "D", "alter": -1},
    {"step": "D", "alter": 0},
    {"step": "E", "alter": -1},
    {"step": "E", "alter": 0},
    {"step": "F", "alter": 0},
    {"step": "F", "alter": 1},
    {"step": "G", "alter": 0},
    {"step": "A", "alter": -1},
    {"step": "A", "alter": 0},
    {"step": "B", "alter": -1},
    {"step": "B", "alter": 0},
)

_MODE_INTERVALS: dict[str, tuple[int, ...]] = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "aeolian": (0, 2, 3, 5, 7, 8, 10),
    "locrian": (0, 1, 3, 5, 6, 8, 10),
    "melodic_minor": (0, 2, 3, 5, 7, 9, 11),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}

# Base quality semitone components keyed by functional slot.
_QUALITY_SLOTS: dict[str, dict[str, int]] = {
    "maj": {"root": 0, "3": 4, "5": 7},
    "min": {"root": 0, "3": 3, "5": 7},
    "dim": {"root": 0, "3": 3, "5": 6},
    "aug": {"root": 0, "3": 4, "5": 8},
    "sus2": {"root": 0, "3": 2, "5": 7},
    "sus4": {"root": 0, "3": 5, "5": 7},
    "5": {"root": 0, "5": 7},
    "6": {"root": 0, "3": 4, "5": 7, "6": 9},
    "m6": {"root": 0, "3": 3, "5": 7, "6": 9},
    "maj7": {"root": 0, "3": 4, "5": 7, "7": 11},
    "m7": {"root": 0, "3": 3, "5": 7, "7": 10},
    "7": {"root": 0, "3": 4, "5": 7, "7": 10},
    "m7b5": {"root": 0, "3": 3, "5": 6, "7": 10},
    "dim7": {"root": 0, "3": 3, "5": 6, "7": 9},
    "m_maj7": {"root": 0, "3": 3, "5": 7, "7": 11},
    "aug7": {"root": 0, "3": 4, "5": 8, "7": 10},
    "aug_maj7": {"root": 0, "3": 4, "5": 8, "7": 11},
    "7sus4": {"root": 0, "3": 5, "5": 7, "7": 10},
    "7sus2": {"root": 0, "3": 2, "5": 7, "7": 10},
    "7alt": {"root": 0, "3": 4, "7": 10},
}

_EXTENSION_SEMITONES: dict[str, int] = {"9": 2, "11": 5, "13": 9}
_ALTERATION_SEMITONES: dict[str, int] = {
    "b5": 6,
    "#5": 8,
    "b9": 1,
    "#9": 3,
    "#11": 6,
    "b13": 8,
}


def _check_int(value: object, label: str, low: int, high: int, *, code: str = "invalid_arguments") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (low <= value <= high):
        raise PocketError(f"{label} must be an integer in [{low}, {high}]", code=code)
    return value


def _check_text(value: object, label: str, maximum: int = 256, *, code: str = "invalid_arguments") -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PocketError(f"{label} must be nonempty text within {maximum} characters", code=code)
    return value


def pitch_class(spelling: dict) -> int:
    """Return pitch class in 0..11 for a validated PitchClassSpelling or WrittenPitch."""
    return (STEPS[spelling["step"]] + spelling["alter"]) % 12


def format_pitch_class_spelling(spelling: dict) -> str:
    """Format PitchClassSpelling as canonical ASCII accidental string (e.g. 'Eb', 'F#', 'Bbb')."""
    alter = spelling["alter"]
    suffix = "b" * (-alter) if alter < 0 else "#" * alter
    return f"{spelling['step']}{suffix}"


def validate_pitch_class_spelling(
    obj: object, *, label: str = "pitch_class_spelling", code: str = "invalid_arguments"
) -> dict:
    if not isinstance(obj, dict) or set(obj.keys()) != {"step", "alter"}:
        raise PocketError(f"{label} requires exactly step and alter", code=code)
    step = obj["step"]
    if not isinstance(step, str) or step not in STEPS:
        raise PocketError(f"{label}.step must be one of A through G", code=code)
    alter = _check_int(obj["alter"], f"{label}.alter", -2, 2, code=code)
    return {"step": step, "alter": alter}


def written_pitch_midi(written_pitch: dict, *, transpose_chromatic: int = 0) -> int:
    """Compute sounding MIDI pitch from WrittenPitch and optional chromatic transposition."""
    return 12 * (1 + written_pitch["octave"]) + STEPS[written_pitch["step"]] + written_pitch["alter"] + transpose_chromatic


def validate_written_pitch(
    obj: object,
    *,
    expected_midi: int | None = None,
    transpose_chromatic: int = 0,
    label: str = "written_pitch",
    code: str = "invalid_arguments",
) -> dict:
    if not isinstance(obj, dict) or set(obj.keys()) != {"step", "alter", "octave"}:
        raise PocketError(f"{label} requires exactly step, alter, and octave", code=code)
    step = obj["step"]
    if not isinstance(step, str) or step not in STEPS:
        raise PocketError(f"{label}.step must be one of A through G", code=code)
    alter = _check_int(obj["alter"], f"{label}.alter", -2, 2, code=code)
    octave = _check_int(obj["octave"], f"{label}.octave", 0, 9, code=code)
    cleaned = {"step": step, "alter": alter, "octave": octave}
    sounding = written_pitch_midi(cleaned, transpose_chromatic=transpose_chromatic)
    if not (0 <= sounding <= 127):
        raise PocketError(
            f"{label} resolves to out-of-range MIDI pitch {sounding}",
            code=code,
            hint="Written pitch step, alter, and octave must resolve to MIDI 0..127.",
        )
    if expected_midi is not None and sounding != expected_midi:
        raise PocketError(
            f"{label} sounding pitch {sounding} disagrees with midi_note {expected_midi}",
            code=code,
            hint="Written pitch step, alter, and octave must match midi_note under transpose_chromatic.",
        )
    return cleaned


def transpose_pitch_class_spelling(
    spelling: dict, diatonic_steps: int, chromatic_semitones: int, *, code: str = "invalid_arguments"
) -> dict:
    """Transpose a PitchClassSpelling by exact (diatonic_steps, chromatic_semitones), refusing |alter| > 2."""
    cleaned = validate_pitch_class_spelling(spelling, code=code)
    old_idx = STEP_INDEX[cleaned["step"]]
    new_idx = (old_idx + diatonic_steps) % 7
    new_step = STEP_ORDER[new_idx]
    target_pc = (pitch_class(cleaned) + chromatic_semitones) % 12
    # Choose alter in [-2, 2] closest to 0 that hits target_pc.
    diff = (target_pc - STEPS[new_step]) % 12
    if diff > 6:
        diff -= 12
    if not (-2 <= diff <= 2):
        raise PocketError(
            f"Transposing {format_pitch_class_spelling(cleaned)} by ({diatonic_steps}, {chromatic_semitones}) "
            f"requires alter={diff}, outside [-2, 2]",
            code=code,
            hint="Use an enharmonically compatible transposition interval so all spellings stay within double flats/sharps.",
        )
    return {"step": new_step, "alter": diff}


def transpose_written_pitch(
    wp: dict, diatonic_steps: int, chromatic_semitones: int, *, code: str = "invalid_arguments"
) -> dict:
    """Transpose a WrittenPitch by exact (diatonic_steps, chromatic_semitones), refusing |alter| > 2 or bad octave."""
    cleaned = validate_written_pitch(wp, code=code)
    total_diatonic = cleaned["octave"] * 7 + STEP_INDEX[cleaned["step"]] + diatonic_steps
    new_octave, new_step_idx = divmod(total_diatonic, 7)
    if not (0 <= new_octave <= 9):
        raise PocketError(f"Transposed octave {new_octave} is outside [0, 9]", code=code)
    new_step = STEP_ORDER[new_step_idx]
    target_midi = written_pitch_midi(cleaned) + chromatic_semitones
    new_alter = target_midi - (12 * (1 + new_octave) + STEPS[new_step])
    if not (-2 <= new_alter <= 2):
        raise PocketError(
            f"Transposing written pitch requires alter={new_alter}, outside [-2, 2]",
            code=code,
            hint="Choose a diatonic/chromatic transposition whose written pitches stay within double flats/sharps.",
        )
    return validate_written_pitch(
        {"step": new_step, "alter": new_alter, "octave": new_octave},
        expected_midi=target_midi,
        code=code,
    )


def validate_key_context(obj: object, *, label: str = "key_context", code: str = "invalid_arguments") -> dict:
    if not isinstance(obj, dict) or set(obj.keys()) != {"tonic", "mode"}:
        raise PocketError(f"{label} requires exactly tonic and mode", code=code)
    tonic = validate_pitch_class_spelling(obj["tonic"], label=f"{label}.tonic", code=code)
    mode = obj["mode"]
    if not isinstance(mode, str) or mode not in _MODE_SET:
        raise PocketError(f"{label}.mode must be one of {sorted(_MODE_SET)}", code=code)
    return {"tonic": tonic, "mode": mode}


def validate_attribution(obj: object, *, label: str = "attribution", code: str = "invalid_arguments") -> dict:
    if not isinstance(obj, dict) or set(obj.keys()) != {"actor", "actor_kind", "statement", "uncertainty"}:
        raise PocketError(f"{label} requires actor, actor_kind, statement, and uncertainty", code=code)
    actor = _check_text(obj["actor"], f"{label}.actor", 256, code=code)
    actor_kind = obj["actor_kind"]
    if actor_kind not in ("human", "agent"):
        raise PocketError(f"{label}.actor_kind must be 'human' or 'agent'", code=code)
    statement = _check_text(obj["statement"], f"{label}.statement", 4096, code=code)
    uncertainty = obj["uncertainty"]
    if not isinstance(uncertainty, list) or len(uncertainty) > 32:
        raise PocketError(f"{label}.uncertainty must be a list of at most 32 strings", code=code)
    cleaned_unc = [_check_text(item, f"{label}.uncertainty[]", 1024, code=code) for item in uncertainty]
    return {
        "actor": actor,
        "actor_kind": actor_kind,
        "statement": statement,
        "uncertainty": cleaned_unc,
    }


def validate_technique_tags(tags: object, *, label: str = "technique_tags", code: str = "invalid_arguments") -> list[str]:
    if not isinstance(tags, list) or len(tags) > 8:
        raise PocketError(f"{label} must be a list of 0..8 technique tags", code=code)
    seen: set[str] = set()
    cleaned: list[str] = []
    for tag in tags:
        if not isinstance(tag, str) or tag not in _TECHNIQUE_TAG_SET:
            raise PocketError(f"Unsupported technique tag {tag!r}", code=code)
        if tag in seen:
            raise PocketError(f"Duplicate technique tag {tag!r}", code=code)
        seen.add(tag)
        cleaned.append(tag)
    return cleaned


def _format_quality_and_extensions(quality: str, extensions: list[str]) -> str:
    """Render base quality + diatonic upper extensions using standardized lowercase style."""
    highest = extensions[-1] if extensions else None
    remaining_ext: list[str] = []
    if quality == "maj":
        if not extensions:
            return ""
        return f"add{','.join(extensions)}" if len(extensions) == 1 else f"({','.join(f'add{e}' for e in extensions)})"
    if quality == "min":
        if not extensions:
            return "m"
        return f"m(add{','.join(extensions)})"
    if quality == "maj7":
        if highest == "13":
            base = "maj13"
            remaining_ext = [e for e in extensions if e not in ("9", "13")]
        elif highest == "11":
            base = "maj11"
            remaining_ext = [e for e in extensions if e not in ("9", "11")]
        elif highest == "9":
            base = "maj9"
        else:
            base = "maj7"
        return base + (f"({','.join(remaining_ext)})" if remaining_ext else "")
    if quality == "m7":
        if highest == "13":
            base = "m13"
        elif highest == "11":
            base = "m11"
        elif highest == "9":
            base = "m9"
        else:
            base = "m7"
        return base
    if quality == "7":
        if highest == "13":
            base = "13"
        elif highest == "11":
            base = "11"
        elif highest == "9":
            base = "9"
        else:
            base = "7"
        return base
    if quality == "m_maj7":
        if highest == "13":
            return "m(maj13)"
        if highest == "11":
            return "m(maj11)"
        if highest == "9":
            return "m(maj9)"
        return "m(maj7)"
    if quality == "aug_maj7":
        base = "aug(maj7)"
        return base + (f"({','.join(extensions)})" if extensions else "")
    if quality == "6" and extensions == ["9"]:
        return "6/9"
    if quality == "m6" and extensions == ["9"]:
        return "m6/9"
    if quality in ("7sus4", "7sus2") and highest in ("9", "13"):
        sus = quality[1:]
        return f"{highest}{sus}"
    base = quality
    return base + (f"({','.join(extensions)})" if extensions else "")


def format_chord_symbol(chord: dict) -> str:
    """Deterministically format a validated StructuredChord into its canonical symbol string."""
    if chord["kind"] == "no_chord":
        return "N.C."
    root_str = format_pitch_class_spelling(chord["root"])
    quality = chord["quality"]
    extensions = chord.get("extensions", [])
    alterations = chord.get("alterations", [])
    omissions = chord.get("omissions", [])
    bass = chord.get("bass")

    body = _format_quality_and_extensions(quality, extensions)
    modifiers: list[str] = list(alterations)
    for om in omissions:
        modifiers.append(f"no{om}")
    mod_str = f"({','.join(modifiers)})" if modifiers else ""
    bass_str = f"/{format_pitch_class_spelling(bass)}" if bass is not None else ""
    return f"{root_str}{body}{mod_str}{bass_str}"


def validate_structured_chord(obj: object, *, label: str = "chord", code: str = "invalid_arguments") -> dict:
    """Validate and canonicalize a StructuredChord (either no_chord or named chord)."""
    if not isinstance(obj, dict):
        raise PocketError(f"{label} must be an object", code=code)
    kind = obj.get("kind")
    if kind == "no_chord":
        unknown = set(obj.keys()) - {"kind", "symbol"}
        if unknown:
            raise PocketError(f"{label} (no_chord) has unsupported fields: {sorted(unknown)}", code=code)
        if "symbol" in obj and obj["symbol"] != "N.C.":
            raise PocketError(f"{label}.symbol must be 'N.C.' for no_chord", code=code)
        return {"kind": "no_chord", "symbol": "N.C."}
    if kind != "chord":
        raise PocketError(f"{label}.kind must be 'chord' or 'no_chord'", code=code)

    allowed = {
        "kind",
        "root",
        "quality",
        "extensions",
        "alterations",
        "omissions",
        "bass",
        "upper_structure",
        "symbol",
        "allow_split_degrees",
    }
    unknown = set(obj.keys()) - allowed
    if unknown:
        raise PocketError(f"{label} has unsupported fields: {sorted(unknown)}", code=code)
    if "root" not in obj or "quality" not in obj:
        raise PocketError(f"{label} requires root and quality", code=code)

    root = validate_pitch_class_spelling(obj["root"], label=f"{label}.root", code=code)
    quality = obj["quality"]
    if not isinstance(quality, str) or quality not in _QUALITY_SET:
        raise PocketError(f"{label}.quality must be one of {QUALITIES}", code=code)

    allow_split = obj.get("allow_split_degrees", False)
    if not isinstance(allow_split, bool):
        raise PocketError(f"{label}.allow_split_degrees must be a boolean", code=code)

    raw_ext = obj.get("extensions", [])
    if not isinstance(raw_ext, list):
        raise PocketError(f"{label}.extensions must be a list", code=code)
    extensions: list[str] = []
    for ext in raw_ext:
        if not isinstance(ext, str) or ext not in _EXTENSION_ORDER:
            raise PocketError(f"{label}.extensions contains unsupported value {ext!r}", code=code)
        if ext in extensions:
            raise PocketError(f"{label}.extensions contains duplicate {ext!r}", code=code)
        extensions.append(ext)
    if extensions != sorted(extensions, key=_EXTENSION_ORDER.__getitem__):
        raise PocketError(f"{label}.extensions must be in ascending order {EXTENSIONS}", code=code)

    raw_alt = obj.get("alterations", [])
    if not isinstance(raw_alt, list):
        raise PocketError(f"{label}.alterations must be a list", code=code)
    alterations: list[str] = []
    for alt in raw_alt:
        if not isinstance(alt, str) or alt not in _ALTERATION_ORDER:
            raise PocketError(f"{label}.alterations contains unsupported value {alt!r}", code=code)
        if alt in alterations:
            raise PocketError(f"{label}.alterations contains duplicate {alt!r}", code=code)
        alterations.append(alt)
    if alterations != sorted(alterations, key=_ALTERATION_ORDER.__getitem__):
        raise PocketError(f"{label}.alterations must be in canonical order {ALTERATIONS}", code=code)

    raw_om = obj.get("omissions", [])
    if not isinstance(raw_om, list):
        raise PocketError(f"{label}.omissions must be a list", code=code)
    omissions: list[str] = []
    for om in raw_om:
        if not isinstance(om, str) or om not in _OMISSION_ORDER:
            raise PocketError(f"{label}.omissions contains unsupported value {om!r}", code=code)
        if om in omissions:
            raise PocketError(f"{label}.omissions contains duplicate {om!r}", code=code)
        omissions.append(om)
    if omissions != sorted(omissions, key=_OMISSION_ORDER.__getitem__):
        raise PocketError(f"{label}.omissions must be in canonical order {OMISSIONS}", code=code)

    # Grammar & canonicalization guards
    if quality == "7alt" and extensions and not allow_split:
        raise PocketError(
            f"{label}: quality '7alt' forbids natural extensions {extensions} unless allow_split_degrees=true",
            code="invalid_request",
            hint="Omit natural extensions on 7alt or set allow_split_degrees=true explicitly.",
        )
    if "b5" in alterations and quality in ("m7b5", "dim", "dim7"):
        raise PocketError(f"{label}: 'b5' is already implied by quality {quality!r}", code=code)
    if "#5" in alterations and quality in ("maj", "7", "maj7", "aug", "aug7", "aug_maj7"):
        raise PocketError(
            f"{label}: '#5' is forbidden on quality {quality!r}; use 'aug'/'aug7'/'aug_maj7' or 'b13'",
            code=code,
            hint="Canonicalize augmented fifths using quality 'aug'/'aug7'/'aug_maj7' or alteration 'b13'.",
        )
    if "b5" in alterations and "#5" in alterations:
        raise PocketError(
            f"{label}: cannot combine 'b5' and '#5' on the same chord; use ['#11', 'b13']",
            code=code,
        )

    # Guard mixed natural + altered same-degree tensions behind allow_split_degrees
    split_conflicts = (
        ("9", {"b9", "#9"}),
        ("11", {"#11"}),
        ("13", {"b13"}),
    )
    if not allow_split:
        for ext, conflicting_alts in split_conflicts:
            if ext in extensions and any(alt in alterations for alt in conflicting_alts):
                raise PocketError(
                    f"{label}: combining natural extension '{ext}' with altered tension on the same degree "
                    "requires allow_split_degrees=true",
                    code="invalid_request",
                    hint="Set allow_split_degrees=true to combine natural and altered tensions on the same degree.",
                )

    if "7" in omissions and quality not in _SEVENTH_QUALITIES:
        raise PocketError(f"{label}: cannot omit '7' on quality {quality!r} which has no 7th", code=code)
    if "3" in omissions and quality == "5":
        raise PocketError(f"{label}: quality '5' already has no 3rd to omit", code=code)
    if "5" in omissions and ("b5" in alterations or "#5" in alterations):
        raise PocketError(f"{label}: cannot omit '5' while declaring 'b5' or '#5' alteration", code=code)

    raw_bass = obj.get("bass", None)
    bass: dict | None = None
    if raw_bass is not None:
        bass = validate_pitch_class_spelling(raw_bass, label=f"{label}.bass", code=code)
        if bass == root:
            raise PocketError(
                f"{label}.bass matches root; omit bass or set bass=null for root position",
                code=code,
                hint="Set bass to null when the bass note equals the chord root.",
            )

    raw_ust = obj.get("upper_structure")
    upper_structure: dict | None = None
    if raw_ust is not None:
        if not isinstance(raw_ust, dict) or set(raw_ust.keys()) != {"root", "quality"}:
            raise PocketError(f"{label}.upper_structure requires exactly root and quality", code=code)
        ust_root = validate_pitch_class_spelling(raw_ust["root"], label=f"{label}.upper_structure.root", code=code)
        ust_q = raw_ust["quality"]
        if ust_q not in ("maj", "min"):
            raise PocketError(f"{label}.upper_structure.quality must be 'maj' or 'min'", code=code)
        upper_structure = {"root": ust_root, "quality": ust_q}

    cleaned: dict = {
        "kind": "chord",
        "root": root,
        "quality": quality,
        "extensions": extensions,
        "alterations": alterations,
        "omissions": omissions,
        "bass": bass,
    }
    if upper_structure is not None:
        cleaned["upper_structure"] = upper_structure
    if allow_split:
        cleaned["allow_split_degrees"] = True

    canonical_symbol = format_chord_symbol(cleaned)
    if "symbol" in obj:
        if not isinstance(obj["symbol"], str) or obj["symbol"] != canonical_symbol:
            raise PocketError(
                f"{label}.symbol {obj['symbol']!r} disagrees with canonical symbol {canonical_symbol!r}",
                code=code,
                hint=f"Omit symbol to auto-compute or supply canonical '{canonical_symbol}'.",
            )
    cleaned["symbol"] = canonical_symbol
    return cleaned


def chord_pitch_classes(chord: dict) -> dict:
    """Project a validated StructuredChord into pitch-class sets and guide tones."""
    validated = validate_structured_chord(chord)
    if validated["kind"] == "no_chord":
        return {
            "root_pc": None,
            "bass_pc": None,
            "core_pcs": [],
            "tension_pcs": [],
            "altered_halo_pcs": [],
            "guide_tone_pcs": [],
            "all_pcs": [],
        }
    root_pc = pitch_class(validated["root"])
    bass_pc = pitch_class(validated["bass"]) if validated["bass"] is not None else root_pc
    omissions = set(validated["omissions"])
    slots = dict(_QUALITY_SLOTS[validated["quality"]])
    alterations = validated["alterations"]

    # Replace P5 with b5/#5 in core_pcs rather than emitting both.
    if "b5" in alterations:
        slots["5"] = 6
    elif "#5" in alterations:
        slots["5"] = 8

    core_pcs: list[int] = []
    for slot_name in ("root", "3", "5", "6", "7"):
        if slot_name in slots and slot_name not in omissions:
            pc = (root_pc + slots[slot_name]) % 12
            if pc not in core_pcs:
                core_pcs.append(pc)

    guide_tone_pcs: list[int] = []
    for slot_name in ("3", "7", "6"):
        if slot_name in slots and slot_name not in omissions:
            pc = (root_pc + slots[slot_name]) % 12
            if pc not in guide_tone_pcs:
                guide_tone_pcs.append(pc)

    tension_pcs: list[int] = []
    for ext in validated["extensions"]:
        pc = (root_pc + _EXTENSION_SEMITONES[ext]) % 12
        if pc not in tension_pcs:
            tension_pcs.append(pc)
    for alt in alterations:
        if alt in ("b5", "#5"):
            continue
        pc = (root_pc + _ALTERATION_SEMITONES[alt]) % 12
        if pc not in tension_pcs:
            tension_pcs.append(pc)

    altered_halo_pcs: list[int] = []
    if validated["quality"] == "7alt" and not alterations:
        altered_halo_pcs = [(root_pc + iv) % 12 for iv in (1, 3, 6, 8)]

    all_set = set(core_pcs) | set(tension_pcs) | {bass_pc}
    return {
        "root_pc": root_pc,
        "bass_pc": bass_pc,
        "core_pcs": core_pcs,
        "tension_pcs": tension_pcs,
        "altered_halo_pcs": altered_halo_pcs,
        "guide_tone_pcs": guide_tone_pcs,
        "all_pcs": sorted(all_set),
    }


def interval_label(semitones_mod12: int) -> str:
    """Return neutral interval-class label for semitones mod 12."""
    return _INTERVAL_LABELS[int(semitones_mod12) % 12]


def pitch_class_to_spelling(pc: int, key_context: dict | None = None) -> dict:
    """Deterministically map a pitch class (0..11) to a PitchClassSpelling.

    When key_context is provided (with a 7-note mode), prefers diatonic scale
    spellings first, then flat/sharp chromatic spellings matching the key's
    accidental bias; otherwise uses NEUTRAL_PC_SPELLINGS.
    """
    target = int(pc) % 12
    if key_context is not None:
        kc = validate_key_context(key_context)
        mode = kc["mode"]
        if mode in _MODE_INTERVALS:
            tonic = kc["tonic"]
            tonic_step_idx = STEP_INDEX[tonic["step"]]
            tonic_pc = pitch_class(tonic)
            scale_spellings: dict[int, dict] = {}
            flat_count = 0
            sharp_count = 0
            for degree, semitones in enumerate(_MODE_INTERVALS[mode]):
                step_name = STEP_ORDER[(tonic_step_idx + degree) % 7]
                deg_pc = (tonic_pc + semitones) % 12
                diff = (deg_pc - STEPS[step_name]) % 12
                if diff > 6:
                    diff -= 12
                if -2 <= diff <= 2:
                    scale_spellings[deg_pc] = {"step": step_name, "alter": diff}
                    if diff < 0:
                        flat_count += 1
                    elif diff > 0:
                        sharp_count += 1
            if target in scale_spellings:
                return dict(scale_spellings[target])
            # Chromatic tone outside the 7-note mode: match key's flat vs sharp bias.
            prefer_flats = flat_count > sharp_count or (flat_count == sharp_count and tonic["alter"] < 0)
            if prefer_flats:
                for step_name in STEP_ORDER:
                    if (STEPS[step_name] - 1) % 12 == target:
                        return {"step": step_name, "alter": -1}
            else:
                for step_name in STEP_ORDER:
                    if (STEPS[step_name] + 1) % 12 == target:
                        return {"step": step_name, "alter": 1}
    return dict(NEUTRAL_PC_SPELLINGS[target])


def midi_to_written_pitch(midi_note: int, key_context: dict | None = None) -> dict:
    """Derive a deterministic WrittenPitch for a MIDI note (0..127) using key_context or neutral spellings."""
    _check_int(midi_note, "midi_note", 0, 127)
    spelling = pitch_class_to_spelling(midi_note % 12, key_context=key_context)
    # Solve 12*(1 + octave) + STEPS[step] + alter == midi_note
    base = STEPS[spelling["step"]] + spelling["alter"]
    octave = (midi_note - base) // 12 - 1
    if not (0 <= octave <= 9):
        # Edge case at MIDI 0/127 with Cb/B# wrapping: fall back to natural/neutral spelling.
        spelling = dict(NEUTRAL_PC_SPELLINGS[midi_note % 12])
        base = STEPS[spelling["step"]] + spelling["alter"]
        octave = (midi_note - base) // 12 - 1
    return validate_written_pitch(
        {"step": spelling["step"], "alter": spelling["alter"], "octave": octave},
        expected_midi=midi_note,
    )
