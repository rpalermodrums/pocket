---
name: pocket-core
description: Core invariants, CLI/Python invocation, and Pocket Studio listening-bench handoff for all Pocket music workflows. Load alongside a focused Pocket domain skill (such as pocket-dj-set or pocket-pad-kit).
---

# Pocket Core

Pocket is a local, non-destructive musical toolkit. Your job as a studio assistant is to run exact, honest prep and analysis—and hand off directly to a local **Pocket Studio** listening bench whenever a human needs to hear and decide.

## Four Non-Negotiable Rules

1. **A recording is its bytes.** Identify audio by its SHA-256 hash (`identify_audio`), never by filename or song title.
2. **Keep clocks separate.** Source sample frames, arrangement quarter notes, pulse, bar one, and phrase start are distinct coordinates. Never silently collapse or round them.
3. **Keep evidence kinds separate.** Measurements, model hypotheses, authored decisions, and human listening reports are separate records. Your analysis is always `actor_kind: "agent"`—never present a passing check or render as a musical verdict.
4. **Never overwrite.** Write to fresh destinations with fresh `request_id` values. Never silently resample, normalize, fade, or trim to make an input fit a refusal.

## Running Pocket Efficiently

- Prefer the `pocket` CLI (`pocket <cmd> --spec args.json`) or a short Python script importing `pocket_music` when you have shell access. Write bulky JSON receipts to `private/` (gitignored) and bring only the relevant summary into chat.
- Call `capabilities_list` first if you are unsure what is installed on this machine.
- Keep recordings, credentials, listening notes, and local paths out of Git.

## Handing Off to the Listening Bench (Pocket Studio)

Agents cannot hear for the music maker. Whenever a workflow produces an audit, comparison, or sliceable recording, give the music maker a **clickable local URL** so they can press Spacebar and judge with their own ears:

1. Check `~/.pocket/studio.json` (or call `pocket_music.studio.read_studio_session()`).
2. If a live session is running (`origin`, `workspaces`, `apps`), build a deep link with `pocket_music.studio.build_studio_deep_link(origin, app_id, params)` and present it as a markdown link.
3. If no session is running, tell the music maker they can open the listening bench in one command:
   ```sh
   pocket studio <project-folder> --app <app-id>
   ```
   (On macOS, `pocket studio` with no path opens a native Finder folder picker.)
