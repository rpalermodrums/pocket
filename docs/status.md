# Status and direction

Pocket is open source under the AGPL ([licensing](../LICENSING.md)), public and
in early development. The package version is 0.5.0.dev0, a development version;
0.4.0 was the last version released under the MIT License. The
[changelog](../CHANGELOG.md) separates development milestones from published
releases. Pocket hasn't been published to a package index yet, so install it
from a checkout, as described in
[your first experiment](getting-started.md). Its distribution name is
`pocket-music`. The package called `pocket` on PyPI is an unrelated project.

## Available now

**Practice and listening, with no DAW.** The standalone path connects exact
recording passages, named source and timeline clocks, repeated occurrences,
internal cues, attributed interpretations, literal edits, exact audio
comparisons and scoped listening reports. Declared join envelopes add a narrow,
explicit fade at passage joints. See [musical context and practice](musical-context.md).

**A listening page.** `pocket practice-review` serves a local page that plays a
comparison (practice renders, edited revisions, join envelopes or deterministic
MIDI reference synthesis) through declared browser previews and saves attributed
reports naming the exact preview and interval heard. Verified preview bytes are
the player's input. They don't prove what a device played. So far, Chromium is
the only browser qualified for the preview format. See
[practice review](practice-review.md).

**Recordings, MIDI and sets.** [Peek](peek.md) inspects passages, while the
[AURAL tools](aural.md) analyze full recordings (signal profiles, loudness, beat
grids, groove feel and brightness, cue windows, harmonic compatibility, handoffs
and layer audits). The [MIDI and sound tools](midi.md),
[harmony, voicings and reference synthesis](harmony.md) and
[playable sample zones](playable-materials.md) create, edit, voice and export
material. Optional [stem isolation](stems.md) (`stem_extract_eq`,
`stem_separate_sam`), explicit [offline DSP adapters](dsp-adapters.md),
[offline Ableton Live `.als` set building and audition review](set-builder.md)
(`set_build_als`, `set_audition_plan`, `set_audition_review`), bounded
[recording acquisition](acquisition.md), the
[selection tools](selection-interfaces.md) (including a local workspace page)
and experimental [Shuttle](shuttle.md) keep measurements, authored plans and
listening reports strictly separate.

**Ableton Live, narrowly.** [Thread](thread.md), [Stitch](stitch.md),
[Baste](baste.md) and [Pipette](pipette.md) work with Ableton Live 12. Each
native workflow has its own setup and a deliberately narrow, tested profile. A
tool's name in the list is not a promise that your installation is qualified.
Check `capabilities_list` and [what's supported](midi-capabilities.md).

## Next

The next step is for a musician to use the [practice review page](practice-review.md)
on a small real comparison and record attributed reports. Nobody has done this
yet. The automated tests, including optional Chromium browser checks, cover the
previews, saved reports and page behavior. They say nothing about musical
usefulness or what a speaker plays.

The installed provider reference and `capabilities_list` always take precedence
over roadmap language.

## Where it's heading

Pocket isn't exclusive to any one genre, instrument, or DAW. It's a toolkit for
music in general, spanning practice, composition and performance.

After version 1, the aim is a responsive, living "band in a box": a practice
partner that follows the form, comps, trades and adjusts to the musician in real
time. Jazz is an important proving ground.

That work needs real-time design, recovery when things go wrong, genuine musical
interaction and careful listening evaluation. Offline evidence, synthetic tests
and saved projects can't establish those abilities. There's no announced date,
no promise of universal DAW support and no plan for automatic musical judgment.

## Evidence you can inspect

Public tests generate their own audio. Provider contracts come from the
installed package and live MCP discovery. Real recordings and listening notes
stay on the machines of the people who made them. A native observation, a
rendered file, a signal check and a human listening report each answer a
different question, and none of them stands in for another.


## Offline audio DSP and time-stretching adapters

Pocket keeps its core Python dependencies lean ([`numpy`](https://numpy.org/doc/stable/), [`scipy`](https://docs.scipy.org/doc/scipy/) and [`soundfile`](https://python-soundfile.readthedocs.io/)), using [`ffmpeg`](https://ffmpeg.org/ffmpeg-filters.html) as an optional external binary for local decoding and declared previews. None of these tools changes Pocket's rule against [implicit processing](concepts.md#profiles-limits-and-refusals): any resampling, time-stretching or effect chain belongs in an explicit, versioned profile.

- **Core numerical and file primitives ([`scipy`](https://docs.scipy.org/doc/scipy/), [`soundfile`](https://python-soundfile.readthedocs.io/)):** Stay in core. Deterministic filter primitives (`sosfilt`, `sosfiltfilt`, `fftconvolve`) and lossless PCM I/O handle signal measurements and offline rendering without hidden coloration.
- **Explicit versioned resampling and time-stretching (`dsp_adapters`):** Supports dependency-free Catmull-Rom cubic interpolation (`catmull_rom_cubic/v1`), 28-bit polyphase sinc resampling via [`ffmpeg` `aresample`](https://ffmpeg.org/ffmpeg-filters.html#aresample) (`libsoxr_28bit/v1`), and pitch- and formant-preserving time-stretching via [`ffmpeg` `rubberband`](https://ffmpeg.org/ffmpeg-filters.html#rubberband) / [Rubber Band Library](https://breakfastquay.com/rubberband/) (`librubberband_mixed_formant/v1`), including bar-aligned integer pre-roll warping that anchors dense `warp_markers` without losing Bar-1 Beat-1 parity. Deterministic tool discovery searches `PATH` and standard macOS/Linux user/system bin directories without installing packages or binaries.
- **Optional offline effects ([`pedalboard`](https://spotify.github.io/pedalboard/)):** Isolated in the optional `pocket-music[dsp]` extra (`pedalboard_dsp/v1`) for declared offline effect chains when a full DAW render is unnecessary, refusing cleanly when not installed.
- **General MIR libraries ([`librosa`](https://librosa.org/doc/latest/index.html)):** Kept out of core. Its dependency tree (`numba`, `llvmlite`, `scikit-learn`) is heavy for a default checkout, and Pocket's deterministic NumPy/SciPy analyzers keep [measurements and hypotheses](concepts.md#four-kinds-of-evidence) reproducible across machines.

## Set continuity, remix preparation and offline audition

AURAL analysis, [record bags](record-bag.md), saved [Ableton Live](concepts.md#working-with-ableton-live) `.als` projects and declared offline audition renders work together under strict evidentiary boundaries:

- **AURAL signal, rhythm, feel and layer audits:** Single-pass `dj_prep` analysis (`aural_build`) computes extended spectral bands (`pocket.signal.rectangular/v2`) and `signal.loudness` LUFS/crest metrics; `aural_tempo_summary` adds `recommended_bpm`, `160–190 BPM` prior scoring and 4-bar percussive autocorrelation tempo-fold checks; `aural_cue_candidates` ranks evolving groove-sustaining windows; `aural_groove_feel` exposes `four_on_floor_score`, `triplet_ratio` and `brightness_db` alongside Bar-1 Beat-1 parity and step-0 kick lock (`score_bar1_beat1_parity`); `aural_handoff` applies steep `<= 150 Hz` kick pre-filtering and energy-weighted vocal masking; and `aural_layer_audit` checks sub-sixteenth phase lock, chroma clash, `300–3500 Hz` mid crowding, `< 125 Hz` sub floor and groove-preserving remix guards.
- **DJ-deck register-ownership transitions and tempo terraces (`set_build_als`, `set_audition_plan`, `set_audition_review`):** Model transitions as complementary four-band handoffs (`harmonic_weave`, `stem_handoff`, `chapter_breath`, `subdivision_pivot` with two-sided straight/triplet gating, and `tight_hat_breakbeat`) where only one deck owns Low (`< 150 Hz`) and Mid (`250–3200 Hz`) registers across a phrase-locked Bar-1 swap. Tempo arcs support multi-track tempo terraces, finish solo glides before overlap entry so overlapping decks share a rock-solid constant tempo, verify two-endpoint overlap phase and tempo slope (`<= 15 ms` across both halves) with dense `warp_markers`, support subtle high-passed dotted-cadence 16th-note cueing on declared `4:3` metric modulations, lock send-FX throws to local arrangement tempo, enforce entry and mid-seam energy-floor checks, write native `.als` `WarpMode`/`BassMono`/`Eq8`/return tuning, and stage full-set audition renders to open crest-preserving headroom (`-18.0 dBFS` RMS / `-1.50 dBFS` ceiling).
- **Selection, stem isolation and archival acquisition:** `create_aural_record_bag` enriches [record bags](record-bag.md) with measured AURAL fields without overwriting caller annotations or human verdicts; [Whisker](whisker.md) and [Weave](weave.md) support harmonic, timbral, groove-feel and brightness clustering alongside waypoints and tempo arcs; [recording acquisition](acquisition.md) supports opt-in bounded-section archival excerpts (`--download-sections`); and optional stem separation (`stem_model_inspect`, `stem_separate_sam`) pairs an isolated Metal/MLX `SIGTRAP` preflight probe with opt-in `trim_and_polish` that leaves raw stems untouched.

Signal audits, `.als` manifests and offline audition renders establish technical intent and output audio; only attributed [listening reports](concepts.md#four-kinds-of-evidence) judge how the music sounds.
