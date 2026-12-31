# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded capability discovery. Descriptors never dispatch an operation."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys

from .artifact_store import digest, receipt
from .errors import PocketError

# Public name, provider module, domain, operation, read-only, summary.
PUBLIC_CAPABILITIES = (
    ('sample_material_create', 'sample_material', 'sample', 'create', False, 'Retain exact source-frame zones, explicit pad bindings and editable sample triggers; no inferred pitches.'),
    ('sample_material_query', 'sample_material', 'sample', 'query', True, 'Verify and inspect a source-bound sample material revision.'),
    ('sample_material_transform', 'sample_material', 'sample', 'transform', False, 'Apply literal trigger edits while retaining exact source zones and parent revisions.'),
    ('sample_material_replace_pattern', 'sample_material', 'sample', 'replace_pattern', False, 'Retain zones and original source bytes while publishing a new trigger revision.'),
    ('playable_export', 'sample_material', 'sample', 'export', False, 'Prepare a new self-contained sample/MIDI package and explicit manual Ableton receiver settings; native playability remains unverified.'),
    ('performance_import', 'performance', 'performance', 'import', False, 'Retain supplied MIDI take bytes, controls and explicit clock/coverage evidence without inferring performed history.'),
    ('performance_extract', 'performance', 'performance', 'extract', False, 'Extract an attributed exact take selection without replacing its source or silently dropping controls.'),
    ('shuttle_build_bridge', 'shuttle', 'performance', 'build_bridge', False, 'Build the optional local Serato/FLX4 bridge without starting it.'),
    ('shuttle_prepare', 'shuttle', 'performance', 'prepare', False, 'Snapshot one local crate and prepare an unordered Whisker session.'),
    ('shuttle_observe', 'shuttle', 'performance', 'observe', True, 'Read fresh supported Serato state and actual master signal; no listening claim.'),
    ('shuttle_options', 'shuttle', 'performance', 'options', True, 'Propose next records using the crate, history and observed current deck.'),
    ('shuttle_act', 'shuttle', 'performance', 'act', False, 'One revision-checked bounded move with native observation, replay and FLX4 takeover.'),
    ('shuttle_request_status', 'shuttle', 'performance', 'request_status', True, 'Inspect a retained native request without redispatch.'),
    ('request_status', 'artifact_store', 'artifact', 'status', True, 'Inspect request journals and retained artifact integrity without redispatching.'),
    ('material_import', 'material', 'material', 'import', False, 'Retain source bytes and project supported MIDI material.'),
    ('material_query', 'material', 'material', 'query', True, 'Bounded summaries, exact selections and semantic differences.'),
    ('material_spell', 'material', 'material', 'spell', False, 'Batch-attach or update enharmonic written_pitch spellings on notes of an immutable material revision.'),
    ('material_sequence', 'material_sequence', 'material', 'sequence', False, 'Construct declared whole-clip note occurrences with retained parents and explicit clock/placement.'),
    ('material_structure', 'material_structure', 'material', 'structure', False, 'Attributed phrase and motif relationships bound to exact material revisions.'),
    ('harmony_progression_create', 'harmony_progression', 'harmony', 'create', False, 'Create an immutable rational-time chord progression artifact on an arrangement_qn clock.'),
    ('harmony_progression_edit', 'harmony_progression', 'harmony', 'edit', False, 'Edit a chord progression with span replacements, diatonic transposition, key regions, locks and parent lineage.'),
    ('harmony_progression_query', 'harmony_progression', 'harmony', 'query', True, 'Query bounded summary, chord spans or key regions of a harmony progression revision.'),
    ('harmony_progression_diff', 'harmony_progression', 'harmony', 'diff', True, 'Compare two harmony progression revisions on matching clocks and return piecewise-constant chord diffs.'),
    ('harmony_voicing_propose', 'harmony_voicing', 'harmony', 'propose', False, 'Deterministically generate bounded voicing candidate materials alongside no_addition with transparent geometric metrics.'),
    ('midi_analyze', 'midi_analysis', 'midi', 'analyze', True, 'Symbolic statistics, declared-voice intervals and role gate relationships.'),
    ('midi_generate', 'midi_generate', 'midi', 'generate', False, 'Deterministic explicit patterns, alternatives and no addition.'),
    ('midi_develop', 'midi_develop', 'midi', 'develop', False, 'Bounded explicit motif repetitions and seeded endpoint alternatives through public providers.'),
    ('midi_arrangement_develop', 'arrangement_develop', 'midi', 'arrangement_develop', False, 'Develop explicit whole-clip sections from an attributed graph, retaining exact locks and unchanged alternatives.'),
    ('midi_arrangement_query', 'arrangement_develop', 'midi', 'arrangement_query', True, 'Query revision-bound sections and sparse changes with verified source and identity proofs.'),
    ('midi_timing_alternatives', 'midi_timing_alternatives', 'midi', 'timing_alternatives', False, 'Compose explicitly matched authored audio evidence and declared clocks through exact public note shifts; retain unchanged music.'),
    ('midi_timing_query', 'midi_timing_alternatives', 'midi', 'timing_query', True, 'Query bounded timing proofs after isolated public-edit replay without source audio or a model runtime.'),
    ('midi_lifecycle', 'midi_lifecycle', 'midi', 'lifecycle', False, 'Declared symbolic note/sustain/tail reservations; no receiver or allocation qualification.'),
    ('midi_transform', 'midi_edit', 'midi', 'transform', False, 'Literal notes, split/merge, selected edits, explicit grid/groove timing, dynamics and attributed revoicing with exact locks.'),
    ('midi_reference_render', 'midi_reference_render', 'midi', 'reference_render', False, 'Deterministically render MIDI material to reference-timbre float64 WAV audio; never exact-source PCM or production audio.'),
    ('midi_reference_compare', 'midi_reference_render', 'midi', 'reference_compare', False, 'Bind baseline and candidate MIDI reference renders to a question for browser A/B listening review.'),
    ('midi_export', 'midi_io', 'midi', 'export', False, 'SMF derivative with explicit fidelity, raw-event policy and optional exact CC1/CC11 steps.'),
    ('midi_expression_plan', 'midi_expression', 'expression', 'plan', False, 'Declared member-channel allocation and exact expression bytes; receiver setup remains unverified.'),
    ('aural_build', 'aural_build', 'audio', 'aural_build', False, 'Create a portable time-indexed recording analysis at a fresh path.'),
    ('aural_inspect', 'aural_store', 'audio', 'aural_inspect', True, 'Discover recording identity, evidence layers and temporal coverage.'),
    ('aural_query', 'aural_store', 'audio', 'aural_query', True, 'Page through evidence overlapping an exact source-frame interval.'),
    ('aural_detail', 'aural_store', 'audio', 'aural_detail', True, 'Open an original evidence document or record by JSON pointer.'),
    ('aural_contrast', 'aural_tools', 'audio', 'aural_contrast', True, 'Compare measured broadband and band power across a cue in one recording.'),
    ('aural_render_audit', 'aural_tools', 'audio', 'aural_render_audit', True, 'Strictly audit signal.window levels, silence spans and slot transitions without silent fallbacks.'),
    ('aural_validate', 'aural_tools', 'audio', 'aural_validate', True, 'Check interchange integrity, coverage, coordinates and evidence links.'),
    ('aural_handoff', 'aural_handoff', 'audio', 'aural_handoff', True, 'Measure a scored cue against aligned master and deck prints, or compare two renditions.'),
    ('aural_handoff_batch', 'aural_handoff', 'audio', 'aural_handoff_batch', True, 'Evaluate multiple scored cues in one manifest while hashing each physical print once.'),
    ('aural_live_read', 'aural_live', 'audio', 'aural_live_read', True, 'Tail committed signal windows and gaps on a provisional capture clock.'),
    ('aural_live_seal', 'aural_live', 'audio', 'aural_live_seal', False, 'Bind a finished capture to verified audio and publish its AURAL edition.'),
    ('aural_score_attach', 'aural_score', 'audio', 'aural_score_attach', False, 'Embed a source-bound performed and written score in a new AURAL edition.'),
    ('aural_score_export', 'aural_score_export', 'audio', 'aural_score_export', False, 'Export the ensemble and each selected part to MIDI, ABC and MusicXML.'),
    ('aural_passage_attach', 'aural_passages', 'audio', 'aural_passage_attach', False, 'Embed attributed, timed sung lines in a new AURAL edition.'),
    ('aural_passage_search', 'aural_passages', 'audio', 'aural_passage_search', True, 'Find cited occurrences of a phrase in sung lyrics, listener feedback or annotations.'),
    ('aural_enrich', 'aural_enrich', 'audio', 'aural_enrich', False, 'Create a child edition with scoped pitch, chord, acoustic changes, aligned stems and attributed annotations.'),
    ('aural_tempo_summary', 'aural_drum_grid', 'audio', 'aural_tempo_summary', True, 'Summarize rhythm.tempo and cross-crop grid hypotheses without pooling incompatible counting families.'),
    ('aural_cue_candidates', 'aural_drum_grid', 'audio', 'aural_cue_candidates', True, 'Rank evolving cue windows from AURAL or local audio with Beat-1 energy gates, spectral novelty, and optional harmonic fit.'),
    ('compute_beat_locked_warps', 'aural_drum_grid', 'audio', 'compute_beat_locked_warps', True, 'Compute adaptive beat-locked Ableton warp markers from AURAL attack and tempo evidence.'),
    ('compute_zero_phase_grid_lock', 'aural_drum_grid', 'audio', 'compute_zero_phase_grid_lock', True, 'Measure zero-phase Beat-1 downbeat origin and drift diagnostics on local audio.'),
    ('aural_groove_feel', 'aural_drum_grid', 'audio', 'aural_groove_feel', True, 'Measure four_on_floor_score, high-band triplet_ratio, and brightness_db without automatic edits.'),
    ('analyze_groove_feel_and_brightness', 'aural_drum_grid', 'audio', 'analyze_groove_feel_and_brightness', True, 'Measure four_on_floor_score, high-band triplet_ratio, and spectral brightness_db from audio or AURAL.'),
    ('check_tempo_fold_sanity', 'aural_drum_grid', 'audio', 'check_tempo_fold_sanity', True, 'Check candidate BPM against 1b/2b/4b/8b percussive autocorrelation to detect 3:4 or 5:8 tempo folds.'),
    ('detect_tempo_fold_autocorr', 'aural_drum_grid', 'audio', 'detect_tempo_fold_autocorr', True, 'Evaluate percussive autocorrelation across 0.75x, 1.0x, 1.333x, 1.5x, and 5:8 tempo fold ratios.'),
    ('score_bar1_beat1_parity', 'aural_drum_grid', 'audio', 'score_bar1_beat1_parity', True, 'Score quarter-note rotations q in {0..3} and sub-sixteenth kick step-0 alignment.'),
    ('verify_kick_step0_lock', 'aural_drum_grid', 'audio', 'verify_kick_step0_lock', True, 'Verify low-band (<=140 Hz) kick onset alignment at step 0 relative to Bar-1 Beat-1.'),
    ('scan_grid_phase_continuity', 'aural_drum_grid', 'audio', 'scan_grid_phase_continuity', True, 'Scan rolling bar-grid phase continuity and detect internal discrete beat/turnaround phase resets.'),
    ('resolve_cue_downbeat_zoom_out', 'aural_drum_grid', 'audio', 'resolve_cue_downbeat_zoom_out', True, 'Resolve cue-local Bar-1 Beat-1 and step-0 phase by zooming out across contiguous phase segments when local parity confidence is low.'),
    ('certify_recording_phrase_grid', 'aural_drum_grid', 'audio', 'certify_recording_phrase_grid', True, 'Certify full-recording Bar-1 Beat-1 (1.1.1), multi-bar phrase origin, and 16/14/12-step bar cycle hypotheses without mutating audio.'),
    ('estimate_phase_histogram_bpm', 'aural_drum_grid', 'audio', 'estimate_phase_histogram_bpm', True, 'Estimate exact BPM to 0.005 BPM via a 48-bin kick-flux phase histogram within explicit bpm_min/bpm_max bounds.'),
    ('lock_kick_and_clap_grid', 'aural_drum_grid', 'audio', 'lock_kick_and_clap_grid', True, 'Solve beat-1 start time and 2-endpoint linear warp markers via 80-260 Hz kick-punch and 900-4500 Hz beat-2/4 clap parity.'),
    ('compute_drift_tracked_warps', 'aural_drum_grid', 'audio', 'compute_drift_tracked_warps', True, 'Compute segmented multi-point warp markers tracking gradual vinyl/analog BPM drift every N bars.'),
    ('aural_layer_audit', 'aural_handoff', 'audio', 'aural_layer_audit', True, 'Audit host vs layer audio for sub-sixteenth phase lock, chroma clash, 300-3500 Hz crowding, and sub floor continuity.'),
    ('analyze_grid_stability', 'aural_handoff', 'audio', 'analyze_grid_stability', True, 'Measure genre-agnostic phrase-by-phrase onset phase stability, linear BPM drift, outro breakdowns, and macro Bar-1 hints.'),
    ('measure_overlap_flams', 'aural_handoff', 'audio', 'measure_overlap_flams', True, 'Measure direct Track-A-outro vs Track-B-intro beat-folded cross-correlation, Beat-1/Beat-3 swap risk, and mid-range snare collisions.'),
    ('aural_harmonic_compatibility', 'aural_harmony', 'audio', 'aural_harmonic_compatibility', True, 'Compare chroma pitch-class profiles and classify universal tonal-center relations between two AURAL editions.'),
    ('recommend_harmonic_pitch_shift', 'aural_harmony', 'audio', 'recommend_harmonic_pitch_shift', True, 'Rank integer semitone pitch-lock shifts for a layer chroma against a host chroma with small-shift naturalness bias.'),
    ('resolve_tonal_context_zoom_out', 'aural_harmony', 'audio', 'resolve_tonal_context_zoom_out', True, 'Resolve local vs multi-scale zoomed-out tonal context, candidate diatonic collections, and internal modulations when local tonal specificity is low.'),
    ('aural_compare_editions', 'aural_compare', 'audio', 'aural_compare_editions', True, 'Time-aligned bar/slice comparison of two sibling AURAL editions across chord symbols, split-register chroma, spectral bands and optional melody masking.'),
    ('aural_to_material', 'aural_bridge', 'audio', 'aural_to_material', False, 'Project verified AURAL score or layer evidence into immutable Pocket Core material, time-map, harmony progression and structure artifacts.'),
    ('material_to_aural_score', 'aural_bridge', 'audio', 'material_to_aural_score', False, 'Attach a Pocket Core material, time-map and optional harmony progression to an unscored AURAL edition as a validated polyphonic score.'),
    ('create_aural_record_bag', 'record_bag', 'selection', 'create_aural_bag', False, 'Create an immutable record bag enriched with verified AURAL measurements separate from listener verdicts.'),
    ('cluster_groove_chapters', 'whisker', 'selection', 'cluster_groove_chapters', True, 'Cluster tracks into feel/brightness chapters and flag >25% subdivision_pivot transitions while preserving baseline order.'),
    ('discover_external_tools', 'acquisition', 'acquisition', 'discover_tools', True, 'Discover optional yt-dlp, ffmpeg, ffprobe, and deno executables across PATH and standard bin directories.'),
    ('audit_crate_candidates', 'acquisition', 'acquisition', 'audit_crate_candidates', True, 'Audit local crate files/directories for junk titles, duration outliers, unreadable streams, and byte-SHA duplicates.'),
    ('inspect_dsp_capabilities', 'dsp_adapters', 'dsp', 'inspect_capabilities', True, 'Inspect local ffmpeg (libsoxr/librubberband), rubberband, optional pedalboard, and versioned DSP profiles.'),
    ('discover_dsp_adapters', 'dsp_adapters', 'dsp', 'discover_adapters', True, 'Discover structured offline DSP adapter availability and versioned resampling/warping profiles.'),
    ('list_dsp_profiles', 'dsp_adapters', 'dsp', 'list_profiles', True, 'List all versioned offline DSP profiles and current runtime availability.'),
    ('resample_audio', 'dsp_adapters', 'dsp', 'resample_audio', False, 'Explicitly resample a local audio file to a fresh output_path using a versioned DSP profile.'),
    ('warp_audio', 'dsp_adapters', 'dsp', 'warp_audio', False, 'Explicitly time-stretch a local audio file to a fresh output_path while preserving pitch.'),
    ('quantized_pre_roll_beats', 'dsp_adapters', 'dsp', 'quantized_pre_roll_beats', True, 'Compute an exact integer-bar pre-roll beat offset so pre-warped slices preserve Bar-1 Beat-1 parity.'),
    ('build_preroll_warp_markers', 'dsp_adapters', 'dsp', 'build_preroll_warp_markers', True, 'Generate dense warp markers anchored bit-exactly at pre_beats for pre-warped audio.'),
    ('warp_slice_with_quantized_preroll', 'dsp_adapters', 'dsp', 'warp_slice_with_quantized_preroll', False, 'Pre-warp an audio slice to a fresh path with integer-bar pre-roll and dense explicit warp markers.'),
    ('set_build_als', 'set_build_als', 'set', 'build_als', False, 'Build an offline Ableton Live .als set from a declarative spec with validated parent-anchored automation, EQ8 handoffs and breakdown-collision checks.'),
    ('build_continuous_tempo_curve', 'set_build_als', 'set', 'build_continuous_tempo_curve', True, 'Build a piecewise-linear tempo curve with constant-BPM overlap plateaus and optional metric modulations.'),
    ('build_portal_speed_invariant_warps', 'set_build_als', 'set', 'build_portal_speed_invariant_warps', True, 'Build 3-endpoint piecewise WarpMarkers keeping physical deck speed constant across an instant metric-modulation tempo portal.'),
    ('solve_all_overlap_phases', 'set_build_als', 'set', 'solve_all_overlap_phases', True, 'Solve two-endpoint overlap phase and affine slope alignment across consecutive set slots.'),
    ('verify_bar1_beat1_parity', 'set_build_als', 'set', 'verify_bar1_beat1_parity', True, 'Score Bar-1 Beat-1 quarter-note parity and step-0 kick lock for a set slot audio source.'),
    ('prepare_pitch_locked_slot_media', 'set_build_als', 'set', 'prepare_pitch_locked_slot_media', False, 'Prepare pre-warped pitch-locked slot media with beat-quantized pre-roll and preserved Beat-1 warp markers.'),
    ('set_audition_plan', 'set_audition', 'set', 'audition_plan', False, 'Extract transition audition windows from a build_manifest.json and emit a handoff batch manifest for Live exports or opt-in rough previews.'),
    ('set_audition_review', 'set_audition', 'set', 'audition_review', False, 'Run single-hash multi-cue physical transition diagnostics and optional branch diffs while keeping human verdicts strictly separate.'),
    ('set_render_audit', 'set_render_audit', 'set', 'render_audit', True, 'Run 5-axis post-render DJ set audit (half-beats, beat-1 claps, phrasing, weaves, mix levels) with rhythm-profile-aware grading and reviewable trim proposals.'),
    ('validate_als_integrity', 'thread', 'set', 'validate_als_integrity', True, 'Validate Live 12 .als XML structural integrity gates (non-leaf Value, unique IDs, Pointee headroom, media, overlaps & solo-body filter drift).'),
    ('verify_render_delivery', 'set_audition', 'set', 'verify_render_delivery', True, 'Verify delivery-grade rendered audio start-to-EOF for peak headroom, silence gaps, 32-bit 2 GiB FLAC safety, and optional CoreAudio tail-seek.'),
    ('audit_transition_structure', 'set_audition', 'set', 'audit_transition_structure', True, 'Preflight per-bar transition source energy for delayed incoming drops, outgoing late-overlap surges, and upper-register (>5 kHz) hat competition.'),
    ('measure_perceptual_slot_loudness', 'set_audition', 'set', 'measure_perceptual_slot_loudness', True, 'Measure K-weighted + stationary-bed perceptual slot loudness and <110 Hz excess-sub balance without mutating audio.'),
    ('audit_complex_set_execution', 'set_audition', 'set', 'audit_complex_set_execution', True, 'Audit multi-slice overlap chroma, 3rd/4th-deck slice consonance, cross-transition bridges, and deck playback speed lurches.'),
    ('check_seam_energy', 'set_delivery', 'set', 'check_seam_energy', True, 'Preflight source RMS energy across planned transition seams and aux weave host windows to catch quiet intros or breakdowns before rendering.'),
    ('set_export_deliverables', 'set_delivery', 'set', 'export_deliverables', False, 'Package post-render DJ set deliverables (.cue, _TRACKLIST.md, per-slot body RMS summary, and optional FLAC/320k MP3 encoding).'),
    ('stem_extract_eq', 'stem_isolation', 'audio', 'stem_extract_eq', False, 'Carve a clean stem via deterministic Mid/Side focus and Butterworth EQ with sealed acoustic receipts (zero-artifact default).'),
    ('stem_model_inspect', 'stem_isolation', 'audio', 'stem_model_inspect', True, 'Inspect a local SAM Audio, Stem Fission (facebook/stem-fission), or custom stem-separation runtime and checkpoint offline.'),
    ('stem_separate_sam', 'stem_isolation', 'audio', 'stem_separate_sam', False, 'Separate target and residual stems using Meta SAM Audio, Stem Fission, or a custom local adapter with reconstruction auditing.'),
    ('stem_separate_fission', 'stem_isolation', 'audio', 'stem_separate_fission', False, 'Separate multi-stem audio (vocals, drums, bass, other or dereverb) in a single pass using Meta Stem Fission offline with reconstruction auditing.'),
    ('stem_sculpt_windows', 'stem_isolation', 'audio', 'stem_sculpt_windows', False, 'Phase-exact, window-bounded stem sculpting: zero-phase sub-band subtraction with raised-cosine fades, optional compensatory gain and dub throws, leaving untouched regions byte-identical with a sealed continuity receipt.'),
    ('chalk_separate', 'chalk', 'chalk', 'chalk_separate', False, 'Separate multi-part audio into labeled stems via SAM Audio (peel/hybrid/parallel) or explicit opt-in deterministic HPSS+register with hallucination gating and AURAL stem manifests.'),
    ('chalk_transcribe', 'chalk', 'chalk', 'chalk_transcribe', False, 'Transcribe single-mix or multi-track audio into an immutable AURAL edition with raw note hypotheses, cross-stem bleed arbitration, tuning offset and quantized multi-staff draft notation.'),
    ('chalk_inspect', 'chalk', 'chalk', 'chalk_inspect', True, 'Read-only inspection of a Chalk transcription edition: parts, roles, clefs, tuning offset, bleed ledger, conflicts and quantization residuals.'),
    ('chalk_export', 'chalk', 'chalk', 'chalk_export', False, 'Export ensemble and individual parts from a Chalk transcription draft to SMF (incl. GM Ch.10 drums), ABC and MusicXML 4.0 with explicit hypothesis provenance.'),
    ('chalk_promote', 'chalk', 'chalk', 'chalk_promote', False, 'Promote an explicitly attributed Chalk transcription draft into an authored pocket.aural-score/v1 child edition and optional Pocket Core material bridge.'),
    ('audio_hypotheses', 'audio_hypotheses', 'audio', 'hypotheses', False, 'Retain exact local source frames and competing deterministic Peek evidence without transcription.'),
    ('audio_region_capture', 'audio_regions', 'audio', 'region_capture', False, 'Stream-verify a declared long PCM source and retain exact bounded crop bytes with original-frame mapping.'),
    ('audio_region_hypotheses', 'audio_region_analysis', 'audio', 'region_hypotheses', False, 'Compose explicit region capture and public analysis, retaining local evidence and exact original-frame mapping.'),
    ('audio_region_query', 'audio_region_analysis', 'audio', 'region_query', True, 'Read bounded local hypotheses and original-frame projections without reanalysis or an optional model runtime.'),
    ('audio_region_correct', 'audio_region_corrections', 'audio', 'region_correct', False, 'Compose attributed corrections in explicitly declared crop-local or original-recording coordinates, preserving raw evidence.'),
    ('audio_region_submit', 'audio_hypothesis_jobs', 'audio', 'region_submit', False, 'Establish durable worker ownership before long-source capture and run the same public mapped analysis.'),
    ('audio_model_inspect', 'audio_pulse_hypotheses', 'audio', 'model_inspect', False, 'Inspect an explicit optional local model runtime and checkpoint; optional bounded synthetic qualification, no downloads.'),
    ('audio_pulse_hypotheses', 'audio_pulse_hypotheses', 'audio', 'pulse_hypotheses', False, 'Retain uncertain learned pulses with exact source frames and explicit qualified local model provenance.'),
    ('audio_pulse_submit', 'audio_hypothesis_jobs', 'audio', 'pulse_submit', False, 'Submit the same optional learned-pulse primitive with inherited execution ownership and cooperative cancellation.'),
    ('audio_note_model_inspect', 'audio_note_hypotheses', 'audio', 'note_model_inspect', False, 'Inspect an explicit optional known-weight ONNX CPU runtime; bounded synthetic qualification, no downloads.'),
    ('audio_note_hypotheses', 'audio_note_hypotheses', 'audio', 'note_hypotheses', False, 'Retain uncertain note candidates with complete window tensors, source-frame envelopes and explicit model provenance.'),
    ('audio_note_submit', 'audio_note_jobs', 'audio', 'note_submit', False, 'Run the same optional note primitive with inherited execution ownership and revision-checked cancellation.'),
    ('audio_hypothesis_correct', 'audio_hypotheses', 'audio', 'correct', False, 'Attributed immutable corrections retaining original hypotheses and uncertainty.'),
    ('audio_hypothesis_query', 'audio_hypotheses', 'audio', 'query', True, 'Bounded revision-bound audio evidence, annotation and correction retrieval.'),
    ('audio_hypothesis_submit', 'audio_hypothesis_jobs', 'audio', 'submit', False, 'Snapshot local audio and submit the same primitive to an optional owned POSIX worker.'),
    ('job_status', 'audio_hypothesis_jobs', 'job', 'status', False, 'Inspect an analysis job and reconcile a released execution lease without retry.'),
    ('job_cancel', 'audio_hypothesis_jobs', 'job', 'cancel', False, 'Request cancellation at the next analysis boundary using an exact job revision.'),
    ('curve_transform', 'curves', 'expression', 'transform', False, 'File-only control curves; native execution separately gated.'),
    ('musical_time', 'time_maps', 'time', 'map', False, 'Exact declared step-tempo clocks, meter displays and independent local cycles.'),
    ('context_create', 'musical_context', 'context', 'create', False, 'Immutable musical context with explicit clocks, authored anchors and occurrence identities; no host required.'),
    ('context_query', 'musical_context', 'context', 'query', True, 'Bounded pages of an exact musical context revision.'),
    ('context_resolve', 'musical_context', 'context', 'resolve', True, 'Resolve an internal anchor or explicit position through a named occurrence; ambiguous mappings are refused.'),
    ('practice_render', 'practice_audio', 'practice', 'render', False, 'Exact original-rate PCM passages and repetitions from declared occurrences; no implicit DSP.'),
    ('practice_compare', 'practice_audio', 'practice', 'compare', False, 'Bind a baseline and alternatives to a question; measurements and listening remain separate.'),
    ('practice_feedback', 'practice_audio', 'practice', 'feedback', False, 'Attributed, exact-render and interval-bound feedback without inferred listening or preferences.'),
    ('practice_query', 'practice_audio', 'practice', 'query', True, 'Verify retained practice evidence and read bounded render, comparison or feedback records.'),
    ('interpretation_create', 'interpretations', 'interpretation', 'create', False, 'Retain source-bound candidate selections, authored claims or unresolved questions without changing analysis or clocks.'),
    ('interpretation_query', 'interpretations', 'interpretation', 'query', True, 'Revalidate exact evidence and original source coordinates for a musical interpretation.'),
    ('context_bind_interpretation', 'interpretations', 'context', 'bind_interpretation', False, 'Publish an immutable v2 context with a typed selection or exact point anchor; preserve v1 parents.'),
    ('context_edit', 'context_edits', 'context', 'edit', False, 'Apply explicit source slips, timeline shifts or anchor rebindings with locks and immutable preservation receipts.'),
    ('context_edit_query', 'context_edits', 'context', 'edit_query', True, 'Revalidate exact parent/child changes, protected fields and declared renderability without rendering audio.'),
    ('practice_compare_revisions', 'practice_comparisons', 'practice', 'compare_revisions', False, 'Compare immutable context edits with their exact baseline, verified edit ancestry and explicit output correspondence.'),
    ('practice_envelope', 'practice_envelopes', 'practice', 'envelope', False, 'Declared linear fade-out/in at exact occurrence joins; baseline and timing remain unchanged.'),
    ('practice_compare_processed', 'practice_envelopes', 'practice', 'compare_processed', False, 'Compare explicit join derivatives with their exact unchanged baseline; no inferred listening verdict.'),
    ('practice_feedback_query', 'practice_feedback_query', 'practice', 'feedback_query', True, 'Retrieve explicit attributed reports by exact render, interval, actor and decision, preserving contradictions.'),
    ('practice_preview', 'practice_previews', 'practice', 'preview', False, 'Declared original-rate PCM16 browser preview of an exact render; nearest-even rounding, no dither or other DSP, unrepresentable samples refused.'),
    ('workspace_ingest_scratch_wav', 'scratch_ingest', 'practice', 'ingest_scratch_wav', False, 'Validate and persist an in-memory WAV clip append-only into a workspace store, returning an identify_audio receipt without implicit DSP or overwrites.'),
    ('instrument_inspect', 'instruments.core', 'instrument', 'inspect', False, 'Bounded installation and attributed state inspection.'),
    ('instrument_parameters', 'instruments.core', 'instrument', 'parameter_read', True, 'Query captured exposed descriptors without loading a patch.'),
    ('preset_catalog', 'instruments.core', 'instrument', 'catalog', False, 'Hash and query opaque local presets without loading them.'),
    ('sound_plan', 'instruments.core', 'instrument', 'plan', False, 'Bounded sound alternatives requiring no MIDI or DAW.'),
    ('serum_inspect', 'instruments.serum', 'serum', 'inspect', False, 'Serum product/build/format inventory and attributed state; native verification remains separate.'),
    ('serum_presets', 'instruments.serum', 'serum', 'catalog', False, 'Opaque Serum catalog; extensions alone do not prove compatibility.'),
    ('serum_plan', 'instruments.serum', 'serum', 'plan', False, 'Serum-specific planning with unavailable routes declared.'),
    ('build_native_midi_device', 'native_midi', 'native', 'build_device', False, 'Build the separate read-only Max device without running a host.'),
    ('build_native_midi_writer', 'native_midi', 'native', 'build_writer_device', False, 'Build the separate guarded writer package; building does not authorize or execute edits.'),
    ('native_midi_read', 'native_midi', 'native', 'note_read', False, 'Bounded native notes with explicit target, retained evidence and optional saved binding.'),
    ('native_midi_status', 'native_midi', 'native', 'request_status', False, 'Inspect a native request journal without dispatching or implying current state.'),
    ('native_midi_write', 'native_midi', 'native', 'note_write', False, 'Insert up to three ordinary notes or change one proven note velocity in a supervised isolated stock fixture.'),
    ('candidate_prepare', 'native_candidates', 'candidate', 'prepare', False, 'Copy protected parent and dependencies into an isolated workspace.'),
    ('candidate_inspect', 'native_candidates', 'candidate', 'inspect', True, 'Inspect revision-bound workspace and source integrity.'),
    ('candidate_cancel', 'native_candidates', 'candidate', 'cancel', False, 'Cancel an isolated workspace without deleting its evidence.'),
    ('candidate_native_abandon', 'native_candidates', 'candidate', 'abandon_native', False, 'Permanently abandon an unknown native attempt after explicit supervised closure and fresh evidence.'),
    ('candidate_native_reconcile', 'native_candidates', 'candidate', 'reconcile_native', False, 'Reconcile a validated terminal with its exact pending workspace and release only its matching lease; never redispatch.'),
    ('candidate_seal', 'native_candidates', 'candidate', 'seal', False, 'Verify source preservation and attributed native save/reopen evidence.'),
    ('validate_candidate', 'native_candidates', 'candidate', 'validate', True, 'Recheck sealed v3 identities and preservation evidence.'),
    ('audition_plan', 'auditions', 'audition', 'plan', False, 'Bind candidates and an unchanged baseline to explicit render settings.'),
    ('attach_candidate_render', 'auditions', 'audition', 'attach_render', False, 'Verify decoded audio and bind attributed render evidence to a candidate.'),
    ('audition_feedback', 'auditions', 'audition', 'feedback', False, 'Record attributed, interval-scoped listening feedback separately from measurements.'),
    ('audition_feedback_query', 'feedback_query', 'audition', 'feedback_query', True, 'Retrieve explicitly supplied feedback with exact render, interval and actor identity; no preference inference.'),
    ('promote_candidate', 'auditions', 'candidate', 'promote', False, 'Copy an explicitly kept candidate and seal its collected dependency lineage.'),
    ('validate_candidate_promotion', 'auditions', 'candidate', 'validate_promotion', True, 'Recheck relocated v3 promotion bytes, dependencies and evidence.'),
)

_UNAVAILABLE = (
    ('native_midi_cancel', 'native', 'cancel_write', 'Prepared-only cancellation implemented in the adapter; actual native cancellation qualification pending'),
    ('instrument_parameter_set', 'instrument', 'parameter_write', 'E3 native parameter identity/write probe'),
    ('instrument_state_capture', 'instrument', 'state_capture', 'Qualified non-destructive native capture route'),
    ('instrument_state_restore', 'instrument', 'state_restore', 'E3/E6 exact state restore probe'),
    ('preset_load', 'instrument', 'preset_load', 'Licensed installation and E3/E6'),
    ('preset_save', 'instrument', 'preset_save', 'Licensed installation and E3/E6'),
    ('native_curve_read', 'native', 'curve_read', 'E4 native curve inspection probe'),
    ('native_curve_write', 'native', 'curve_write', 'E4 editable curve persistence and ownership'),
    ('gesture_capture_start', 'expression', 'capture_start', 'E4/E5 owned recording and clock calibration'),
    ('gesture_capture_stop', 'expression', 'capture_stop', 'E4/E5 owned recording and recovery'),
    ('native_save_checkpoint', 'native', 'save', 'Qualified automatic save/reopen route; supervised evidence supported'),
    ('native_render', 'native', 'render', 'Qualified automatic export route; supervised rendering supported'),
    ('candidate_apply', 'candidate', 'apply', 'Qualified individually callable native primitives'),
    ('audio_transcribe', 'audio', 'transcribe', 'General transcription and musician-owned E8 acceptance; narrow optional note hypotheses are separately callable'),
    ('performance_launch', 'performance', 'launch', 'E9 scheduling, takeover, panic and 30-minute soak'),
)

# These are semantic artifact families, distinct from the common handle envelope.
# An empty return list means the operation returns ordinary versioned data only.
_HANDLE_FAMILIES = {
    'aural_build': (('pocket.audio-note-hypotheses/v1',), ('pocket.aural/v1',)),
    'aural_inspect': ((), ()), 'aural_query': ((), ()), 'aural_detail': ((), ()),
    'aural_contrast': ((), ()), 'aural_render_audit': ((), ()), 'aural_validate': ((), ()),
    'aural_handoff': ((), ()), 'aural_handoff_batch': ((), ()), 'aural_live_read': ((), ()),
    'aural_live_seal': ((), ('pocket.aural/v1',)),
    'aural_score_attach': (('pocket.aural/v1', 'pocket.aural-score/v1'), ('pocket.aural/v1',)),
    'aural_score_export': (('pocket.aural/v1',), ()),
    'aural_passage_attach': (('pocket.aural/v1', 'pocket.aural-passages/v1'), ('pocket.aural/v1',)),
    'aural_passage_search': (('pocket.aural/v1',), ()),
    'aural_enrich': (('pocket.aural/v1',), ('pocket.aural/v1',)),
    'aural_tempo_summary': ((), ()),
    'aural_cue_candidates': ((), ()),
    'compute_beat_locked_warps': ((), ()),
    'compute_zero_phase_grid_lock': ((), ()),
    'aural_groove_feel': ((), ()),
    'analyze_groove_feel_and_brightness': ((), ()),
    'check_tempo_fold_sanity': ((), ()),
    'detect_tempo_fold_autocorr': ((), ()),
    'score_bar1_beat1_parity': ((), ()),
    'verify_kick_step0_lock': ((), ()),
    'scan_grid_phase_continuity': ((), ()),
    'resolve_cue_downbeat_zoom_out': ((), ()),
    'certify_recording_phrase_grid': ((), ()),
    'estimate_phase_histogram_bpm': ((), ()),
    'lock_kick_and_clap_grid': ((), ()),
    'compute_drift_tracked_warps': ((), ()),
    'aural_layer_audit': ((), ()),
    'analyze_grid_stability': ((), ()),
    'measure_overlap_flams': ((), ()),
    'aural_harmonic_compatibility': ((), ()),
    'recommend_harmonic_pitch_shift': ((), ()),
    'resolve_tonal_context_zoom_out': ((), ()),
    'aural_compare_editions': (('pocket.aural/v1',), ()),
    'aural_to_material': (('pocket.time-map/v1',), ('pocket.material/v1', 'pocket.time-map/v1', 'pocket.harmony-progression/v1', 'pocket.material-structure/v1')),
    'material_to_aural_score': (('pocket.material/v1', 'pocket.time-map/v1', 'pocket.harmony-progression/v1', 'pocket.material-structure/v1'), ()),
    'create_aural_record_bag': ([], ['pocket.record-bag-handle/v1']),
    'cluster_groove_chapters': ((), ()),
    'discover_external_tools': ((), ()),
    'audit_crate_candidates': ((), ()),
    'inspect_dsp_capabilities': ((), ()),
    'discover_dsp_adapters': ((), ()),
    'list_dsp_profiles': ((), ()),
    'resample_audio': ((), ()),
    'warp_audio': ((), ()),
    'quantized_pre_roll_beats': ((), ()),
    'build_preroll_warp_markers': ((), ()),
    'warp_slice_with_quantized_preroll': ((), ()),
    'set_build_als': ((), ('pocket.set-build/v1',)),
    'build_continuous_tempo_curve': ((), ()),
    'build_portal_speed_invariant_warps': ((), ()),
    'solve_all_overlap_phases': ((), ()),
    'verify_bar1_beat1_parity': ((), ()),
    'prepare_pitch_locked_slot_media': ((), ()),
    'set_audition_plan': ((), ('pocket.set-audition-plan/v1',)),
    'set_audition_review': ((), ('pocket.set-audition-review/v1',)),
    'set_render_audit': ((), ('pocket.set-render-audit/v1',)),
    'validate_als_integrity': ((), ()),
    'verify_render_delivery': ((), ()),
    'audit_transition_structure': ((), ()),
    'measure_perceptual_slot_loudness': ((), ()),
    'audit_complex_set_execution': ((), ()),
    'check_seam_energy': ((), ('pocket.seam-energy-check/v1',)),
    'set_export_deliverables': ((), ('pocket.set-deliverables/v1',)),
    'stem_extract_eq': ((), ('pocket.stem-extract/v1',)),
    'stem_model_inspect': ((), ()),
    'stem_separate_sam': ((), ('pocket.stem-separation/v1',)),
    'stem_separate_fission': ((), ('pocket.stem-fission/v1',)),
    'stem_sculpt_windows': ((), ('pocket.stem-sculpt/v1',)),
    'chalk_separate': ((), ('pocket.chalk-separation/v1', 'pocket.aural-stems/v1')),
    'chalk_transcribe': (('pocket.aural/v1',), ('pocket.chalk-transcription/v1',)),
    'chalk_inspect': (('pocket.aural/v1',), ()),
    'chalk_export': (('pocket.aural/v1',), ('pocket.chalk-export/v1',)),
    'chalk_promote': (('pocket.aural/v1',), ('pocket.aural-score/v1', 'pocket.material/v1', 'pocket.time-map/v1')),
    'sample_material_create': ([], ['pocket.sample-material/v1']),
    'sample_material_query': (['pocket.sample-material/v1'], []),
    'sample_material_transform': (['pocket.sample-material/v1'], ['pocket.sample-material/v1']),
    'sample_material_replace_pattern': (['pocket.sample-material/v1'], ['pocket.sample-material/v1']),
    'playable_export': (['pocket.sample-material/v1'], ['pocket.playable-package/v1']),
    'performance_import': ([], ['pocket.performance-take/v1', 'pocket.material/v1']),
    'performance_extract': (['pocket.performance-take/v1', 'pocket.sample-material/v1'],
                            ['pocket.performance-extraction/v1', 'pocket.material/v1', 'pocket.sample-material/v1']),
    'shuttle_build_bridge': ([], []),
    'shuttle_prepare': ([], []),
    'shuttle_observe': ([], []),
    'shuttle_options': ([], []),
    'shuttle_act': ([], []),
    'shuttle_request_status': ([], []),
    'request_status': ([], []),
    'material_import': ([], ['pocket.material/v1']),
    'material_query': (['pocket.material/v1'], []),
    'material_spell': (['pocket.material/v1'], ['pocket.material/v1']),
    'material_sequence': (['pocket.material/v1'], ['pocket.material/v1', 'pocket.material-sequence/v1']),
    'material_structure': (['pocket.material/v1', 'pocket.material-structure/v1'], ['pocket.material-structure/v1']),
    'harmony_progression_create': (['pocket.time-map/v1', 'pocket.material/v1', 'pocket.material-structure/v1'], ['pocket.harmony-progression/v1']),
    'harmony_progression_edit': (['pocket.harmony-progression/v1'], ['pocket.harmony-progression/v1']),
    'harmony_progression_query': (['pocket.harmony-progression/v1'], []),
    'harmony_progression_diff': (['pocket.harmony-progression/v1'], []),
    'harmony_voicing_propose': (['pocket.harmony-progression/v1', 'pocket.material/v1'], ['pocket.harmony-voicing-proposals/v1', 'pocket.material/v1']),
    'midi_analyze': (['pocket.material/v1', 'pocket.harmony-progression/v1'], []),
    'midi_generate': ([], ['pocket.material/v1']),
    'midi_develop': (['pocket.material/v1'], ['pocket.material/v1', 'pocket.motif-development/v1']),
    'midi_arrangement_develop': (['pocket.material-structure/v1'],
                               ['pocket.material/v1', 'pocket.material-structure/v1', 'pocket.arrangement-development/v1']),
    'midi_arrangement_query': (['pocket.arrangement-development/v1'], ['pocket.arrangement-development/v1']),
    'midi_timing_alternatives': (['pocket.material/v1', 'pocket.audio-region-hypotheses/v1', 'pocket.time-map/v1'],
                               ['pocket.midi-timing-alternatives/v1', 'pocket.material/v1']),
    'midi_timing_query': (['pocket.midi-timing-alternatives/v1'],
                          ['pocket.midi-timing-alternatives/v1', 'pocket.material/v1', 'pocket.edit/v1']),
    'midi_lifecycle': (['pocket.material/v1'], ['pocket.midi-lifecycle/v1']),
    'midi_transform': (['pocket.material/v1', 'pocket.harmony-progression/v1'], ['pocket.material/v1', 'pocket.edit/v1']),
    'midi_reference_render': (['pocket.material/v1', 'pocket.time-map/v1', 'pocket.audio-region-capture/v1', 'pocket.practice-render/v1'], ['pocket.midi-reference-render/v1', 'pocket.render-audio/v1']),
    'midi_reference_compare': (['pocket.midi-reference-render/v1'], ['pocket.midi-reference-comparison/v1']),
    'midi_export': (['pocket.material/v1', 'pocket.curve/v1', 'pocket.midi-expression-plan/v1'],
                    ['pocket.smf-derivative/v1', 'pocket.midi-export/v1', 'pocket.material/v1']),
    'midi_expression_plan': (['pocket.material/v1', 'pocket.midi-lifecycle/v1'], ['pocket.midi-expression-plan/v1']),
    'audio_hypotheses': ([], ['pocket.audio-hypotheses/v1']),
    'audio_region_capture': ([], ['pocket.audio-region-capture/v1']),
    'audio_region_hypotheses': (['pocket.audio-region-capture/v1', 'pocket.audio-model/v1', 'pocket.audio-note-model/v1'], ['pocket.audio-region-hypotheses/v1']),
    'audio_region_query': (['pocket.audio-region-hypotheses/v1'],
                           ['pocket.audio-region-hypotheses/v1', 'pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'audio_region_correct': (['pocket.audio-region-hypotheses/v1'],
                             ['pocket.audio-region-hypotheses/v1', 'pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'audio_region_submit': (['pocket.audio-region-capture/v1', 'pocket.audio-model/v1', 'pocket.audio-note-model/v1'], ['pocket.audio-region-capture/v1']),
    'audio_model_inspect': ([], ['pocket.audio-model/v1']),
    'audio_pulse_hypotheses': (['pocket.audio-model/v1'], ['pocket.audio-model-hypotheses/v1']),
    'audio_pulse_submit': (['pocket.audio-model/v1'], ['pocket.audio-source-bytes/v1']),
    'audio_note_model_inspect': ([], ['pocket.audio-note-model/v1']),
    'audio_note_hypotheses': (['pocket.audio-note-model/v1'], ['pocket.audio-note-hypotheses/v1']),
    'audio_note_submit': (['pocket.audio-note-model/v1'], ['pocket.audio-source-bytes/v1']),
    'audio_hypothesis_correct': (['pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1'],
                               ['pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'audio_hypothesis_query': (['pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1'],
                             ['pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'audio_hypothesis_submit': ([], ['pocket.audio-source-bytes/v1']),
    'job_status': ([], ['pocket.audio-source-bytes/v1', 'pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1',
                       'pocket.audio-region-capture/v1', 'pocket.audio-region-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'job_cancel': ([], ['pocket.audio-source-bytes/v1', 'pocket.audio-hypotheses/v1', 'pocket.audio-model-hypotheses/v1',
                       'pocket.audio-region-capture/v1', 'pocket.audio-region-hypotheses/v1', 'pocket.audio-note-hypotheses/v1']),
    'curve_transform': (['pocket.curve/v1', 'pocket.context/v1'], ['pocket.curve/v1', 'pocket.curve-edit/v1']),
    'musical_time': (['pocket.time-map/v1'], ['pocket.time-map/v1']),
    'context_create': (['pocket.musical-context/v1', 'pocket.audio-region-capture/v1', 'pocket.time-map/v1', 'pocket.material/v1'], ['pocket.musical-context/v1']),
    'context_query': (['pocket.musical-context/v1', 'pocket.musical-context/v2'], ['pocket.musical-context/v1', 'pocket.musical-context/v2']),
    'context_resolve': (['pocket.musical-context/v1', 'pocket.musical-context/v2'], ['pocket.musical-context/v1', 'pocket.musical-context/v2']),
    'practice_render': (['pocket.musical-context/v1', 'pocket.musical-context/v2'], ['pocket.practice-render/v1', 'pocket.render-audio/v1']),
    'practice_compare': (['pocket.practice-render/v1'], ['pocket.practice-comparison/v1']),
    'practice_envelope': (['pocket.practice-render/v1'], ['pocket.practice-envelope/v1', 'pocket.render-audio/v1']),
    'practice_compare_processed': (['pocket.practice-render/v1', 'pocket.practice-envelope/v1'], ['pocket.practice-processed-comparison/v1']),
    'practice_feedback': (['pocket.practice-processed-comparison/v1', 'pocket.practice-envelope/v1', 'pocket.practice-comparison/v1', 'pocket.practice-revision-comparison/v1', 'pocket.midi-reference-comparison/v1', 'pocket.practice-render/v1', 'pocket.midi-reference-render/v1', 'pocket.practice-preview/v1'], ['pocket.practice-feedback/v1', 'pocket.practice-feedback/v2']),
    'practice_query': (['pocket.practice-envelope/v1', 'pocket.practice-processed-comparison/v1', 'pocket.practice-render/v1', 'pocket.midi-reference-render/v1', 'pocket.practice-comparison/v1', 'pocket.practice-revision-comparison/v1', 'pocket.midi-reference-comparison/v1', 'pocket.practice-feedback/v1', 'pocket.practice-preview/v1', 'pocket.practice-feedback/v2'],
                       ['pocket.practice-envelope/v1', 'pocket.practice-processed-comparison/v1', 'pocket.practice-render/v1', 'pocket.midi-reference-render/v1', 'pocket.practice-comparison/v1', 'pocket.practice-revision-comparison/v1', 'pocket.midi-reference-comparison/v1', 'pocket.practice-feedback/v1', 'pocket.practice-preview/v1', 'pocket.practice-feedback/v2']),
    'practice_preview': (['pocket.practice-render/v1', 'pocket.practice-envelope/v1', 'pocket.midi-reference-render/v1'], ['pocket.practice-preview/v1', 'pocket.practice-preview-audio/v1']),
    'workspace_ingest_scratch_wav': ([], ['pocket.scratch-audio-ingest/v1', 'pocket.audio-source-bytes/v1']),
    'interpretation_create': (['pocket.musical-context/v1', 'pocket.musical-context/v2', 'pocket.audio-region-hypotheses/v1'], ['pocket.interpretation/v1']),
    'interpretation_query': (['pocket.interpretation/v1'], ['pocket.interpretation/v1']),
    'context_bind_interpretation': (['pocket.musical-context/v1', 'pocket.musical-context/v2', 'pocket.interpretation/v1'], ['pocket.musical-context/v2']),
    'context_edit': (['pocket.musical-context/v1', 'pocket.musical-context/v2', 'pocket.interpretation/v1'], ['pocket.musical-context/v1', 'pocket.musical-context/v2', 'pocket.context-edit/v1']),
    'context_edit_query': (['pocket.context-edit/v1'], ['pocket.context-edit/v1']),
    'practice_compare_revisions': (['pocket.practice-render/v1', 'pocket.context-edit/v1'], ['pocket.practice-revision-comparison/v1']),
    'practice_feedback_query': (['pocket.practice-feedback/v1', 'pocket.practice-render/v1', 'pocket.practice-envelope/v1', 'pocket.practice-feedback/v2'], ['pocket.practice-envelope/v1', 'pocket.practice-processed-comparison/v1', 'pocket.practice-feedback/v1', 'pocket.practice-render/v1', 'pocket.practice-comparison/v1', 'pocket.practice-revision-comparison/v1', 'pocket.practice-feedback/v2', 'pocket.practice-preview/v1']),
    'instrument_inspect': ([], ['pocket.instrument-state/v1', 'pocket.instrument-inventory/v1', 'pocket.environment/v1']),
    'instrument_parameters': (['pocket.instrument-state/v1'], ['pocket.instrument-state/v1']),
    'preset_catalog': (['pocket.preset-catalog/v1'], ['pocket.preset-catalog/v1']),
    'sound_plan': (['pocket.instrument-state/v1', 'pocket.material/v1', 'pocket.context/v1'], ['pocket.sound-plan/v1']),
    'serum_inspect': ([], ['pocket.instrument-state/v1', 'pocket.instrument-inventory/v1', 'pocket.environment/v1']),
    'serum_presets': (['pocket.preset-catalog/v1'], ['pocket.preset-catalog/v1']),
    'serum_plan': (['pocket.instrument-state/v1', 'pocket.material/v1', 'pocket.context/v1'], ['pocket.sound-plan/v1']),
    'build_native_midi_device': ([], ['pocket.native-midi-device/v1']),
    'build_native_midi_writer': ([], ['pocket.native-midi-device/v1']),
    'native_midi_read': (['pocket.native-midi-observation/v1'], ['pocket.native-midi-observation/v1']),
    'native_midi_status': ([], ['pocket.native-midi-bridge-journal/v1', 'pocket.native-midi-write-journal/v1',
                               'pocket.native-midi-terminal/v1']),
    'native_midi_write': (['pocket.native-midi-device/v1', 'pocket.native-midi-observation/v1',
                           'pocket.native-midi-terminal/v1'],
                          ['pocket.native-midi-terminal/v1', 'pocket.native-midi-observation/v1',
                           'pocket.native-midi-write-journal/v1', 'pocket.native-pending/v1']),
    'candidate_prepare': (['pocket.material/v1'], ['pocket.candidate-preparation/v1', 'pocket.saved-set/v1']),
    'candidate_inspect': ([], ['pocket.candidate-preparation/v1', 'pocket.native-pending/v1',
                              'pocket.native-trial/v3', 'pocket.native-midi-terminal/v1',
                              'pocket.native-abandonment/v1']),
    'candidate_cancel': ([], ['pocket.candidate-preparation/v1']),
    'candidate_native_abandon': (['pocket.native-pending/v1', 'pocket.native-midi-observation/v1'],
                                 ['pocket.native-abandonment/v1', 'pocket.native-pending/v1']),
    'candidate_native_reconcile': (['pocket.native-midi-terminal/v1'],
                                   ['pocket.native-midi-terminal/v1', 'pocket.native-pending/v1']),
    'candidate_seal': (['pocket.instrument-state/v1', 'pocket.material/v1', 'pocket.native-midi-observation/v1'],
                       ['pocket.native-trial/v3', 'pocket.saved-set/v1', 'pocket.candidate-material-amendment/v1']),
    'validate_candidate': (['pocket.native-trial/v3'], ['pocket.native-trial/v3', 'pocket.saved-set/v1']),
    'audition_plan': (['pocket.native-trial/v3'], ['pocket.audition-plan/v1']),
    'attach_candidate_render': (['pocket.native-trial/v3', 'pocket.audition-plan/v1'],
                                ['pocket.render-attachment/v3', 'pocket.render-audio/v1']),
    'audition_feedback': (['pocket.render-attachment/v3'], ['pocket.audition-feedback/v1']),
    'audition_feedback_query': (['pocket.audition-feedback/v1'], ['pocket.audition-feedback/v1', 'pocket.native-trial/v3', 'pocket.render-attachment/v3']),
    'promote_candidate': (['pocket.native-trial/v3', 'pocket.render-attachment/v3', 'pocket.audition-feedback/v1'],
                          ['pocket.promotion/v2']),
    'validate_candidate_promotion': ([], []),
}


def capabilities_list(domain: str | None = None, operation: str | None = None,
                      host_profile: dict | None = None, limit: int = 12,
                      cursor: str | None = None) -> dict:
    """Discover callable tools and explicit closed gates without starting a host.

    Host profiles are supplied context, never authority to enable an unverified
    native route. Availability of file tools is independent of Live or Serum.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise PocketError('limit must be 1–50')
    if any(x is not None and (not isinstance(x, str) or len(x) > 80) for x in (domain, operation)):
        raise PocketError('Filters must be bounded strings')
    if host_profile is not None and not isinstance(host_profile, dict):
        raise PocketError('host_profile must be a profile record')
    mido = importlib.util.find_spec('mido') is not None
    rows = []
    for name, module, area, op, read_only, summary in PUBLIC_CAPABILITIES:
        status = 'available'
        prerequisites = []
        profile = None
        side_effects = [] if read_only else ['new_local_artifacts']
        if module == 'sample_material':
            profile = 'source-bound-sample-triggers/v1'
            prerequisites = ['Exact local PCM WAV bytes/frame zones and declared key bindings; trigger keys do not declare musical pitch']
            if name == 'playable_export':
                prerequisites += ['Manual Drum Rack/Simpler setup and separate installed-host qualification; export does not load or play Live']
        if module == 'performance':
            profile = 'declared-midi-take/v1'
            prerequisites = ['Supplied exact MIDI bytes, attributed evidence kind and explicit clip clock/coverage; no realtime recorder or gesture-history inference']
        if name in ('playable_export', 'performance_import', 'performance_extract') and not mido:
            status = 'unsupported'
            prerequisites += ['Install the optional Pocket midi extra for SMF file I/O']
        if module in ('musical_context', 'practice_audio'):
            profile = 'authored-occurrences-exact-step/v1' if module == 'musical_context' else 'exact-pcm-occurrences/v1'
            prerequisites = ['Verified retained source regions and explicit authored coordinates; no model, instrument or DAW']
        if name == 'practice_feedback':
            profile = None
            prerequisites = ['Verified retained practice artifacts; accepts exact-pcm-occurrences/v1 and linear-loop-join-envelope/v1; no model, instrument or DAW',
                             'Optional declared browser-pcm16-original-rate/v1 preview of the selected render records the reviewed preview and interval as practice-feedback/v2']
        if name == 'practice_query':
            profile = None
            prerequisites = ['Verified retained practice artifacts; accepts exact-pcm-occurrences/v1, linear-loop-join-envelope/v1 and browser-pcm16-original-rate/v1 previews; no model, instrument or DAW']
        if module == 'practice_previews':
            profile = 'browser-pcm16-original-rate/v1'
            prerequisites = ['Exact verified render or join-envelope parent at 8000/11025/16000/22050/24000/32000/44100/48000/88200/96000 Hz, mono/stereo; every sample must round into PCM16 without clamping',
                             'Verified bytes are the encoded player input; browser/device output and human listening are not established']
        if module == 'practice_envelopes':
            profile = 'linear-loop-join-envelope/v1'
            prerequisites = ['Exact PCM parent, explicit occurrence-join frames and nonoverlapping linear envelopes; original signal warnings retained']
        if module == 'practice_feedback_query':
            profile = 'practice-feedback-query-v1'
            prerequisites = ['Explicit verified report handles; interval filters require an exact render handle; no preference inference']
        if module == 'practice_comparisons':
            profile = 'explicit-edit-correspondence/v1'
            prerequisites = ['Unchanged baseline, exact edit lineage, full occurrence output pairs and explicit duration policy; no automatic alignment']
        if module == 'context_edits':
            profile = 'literal-context-edits/v1'
            prerequisites = ['Exact immutable parent and explicitly named linked occurrences or anchors; locked fields preserved; renderability reported separately']
        if module == 'interpretations':
            profile = 'source-bound-interpretations/v1'
            prerequisites = ['Exact context source clock and retained candidate revision, or explicitly authored/unresolved claim; no implicit tempo or meter edit']
        if module == 'shuttle':
            profile = 'serato-5-extended-1470x956/v1'
            prerequisites = ['Explicit local bridge setup, FLX4, Serato 5.0.0 Extended 1470x956; source/display/master checks; no beat-accurate scheduler or listening verdict']
            if name == 'shuttle_build_bridge':
                prerequisites = ['macOS with Swift compiler (swiftc) and ffmpeg on PATH; new output directory; building starts no host or capture and requires no connected controller']
                if sys.platform != 'darwin':
                    status = 'unsupported'
                elif not shutil.which('swiftc') or not shutil.which('ffmpeg'):
                    status = 'requires_optional_setup'
            else:
                status = 'requires_native_setup'
            if name == 'shuttle_act':
                side_effects += ['native_serato_controls', 'session_revision', 'track_gain_metadata']
        if name == 'midi_timing_query':
            side_effects = ['temporary_local_proof_replay; caller_store_unchanged']
        if name in ('audio_region_hypotheses', 'audio_region_submit'):
            side_effects += ['conditional_owned_local_model_process']
        if name in ('audio_model_inspect', 'audio_pulse_hypotheses', 'audio_pulse_submit'):
            prerequisites = ['Explicit local executable/checkpoint SHA256 declarations; optional BeatThis CPU runtime; no downloads or DAW']
            if name != 'audio_model_inspect':
                status = 'requires_optional_setup'
                profile = 'beat_this_cpu_v1/synthetic_cpu_v1'
                prerequisites += ['Validated synthetic qualification and 2–20 second mono/stereo PCM16 WAV crop at 8000/44100/48000 Hz; accuracy unestablished']
            side_effects += ['owned_local_model_process']
        if name in ('audio_note_model_inspect', 'audio_note_hypotheses', 'audio_note_submit'):
            status = 'requires_optional_setup'
            profile = 'basic_pitch_onnx_cpu_v1/synthetic_onnx_cpu_v1'
            prerequisites = ['Explicit local executable/known ONNX checkpoint SHA256 and isolated ONNX CPU/soxr runtime; no downloads or DAW',
                             'Two-case silence/tone synthetic check covers finite/repeatable execution, not musical accuracy or E8 acceptance']
            if name != 'audio_note_model_inspect':
                prerequisites += ['Qualified inspected model or explicit inline qualification; 2–20 second mono/stereo PCM16 or IEEE FLOAT32 WAV at 22050/44100/48000 Hz']
            side_effects += ['owned_local_model_process']
        if name in ('audio_hypothesis_submit', 'audio_pulse_submit', 'audio_note_submit', 'audio_region_submit', 'job_status', 'job_cancel'):
            if name not in ('audio_pulse_submit', 'audio_note_submit'):
                prerequisites = ['POSIX OS execution leases; local Python audio environment; retained status needs no model or DAW']
            else:
                prerequisites += ['POSIX OS execution leases']
            if os.name != 'posix':
                status = 'unsupported'
            side_effects += ['local_job_journal']
            if name in ('audio_hypothesis_submit', 'audio_pulse_submit', 'audio_note_submit', 'audio_region_submit'):
                side_effects += ['owned_local_background_process']
        if name == 'native_midi_read':
            status = 'requires_native_setup'
            prerequisites = ['Loaded Pocket Native MIDI Max device for fresh observations; retained artifact queries need no host']
        if name == 'candidate_native_abandon':
            prerequisites = ['Explicit closure of the old native session, unchanged quarantined files and a fresh observation of a different stopped project']
            side_effects += ['permanent_workspace_abandonment', 'matching_host_lease_release']
        if name == 'candidate_native_reconcile':
            prerequisites = ['Validated terminal for the exact pending workspace; unknown outcomes cannot be reconciled as success']
            side_effects += ['workspace_revision_update', 'matching_host_lease_release']
        if name == 'native_midi_write':
            status = 'requires_native_setup'
            profile = 'live-12.4.5-supervised-ordinary-notes/v1'
            prerequisites = ['Exact bundled writer package, isolated prepared workspace, bound native observation, stopped 120 BPM/4/4 stock Operator fixture and explicit session supervision']
            side_effects += ['native_owned_clip_notes', 'workspace_revision_update', 'durable_host_lease']
        if name == 'stem_extract_eq':
            profile = 'deterministic-eq-ms-stem-carving/v1'
            prerequisites = ['Local source audio file and fresh output_path; deterministic Mid/Side and Butterworth EQ carving with optional AURAL or direct-PCM transient snap']
        if name == 'stem_sculpt_windows':
            profile = 'zero-phase-band-subtract-raised-cosine/v1'
            prerequisites = ['Local source mix and same-length stem audio files (same sample rate, no resampling) and a fresh output_path; deterministic DSP, no models or network']
        if name in ('stem_model_inspect', 'stem_separate_sam', 'stem_separate_fission'):
            profile = (
                'stem_fission_v1/custom_subprocess_v1'
                if name == 'stem_separate_fission'
                else 'sam_audio_v1/stem_fission_v1/custom_subprocess_v1'
            )
            if name == 'stem_model_inspect':
                prerequisites = ['Explicit local Python executable and checkpoint path (sam_audio_v1 and stem_fission_v1 run isolated preflight probes; custom_subprocess_v1 requires custom_runner_path); offline only, no downloads or DAW']
            elif name == 'stem_separate_fission':
                prerequisites = ['Explicit isolated Python executable with stem-fission/PyTorch, offline weights_dir checkpoint path/SHA-256, fresh output_dir and source audio; isolated preflight returns structured refusal when unavailable']
            else:
                prerequisites = ['Explicit local Python executable, checkpoint path/SHA-256, fresh output_dir and source audio; isolated Metal/MLX preflight returns structured refusal on crash; optional trim_and_polish keeps raw stems untouched']
            side_effects += ['owned_local_model_process']
        if name == 'set_build_als':
            profile = 'route-a-declarative-als-set/v1'
            prerequisites = ['Existing template .als with Deck A (with template AudioClip) and Deck B AudioTracks, local audio sources, and fresh output_dir; runs offline Thread validation without overwriting']
        elif name in ('build_continuous_tempo_curve', 'solve_all_overlap_phases', 'verify_bar1_beat1_parity', 'prepare_pitch_locked_slot_media'):
            profile = 'route-a-declarative-als-set/v1'
            prerequisites = (
                ['Slot timing declarations, local source audio, and fresh output_dir; pre-warps with integer-bar pre-roll preserving Beat-1 warp markers']
                if name == 'prepare_pitch_locked_slot_media'
                else ['Declared slot specs or local audio sources; pure offline set-builder diagnostics without modifying templates or media']
            )
        if name == 'create_aural_record_bag':
            profile = 'aural-enriched-record-bag/v1'
            prerequisites = ['Tracks with optional verified local audio and .aural editions plus fresh output_dir; AURAL properties remain measurements separate from listening verdicts']
        if name == 'cluster_groove_chapters':
            profile = 'whisker-groove-chapters/v1'
            prerequisites = ['Prepared track records with attributed profiles (four_on_floor_score, triplet_ratio, brightness_db); deterministic offline grouping preserving baseline order']
        if name == 'discover_external_tools':
            profile = 'local-tool-discovery/v1'
            prerequisites = ['Scans PATH and standard macOS/Linux bin directories for yt-dlp, ffmpeg, ffprobe, and deno without executing subprocesses']
        if name == 'audit_crate_candidates':
            profile = 'local-crate-hygiene/v1'
            prerequisites = ['Local audio files or directories; read-only junk-title, duration, unreadable-stream, and byte-SHA duplicate audit']
        if module == 'dsp_adapters':
            profile = 'versioned-offline-dsp-adapters/v1'
            prerequisites = (
                ['Local audio file and fresh output_path; ffmpeg (libsoxr/librubberband) or pure-NumPy catmull_rom_cubic/v1; never overwrites input']
                if name in ('resample_audio', 'warp_audio', 'warp_slice_with_quantized_preroll')
                else ['Inspects local ffmpeg/ffprobe/rubberband, optional pocket-music[dsp] pedalboard, or computes pure-NumPy/integer-bar pre-roll markers offline']
            )
        if name == 'set_audition_plan':
            profile = 'pocket.set-build/v1'
            prerequisites = ['Existing build_manifest.json (pocket.set-build/v1) and fresh output_dir; bind Live master/deck renders or opt into render_rough_preview (preview_only_not_live_dsp)']
        if name == 'set_audition_review':
            profile = 'pocket.set-audition-plan/v1'
            prerequisites = ['Existing audition_plan.json (pocket.set-audition-plan/v1) with bound renders, master_only render, or rough preview and fresh output_dir; physical diagnostics never certify musical quality']
        if name == 'set_render_audit':
            profile = 'five-axis-set-render-audit/v1'
            prerequisites = ['Existing build_dir (build_manifest.json), audition_dir (audition_plan.json), and rendered full_set_render.wav; read-only physical audit and reviewable trim proposals (optional fresh json_out_path never overwrites)']
        if name == 'validate_als_integrity':
            profile = 'live-12-als-integrity/v1'
            prerequisites = ['Existing saved Ableton Live .als file; read-only verification of Gates 1-4 (XML containers, unique list IDs, Pointee headroom, media & overlaps)']
        if name == 'verify_render_delivery':
            profile = 'delivery-render-verification/v1'
            prerequisites = ['Existing rendered audio file (WAV/FLAC/MP3); read-only full-PCM peak, silence, 32-bit 2 GiB FLAC safety, and optional CoreAudio tail-seek checks']
        if name == 'audit_transition_structure':
            profile = 'transition-structure-preflight/v1'
            prerequisites = ['Consecutive slot specs pointing to local audio files; read-only per-bar ALL/SUB/HI preflight for delayed drops, outgoing surges, and upper-register hat clashes']
        if name == 'measure_perceptual_slot_loudness':
            profile = 'perceptual-slot-loudness/v1'
            prerequisites = ['Slot specs pointing to local audio files; read-only K-weighted + stationary-bed loudness and <110 Hz sub-to-mid balance measurement']
        if name == 'audit_complex_set_execution':
            profile = 'complex-set-execution-audit/v1'
            prerequisites = ['Existing build_manifest.json and referenced audio files; optional rendered WAV for post-swap sub checks; read-only multi-slice chroma and deck-speed audit']
        if name == 'build_portal_speed_invariant_warps':
            profile = 'portal-speed-invariant-warps/v1'
            prerequisites = ['Declared source timing, native_bpm, pivot_rel_beat, bpm_pre, and bpm_post; pure coordinate calculation']
        if name == 'check_seam_energy':
            profile = 'seam-energy-preflight/v1'
            prerequisites = ['Slot and optional aux_clips specs pointing to local audio files; read-only RMS check before rendering']
        if name == 'set_export_deliverables':
            profile = 'set-deliverables-packaging/v1'
            prerequisites = ['Existing build_manifest.json, audition_plan.json, rendered full_set_render.wav, and output_dir; optional ffmpeg for FLAC/MP3']
        if name == 'aural_build':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Local audio source and fresh output_path; optional Peek JSONs, annotations, or pocket.audio-note-hypotheses/v1 handle; no downloads or DAW']
        elif name in ('aural_inspect', 'aural_query', 'aural_detail', 'aural_contrast', 'aural_render_audit', 'aural_validate'):
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing portable AURAL SQLite edition (.aural); read-only inspection without audio mutation']
        elif name in ('aural_handoff', 'aural_handoff_batch'):
            profile = 'aural-handoff-alignment/v1'
            prerequisites = ['Aligned local master and deck WAV prints with explicit origin_frame/clock_id; aural_handoff_batch requires pocket.aural-handoff-manifest/v1; measurements remain separate from listening verdicts']
        elif name == 'aural_live_read':
            profile = 'aural-live-capture/v1'
            prerequisites = ['Existing AURAL live capture journal; read-only tail on provisional capture clock']
        elif name == 'aural_live_seal':
            profile = 'aural-live-capture/v1'
            prerequisites = ['Finished AURAL live journal containing captured PCM and fresh output_path; gapped streams require source_path covering the full clock']
        elif name in ('aural_score_attach', 'aural_score_export'):
            profile = 'pocket.aural-score/v1'
            prerequisites = (
                ['Existing AURAL edition, pocket.aural-score/v1 JSON matching source SHA-256, and fresh output_path']
                if name == 'aural_score_attach'
                else ['Existing scored AURAL edition and fresh output_dir; optional Pocket midi extra required for SMF export']
            )
        elif name == 'aural_passage_attach':
            profile = 'pocket.aural-passages/v1'
            prerequisites = ['Existing AURAL edition, pocket.aural-passages/v1 JSON matching source SHA-256, and fresh output_path']
        elif name == 'aural_passage_search':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing AURAL edition with passage/annotation/feedback records; read-only text query']
        elif name == 'aural_enrich':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing AURAL edition, matching source audio_path, fresh output_path, and at least one of analyze_master, stems_path, or annotations_path']
        elif name == 'aural_tempo_summary':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing AURAL edition with rhythm.tempo/rhythm.drum_grid evidence; surfaces recommended_bpm and keeps counting families separate']
        elif name == 'aural_cue_candidates':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing AURAL edition or local audio file; ranks evolving cue windows without authorizing automatic edits']
        elif name in ('compute_beat_locked_warps', 'compute_zero_phase_grid_lock'):
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Existing AURAL edition (compute_beat_locked_warps) or local audio with nominal_bpm; read-only warp/phase measurement']
        elif name in ('aural_groove_feel', 'analyze_groove_feel_and_brightness', 'check_tempo_fold_sanity',
                      'detect_tempo_fold_autocorr', 'score_bar1_beat1_parity', 'verify_kick_step0_lock',
                      'estimate_phase_histogram_bpm', 'lock_kick_and_clap_grid', 'compute_drift_tracked_warps'):
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Local audio or AURAL edition; pure read-only groove-feel, tempo-fold, Bar-1 Beat-1 parity, or drift-warp measurement']
        elif name in ('scan_grid_phase_continuity', 'resolve_cue_downbeat_zoom_out', 'certify_recording_phrase_grid'):
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Local audio file; read-only segmented phase continuity, cue downbeat zoom-out, or multi-meter phrase-grid hypothesis certification without mutating audio']
        elif name == 'resolve_tonal_context_zoom_out':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Local audio file; read-only local vs zoomed-out tonal context, diatonic candidate intersection, and modulation hypothesis resolution without mutating audio']
        elif name == 'aural_layer_audit':
            profile = 'aural-handoff-alignment/v1'
            prerequisites = ['Matching-sample-rate local host and layer audio files; measures phase lock, chroma clash, mid crowding and sub floor without audio edits']
        elif name in ('analyze_grid_stability', 'measure_overlap_flams'):
            profile = 'aural-handoff-alignment/v1'
            prerequisites = ['Local audio files with declared timing/slot specs; genre-agnostic read-only rhythmic stability, Beat-1/Beat-3 swap, and mid-range snare collision diagnostics']
        elif name == 'aural_harmonic_compatibility':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Two existing AURAL editions with harmony.chroma profiles; computes pitch-class relation hypotheses without key-label lock-in']
        elif name == 'recommend_harmonic_pitch_shift':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Host and layer 12-bin chroma profiles; ranks integer semitone shifts with small-shift naturalness bias without mutating audio']
        elif name == 'aural_compare_editions':
            profile = 'portable-aural-sqlite/v1'
            prerequisites = ['Two sibling AURAL editions sharing source geometry/time basis; optional hashed melody handle/edition; bare melody_audio_path refused']
        elif name == 'aural_to_material':
            profile = 'aural-core-bridge/v1'
            prerequisites = ['Existing AURAL edition with embedded score or musical layers and store_root; projects immutable Core artifacts without editing audio']
        elif name == 'material_to_aural_score':
            profile = 'aural-core-bridge/v1'
            prerequisites = ['Unscored AURAL edition, store_root, pocket.material/v1 and pocket.time-map/v1 handles, optional pocket.harmony-progression/v1, and fresh output_path']
        if module in ('harmony_progression', 'harmony_voicing'):
            profile = 'rational-harmony-progression/v1' if module == 'harmony_progression' else 'constraint-driven-voicing-proposals/v1'
            prerequisites = (
                ['Existing pocket.harmony-progression/v1 handles in store_root; read-only query/diff']
                if read_only
                else ['Valid arrangement_qn clock/time_map or pocket.harmony-progression/v1 parent, explicit rational spans/profiles, and attribution; voicing retains unchanged no_addition']
            )
        if name == 'material_spell':
            profile = 'symbolic-enharmonic-spelling/v1'
            prerequisites = ['Existing pocket.material/v1 handle or record, valid note_id/written_pitch spellings matching each MIDI pitch, and attribution']
        if module == 'midi_reference_render':
            profile = 'deterministic-reference-synth/v1'
            prerequisites = (
                ['Existing pocket.material/v1 and pocket.time-map/v1 handles at 22050/44100/48000 Hz; reference-timbre float64 WAV without clipping, never production audio']
                if name == 'midi_reference_render'
                else ['Baseline and 1..6 candidate pocket.midi-reference-render/v1 handles, question, and attribution; measurements and listening remain separate']
            )
        if name in ('midi_export', 'aural_score_export') and not mido:
            status, prerequisites = 'unsupported', ['Install the optional Pocket midi extra (file I/O only)']
        rows.append({'capability_id': f'pocket.{name}/v1', 'public_tool': name,
                     'provider': f'pocket_music.{module}.{name}', 'domain': area, 'operation': op,
                     'input_schema': f'pocket.{name}-input/v1',
                     'output_schema': {'validate_candidate_promotion': 'pocket.promotion-validation/v2',
                                       'midi_timing_query': 'pocket.midi-timing-query/v1',
                                       'set_build_als': 'pocket.set-build/v1',
                                       'set_audition_plan': 'pocket.set-audition-plan/v1',
                                       'set_render_audit': 'pocket.set-render-audit/v1',
                                       'measure_perceptual_slot_loudness': 'pocket.perceptual-slot-loudness/v1',
                                       'set_audition_review': 'pocket.set-audition-review/v1',
                                       'validate_als_integrity': 'pocket.als-integrity/v1',
                                       'verify_render_delivery': 'pocket.render-delivery/v1',
                                       'audit_transition_structure': 'pocket.transition-structure/v1',
                                       'audit_complex_set_execution': 'pocket.complex-set-execution-audit/v1',
                                       'build_portal_speed_invariant_warps': 'pocket.portal-speed-invariant-warps/v1',
                                       'check_seam_energy': 'pocket.seam-energy-check/v1',
                                       'set_export_deliverables': 'pocket.set-deliverables/v1',
                                       'analyze_grid_stability': 'pocket.grid-stability/v1',
                                       'measure_overlap_flams': 'pocket.overlap-flams/v1',
                                       'audit_crate_candidates': 'pocket.crate-audit/v1',
                                       'stem_extract_eq': 'pocket.stem-extract/v1',
                                       'stem_model_inspect': 'pocket.stem-model-inspect/v1',
                                       'stem_separate_sam': 'pocket.stem-separation/v1',
                                       'stem_separate_fission': 'pocket.stem-fission/v1',
                                       'stem_sculpt_windows': 'pocket.stem-sculpt/v1',
                                       'aural_compare_editions': 'pocket.aural-compare/v1',
                                       'aural_to_material': 'pocket.operation-receipt/v1',
                                       'material_to_aural_score': 'pocket.material-to-aural-score/v1',
                                       'analyze_groove_feel_and_brightness': 'pocket.aural-groove-feel/v1',
                                       'check_tempo_fold_sanity': 'pocket.tempo-fold-check/v1',
                                       'detect_tempo_fold_autocorr': 'pocket.tempo-fold-check/v1',
                                       'score_bar1_beat1_parity': 'pocket.bar1-parity/v1',
                                       'verify_kick_step0_lock': 'pocket.kick-step0-lock/v1',
                                       'scan_grid_phase_continuity': 'pocket.grid-phase-continuity/v1',
                                       'resolve_cue_downbeat_zoom_out': 'pocket.cue-downbeat-zoom/v1',
                                       'certify_recording_phrase_grid': 'pocket.phrase-grid-certification/v1',
                                       'resolve_tonal_context_zoom_out': 'pocket.tonal-context-zoom/v1',
                                       'estimate_phase_histogram_bpm': 'pocket.phase-hist-bpm/v1',
                                       'lock_kick_and_clap_grid': 'pocket.kick-clap-grid-lock/v1',
                                       'compute_drift_tracked_warps': 'pocket.drift-tracked-warps/v1',
                                       'inspect_dsp_capabilities': 'pocket.dsp-capabilities/v1',
                                       'discover_dsp_adapters': 'pocket.dsp-capabilities/v1',
                                       'resample_audio': 'pocket.dsp-resample/v1',
                                       'warp_audio': 'pocket.dsp-warp/v1',
                                       'warp_slice_with_quantized_preroll': 'pocket.dsp-preroll-warp/v1',
                                       'cluster_groove_chapters': 'pocket.whisker-groove-chapters/v1'}.get(
                                           name, f"pocket.{name.replace('_', '-')}/v1" if name.startswith('aural_') else 'pocket.operation-receipt/v1'),
                     **({'conditional_output_schemas': {'compare_manifest_path': 'pocket.aural-handoff-comparison/v1'}}
                        if name == 'aural_handoff' else {}),
                     'accepted_handles': (['pocket.artifact-handle/v1'] if
                                          (_HANDLE_FAMILIES[name][0] and (not name.startswith('aural_') or name in ('aural_build', 'aural_to_material'))) or name == 'promote_candidate' else [])
                                         + (['pocket.set-handle/v1'] if name == 'material_import' else []),
                     'accepted_artifact_schemas': list(_HANDLE_FAMILIES[name][0]),
                     'returned_artifact_schemas': list(_HANDLE_FAMILIES[name][1]),
                     'additional_versioned_handles': (['pocket.set-handle/v1'] if name == 'material_import' else
                         ['pocket.job-handle/v1'] if name in ('audio_hypothesis_submit', 'audio_pulse_submit', 'audio_note_submit', 'audio_region_submit', 'job_status', 'job_cancel') else []),
                     'artifact_schema_scope': 'Direct public inputs and primary outputs; nested evidence retains its own schemas',
                     'additional_artifact_schemas': 'Any validated artifact family for related_artifacts' if name == 'promote_candidate' else None,
                     'summary': summary, 'side_effects': side_effects,
                     'required_profile': profile, 'implementation_status': 'implemented',
                     'status': status, 'prerequisites': prerequisites,
                     'conditional_dependencies': (['Optional midi extra for SMF sources'] if name == 'material_import' else
                         ['learned_pulse requires explicit qualified local BeatThis; learned_notes requires explicit qualified known-weight ONNX CPU runtime; Peek needs no model']
                         if name in ('audio_region_hypotheses', 'audio_region_submit') else []),
                     'native_verified': False})
    for name, area, op, gate in _UNAVAILABLE:
        rows.append({'capability_id': f'pocket.{name}/v1', 'public_tool': None,
                     'proposed_tool': name, 'domain': area, 'operation': op,
                     'input_schema': None, 'output_schema': None, 'accepted_handles': [],
                     'accepted_artifact_schemas': [], 'returned_artifact_schemas': [],
                     'additional_versioned_handles': [], 'additional_artifact_schemas': None,
                     'artifact_schema_scope': 'Unqualified; no callable contract advertised',
                     'summary': gate, 'side_effects': [], 'required_profile': gate,
                     'implementation_status': 'implemented_unqualified' if name == 'native_midi_cancel' else 'not_implemented',
                     'status': 'documented_unprobed',
                     'native_verified': False})
    rows = [row for row in rows if (domain is None or row['domain'] == domain)
            and (operation is None or row['operation'] == operation)]
    revision = digest({'rows': rows, 'host_profile': host_profile})
    start = 0
    if cursor is not None:
        try:
            identity, raw_start = cursor.split(':')
            start = int(raw_start)
        except (ValueError, AttributeError) as error:
            raise PocketError('Invalid capability cursor') from error
        if identity != revision or not 0 <= start <= len(rows):
            raise PocketError('Stale or mismatched capability cursor')
    end = min(start + limit, len(rows))
    return receipt(capabilities=rows[start:end], total=len(rows), omitted=len(rows) - (end-start),
                   next_cursor=f'{revision}:{end}' if end < len(rows) else None,
                   catalog_sha256=revision, host_profile_sha256=digest(host_profile) if host_profile else None,
                   coverage={'runtime_native_support': 'unverified', 'discovery_executes_tools': False})
