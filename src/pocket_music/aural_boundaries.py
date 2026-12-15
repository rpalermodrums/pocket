# SPDX-License-Identifier: AGPL-3.0-only
"""Give each internal musical-crop boundary a single two-sided onset observation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import peek

BOUNDARY_SCHEMA = "pocket.aural-boundary-attacks/v1"


@dataclass
class BoundaryAttacks:
    center: int
    context_start: int
    context_end: int
    owned_start: int
    owned_end: int
    rate: int
    minimum_center_spacing: int
    events: list[dict]

    @classmethod
    def measure(
        cls,
        audio_path,
        source,
        center,
        *,
        preloaded_pcm: tuple[np.ndarray, int] | None = None,
    ):
        rate = source["sample_rate"]
        start = max(0, center - rate)
        end = min(source["frames"], center + rate)
        original, audio, analysis_rate = peek._read_analysis_audio(
            audio_path,
            rate,
            start,
            end,
            channels=source.get("channels"),
            total_frames=source.get("frames"),
            preloaded_pcm=preloaded_pcm,
        )
        hop = min(peek._HOP, max(1, min(512, len(audio)) // 4))
        spacing_bins = max(1, round(peek._ONSET_MIN_SPACING_SECONDS * analysis_rate / hop))
        spacing = max(1, round(spacing_bins * hop * rate / analysis_rate))
        lo, hi = max(start, center - spacing), min(end, center + spacing)
        events = []
        if len(audio) >= 64 and float(np.sqrt(np.mean(original**2))) >= 10 ** (-70 / 20):
            detected, _, _ = peek._onsets(audio, analysis_rate, original, rate, start)
            events = [event for event in detected if lo <= event["source_frame"] < hi]
        return cls(center, start, end, lo, hi, rate, spacing, events)

    def replaces(self, event, crop_start):
        """Resolve at the same pre-refinement spectral centers used by Peek's peak picker."""
        frame = event["source_frame"]
        if self.owned_start <= frame < self.owned_end:
            return True
        center = crop_start + round(event["spectral_frame_region_seconds"] * self.rate)
        # At an ownership edge two crops can refine the same spectral attack to
        # different sample positions. Centers one detector spacing apart remain distinct.
        return any(
            abs(center - (self.context_start + round(e["spectral_frame_region_seconds"] * self.rate)))
            < self.minimum_center_spacing
            for e in self.events
        )

    def write(self, writer, source):
        producer = f"pocket.peek/{peek.ANALYSIS_VERSION}"
        document_id = writer.document(
            BOUNDARY_SCHEMA,
            {
                "schema": BOUNDARY_SCHEMA,
                "asset_sha256": source["sha256"],
                "sample_rate": self.rate,
                "producer": producer,
                "method": "two_sided_positive_spectral_flux_with_original_waveform_envelope_refinement",
                "boundary_frame": self.center,
                "context_frames": [self.context_start, self.context_end],
                "owned_frames": [self.owned_start, self.owned_end],
                "spectral_peak_minimum_spacing_frames": self.minimum_center_spacing,
                "relative_strength_scope": "context_frames",
                "events": self.events,
            },
        )
        for index, event in enumerate(self.events):
            frame = event["source_frame"]
            writer.record(
                "rhythm.attack",
                producer,
                "measurement",
                frame,
                frame + 1,
                {**event, "document_id": document_id, "pointer": f"/events/{index}"},
            )
