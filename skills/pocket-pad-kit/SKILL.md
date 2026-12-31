---
name: pocket-pad-kit
description: Prep a recording or carved stem for bit-exact sample slicing, optionally run deterministic transient hypotheses, and hand off directly to Pocket Studio's Pad Slicer to audition pads and export a Drum Rack.
---

# Pocket Pad Kit & Sample Slicing

Load [pocket-core](../pocket-core/SKILL.md) first for the four invariants and Pocket Studio handoff rules.

## Workflow

1. **Identify the exact source bytes.** Run `identify_audio` on the target `.wav` recording. Confirm sample rate, channel count, and frame length. Never silently convert or resample the original.
2. **Optional stem carving (only if requested).** If the music maker wants to isolate a drum break or percussion pocket first, prefer deterministic zero-phase EQ/Mid-Side carving (`stem_extract_eq`) into a fresh output path inside the workspace. Keep the original untouched.
3. **Optional transient hypotheses.** You can either let Pad Slicer run `audio_hypotheses` directly in the browser (`detect=1`), or pre-inspect bounded intervals with `peek` / `audio_hypotheses` and report candidate attack counts without committing them as authored zones.
4. **Hand off to the Pad Slicer listening bench.**
   - Read `~/.pocket/studio.json` via `pocket_music.studio.read_studio_session()`.
   - If Pocket Studio is running and `pad-kit` is mounted, build a deep link using `build_studio_deep_link(origin, "pad-kit", params)` with:
     - `workspace`: matching workspace alias from `studio.json`
     - `source`: workspace-relative `.wav` path (e.g. `breaks/amen-cut.wav`)
     - `store_root`: optional store subfolder (default `pad-kit-store`)
     - `detect`: `True` (automatically marks transient hypotheses on load)
     - `slices`: optional `4`, `6`, or `8` if the music maker asked for equal slices
   - Present the clickable link so the music maker can drag exact frame bounds, tap keys `1–8` to audition choke groups, sketch a groove, and click **Export** to generate a self-contained Drum Rack package (`playable_export`).
   - If Pocket Studio is not running, give the exact one-liner:
     ```sh
     pocket studio <workspace-folder> --app pad-kit
     ```
5. **Keep revisions immutable.** Any programmatic zone/trigger revision via `sample_material_create`, `sample_material_transform`, or `sample_material_replace_pattern` must use a fresh `request_id` and preserve parent handles.
