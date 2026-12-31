---
name: pocket-dj-set
description: Audit a rendered DJ set, diagnose kick/hat phase, Beat-1 clap parity, transition energy dips, and loudness balance, and hand off flagged seams and A/B/C/D options directly to Pocket Studio's Set Audit listening bench.
---

# Pocket DJ Set Audit & Seam Review

Load [pocket-core](../pocket-core/SKILL.md) first for the four invariants and Pocket Studio handoff rules.

## Workflow

1. **Confirm inputs.** Identify the build directory (`build_manifest.json`), optional audition directory (`audition_plan.json`), and rendered master WAV path. Never overwrite existing builds or renders.
2. **Run the 5-axis render audit.** Call `set_render_audit` (CLI: `pocket set-render-audit --spec ...` or Python `pocket_music.set_audition.set_render_audit`) with `rhythm_profile="auto"` unless the user specifies `four_on_floor`, `dnb_twostep`, `broken_beat`, `halftime_beat3`, or `ambient_coda`.
   - Save the full audit JSON to a fresh file inside `private/` so the full report stays on disk.
3. **Summarize only what matters.** Report:
   - Opener Beat-1 lock and total hard regressions vs. advisory flags.
   - Each flagged slot or transition (`T01`, `T02`, ...) with its concrete measurement (e.g., kick drift in ms, clap parity flip, punch lag, sub dip in dB).
   - Keep the distinction explicit: a hard flag is a **measured signal anomaly**, not a human musical verdict.
4. **Hand off to the Set Audit listening bench.**
   - Read `~/.pocket/studio.json` via `pocket_music.studio.read_studio_session()`.
   - If Pocket Studio is running and `set-audit` is mounted, build a deep link using `build_studio_deep_link(origin, "set-audit", params)` with:
     - `build_dir`: workspace-relative path to the build directory
     - `audition_dir`: workspace-relative path to the audition directory (if separate)
     - `wav`: workspace-relative path to the master WAV
     - `rhythm_profile`: chosen profile (e.g. `auto`)
     - `transition`: the first/most urgent flagged transition ID (e.g. `T02`) so the bench highlights and scrolls directly to it
     - `autorun`: `True`
   - Present the clickable link and ask the music maker to audition the flagged seam(s) and confirm which `phase_trim_ms` / `beat_shift` adjustments they want applied.
   - If Pocket Studio is not running, give the exact one-liner:
     ```sh
     pocket studio <workspace-folder> --app set-audit
     ```
5. **Apply revisions only after listening.** When rebuilding with `set_build_als`, always write to a new destination directory and verify four-gate `.als` integrity (`validate_als_integrity`).

## Production Discipline

Pocket measures; the music maker decides. These habits keep a set clean and keep every creative change earned.

### Keep layers earned (dancefloor restraint)

- Add a layer only where it has room: at a transition handoff or in an instrumental pocket. Don't duck or stack material under an active lead vocal.
- Compare a lead vocal's continuity before and after each edit. A phrase that was whole in the source and is clipped or doubled in the render is a regression, whatever the other numbers say.
- When the audit shows a layer competing with the lead, remove or move the layer before reaching for processing.

### Audition options before committing (A/B/C/D stations)

Before a creative reharmonization or transition experiment goes into a build, render two to four labelled options as separate files (stations `A`-`D`) and let the music maker choose.

1. Write each option to its own fresh directory; keep an unmodified baseline as one station.
2. Build a link per station with `build_audition_lab_url(origin, audition_plan, station="A", mode="abx")`. Use `mode="abx"` for a blind compare and `mode="ab"` when the music maker wants to know which option is which. The link opens the A/B/C/D Audition Lab inside the `set-audit` app, which must be mounted in the running Studio session (check `apps` in `~/.pocket/studio.json`).
3. Capture the decision as a structured listener record: the chosen station, a short reason, the exact audition plan identity, and who decided. Record it with `basis: "listener"`, kept separate from your measurements and hypotheses.
4. Only then rebuild. A tie or "none of these" is a valid answer; offer a new round rather than picking for them.

### Hard-cut seams and set endings

- **Downbeat lock across a cut.** For a hard cut or a breakdown, check beat-1 alignment both before and after it. A lock that holds on one side and drifts on the other will be heard as a stumble; report both numbers.
- **Mastering the sub.** Drive any bus compressor (VCA style) from a high-passed detector, above roughly 135 Hz, so kick and sub energy can't pump the vocal. Confirm with the vocal-continuity check above rather than by the gain-reduction meter alone.
- **Natural tail.** Let the last tune or chord ring out to its own decay. Don't add a fade or trim the tail to hit a length; flag any render whose last second is cut mid-decay.

A passing audit is a measurement, not approval. Say so when you hand off.
