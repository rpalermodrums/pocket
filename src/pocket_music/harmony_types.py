# SPDX-License-Identifier: AGPL-3.0-only
"""Strict TypedDict contracts for Pocket's shared harmonic model and providers."""
from __future__ import annotations

from typing import Literal, NotRequired

from typing_extensions import TypedDict

from .artifact_store import ArtifactHandle
from .music_types import Rational

StepName = Literal["C", "D", "E", "F", "G", "A", "B"]

ChordQuality = Literal[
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
]

ChordExtension = Literal["9", "11", "13"]
ChordAlteration = Literal["b5", "#5", "b9", "#9", "#11", "b13"]
ChordOmission = Literal["root", "3", "5", "7"]

KeyMode = Literal[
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
]

TechniqueTag = Literal[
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
]


class PitchClassSpelling(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    step: StepName
    alter: int


class WrittenPitch(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    step: StepName
    alter: int
    octave: int


class NoChord(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    kind: Literal["no_chord"]
    symbol: NotRequired[Literal["N.C."]]


class UpperStructureTriad(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    root: PitchClassSpelling
    quality: Literal["maj", "min"]


class NamedChord(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    kind: Literal["chord"]
    root: PitchClassSpelling
    quality: ChordQuality
    extensions: NotRequired[list[ChordExtension]]
    alterations: NotRequired[list[ChordAlteration]]
    omissions: NotRequired[list[ChordOmission]]
    bass: NotRequired[PitchClassSpelling | None]
    upper_structure: NotRequired[UpperStructureTriad]
    symbol: NotRequired[str]
    allow_split_degrees: NotRequired[bool]


StructuredChord = NoChord | NamedChord


class KeyContext(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    tonic: PitchClassSpelling
    mode: KeyMode


class HarmonyAttribution(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    actor: str
    actor_kind: Literal["human", "agent"]
    statement: str
    uncertainty: list[str]


class ProposedChordSpan(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    span_qn: list[Rational | int]
    chord: StructuredChord


class ReplaceVoicingHypothesis(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    label: str
    actor: str
    actor_kind: Literal["human", "agent"]
    statement: str
    uncertainty: list[str]
    baseline_chord: StructuredChord | None
    proposed_chords: list[ProposedChordSpan]
    technique_tags: list[TechniqueTag]
    progression_ref: ArtifactHandle | None


class MidiAnalyzeOptions(TypedDict, total=False):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    melody_role: str | None
    harmony_roles: list[str] | None
    include_muted: bool
    low_interval_profile: Literal["jazz-piano-lil-reference/v1", "custom", "none"]
    low_interval_limits: dict[str, int] | None
    progression: ArtifactHandle | None
    origin_arrangement_qn: Rational | int | None
    max_slices: int


__all__ = [
    "ChordAlteration",
    "ChordExtension",
    "ChordOmission",
    "ChordQuality",
    "HarmonyAttribution",
    "KeyContext",
    "KeyMode",
    "MidiAnalyzeOptions",
    "NamedChord",
    "NoChord",
    "PitchClassSpelling",
    "ProposedChordSpan",
    "ReplaceVoicingHypothesis",
    "StepName",
    "StructuredChord",
    "TechniqueTag",
    "WrittenPitch",
]
