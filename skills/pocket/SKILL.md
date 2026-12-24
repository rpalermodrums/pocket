---
name: pocket
description: Use Pocket's music tools through MCP, the pocket CLI or Python. Use when a task involves recordings, practice passages, cues and timelines, MIDI material, saved or open Ableton Live sets, transitions between records, planning sets of records, or listening feedback. Covers capturing and comparing exact audio, resolving cues in repeated passages, inspecting timing and tonal evidence, editing and exporting MIDI, reading Live sets, and planning what plays next, while keeping measurements, hypotheses, decisions and human listening separate.
---

# Pocket

Pocket is an ever-evolving, genre-agnostic toolkit of small, exact musical
operations called providers — built to give music makers and their AI agents
superpowers to produce music on a computer while staying in flow. Each provider
is an MCP tool (underscores, such as `context_resolve`), a CLI command
(hyphens, such as `pocket context-resolve --spec args.json`), a Python function
in `pocket_music`, and a local loopback endpoint over [Clasp](../../docs/clasp.md).
All four share one implementation and take the same JSON argument object.
[Key ideas](../../docs/concepts.md) defines the vocabulary used here.

## Start here

1. Call `capabilities_list` to see what this installation supports. If a
   capability is missing, or listed as unavailable, you can't call it, and
   supplying a host profile won't enable it.
2. Establish the musical question, the exact source files and what must stay
   unchanged. When a role, pitch, cue or bar-one choice matters, ask the
   person. Don't infer it.
3. Choose the smallest provider that answers the question. Read its guide when
   it's unfamiliar.
4. Keep the handles and receipts each call returns, and pass handles to later
   calls.
5. Report what the receipt says, including `coverage`, warnings and
   uncertainty. Never describe a check, render or score as a musical verdict.

## Ground rules

- **Never overwrite.** Choose new destinations and new request IDs. Replaying a
  completed request ID with identical inputs is safe, but changed inputs need a
  new ID. Inspect an interrupted request with `request_status`, and never steal
  its lock.
- **Keep evidence kinds apart.** Measurements, hypotheses, authored decisions
  and human listening are separate records. Your own analysis is an agent
  report (`actor_kind: "agent"`). Only a person can supply human listening, and
  `pocket practice-review` makes that an explicit act.
- **Keep clocks apart.** Source frames, timeline quarter notes, pulse, bar one
  and phrase start are different things. In a repeated passage, name the
  occurrence.
- **Ask before acting outside the machine.** Downloading recordings, loading
  models, writing Spotify playlists and working inside Live each need the
  person's explicit request for this task. Coordinate use of Live with other
  work first.
- **Keep private material private.** Keep recordings, credentials, listener
  notes and machine paths out of Git, and use the ignored `private/` folder.
- **Read refusals before retrying.** With `POCKET_ERROR_FORMAT=v3`, a refusal
  carries a `hint` that names the argument to supply or the call to make first.
  Follow it. Never make input fit by converting, resampling or rounding it.

## The tool family

| Tool | Use it to | Guide |
|---|---|---|
| AURAL | Pocket's evidence backbone: build, query, enrich, compare, score and bridge portable `.aural` SQLite stores | [AURAL](../../docs/aural.md) |
| Clasp | Serve Pocket's loopback-only (`127.0.0.1`) local gateway (`pocket clasp`) and mount browser micro-apps (`--app-dir`, `--apps-dir`) | [Clasp](../../docs/clasp.md) |
| Peek | Inspect one bounded passage's attacks, pulse candidates, tempo drift and tonal evidence without writing files | [Peek](../../docs/peek.md) |
| Chalk | Separate, label, transcribe, quantize and engrave multi-part recordings into `.aural` drafts and MusicXML/ABC/MIDI | [Chalk](../../docs/chalk.md) |
| Context and practice | Capture passages, declare clocks and cues, render and compare exact alternatives | [musical context](../../docs/musical-context.md) |
| Harmony and MIDI | Author progressions, voicings, MIDI material, curves, sample zones and reference audio | [harmony](../../docs/harmony.md) · [MIDI](../../docs/midi.md) |
| Stems and DSP | Carve or separate stems and run opt-in versioned resampling or time-stretching | [stems](../../docs/stems.md) · [DSP adapters](../../docs/dsp-adapters.md) |
| Thread | Read a saved Ableton Live set and map arrangement time to source time | [Thread](../../docs/thread.md) |
| Stitch | Compare exact renders of a transition, and prepare one controlled native change | [Stitch](../../docs/stitch.md) |
| Baste | Observe the open Live session, read-only | [Baste](../../docs/baste.md) |
| Pipette | Promote one explicitly kept, saved Stitch trial into a new project | [Pipette](../../docs/pipette.md) |
| Sets and crates | Plan record bags and routes ([Weave](../../docs/weave.md)), propose next records ([Whisker](../../docs/whisker.md)), build offline `.als` DJ sets ([set builder](../../docs/set-builder.md)) or play live ([Shuttle](../../docs/shuttle.md)) | [selection interfaces](../../docs/selection-interfaces.md) |

The [selection interfaces](../../docs/selection-interfaces.md) guide lists
matching CLI and MCP calls, and the [workspace](../../docs/workspace.md) gives a
person a local browser page for the same work.

## Standalone musical context and practice

Use the [musical context guide](../../docs/musical-context.md) for explicit clocks,
internal anchors and repeated passages. Capture an independently sourced exact
audio region, declare a time map with `musical_time`, then call `context_create`.
Keep original source frames distinct from crop-local frames and timeline positions.
Anchors are attributed interpretations; bar one and phrase start are separate kinds.

Use `context_query` for bounded context pages and `context_resolve` with an exact
context handle plus clock identity. When a passage repeats, supply its occurrence
ID; an ambiguity error requires a musical choice, not a guessed first occurrence.
The source's internal anchor need not be at the capture or passage start.

`practice_render` realizes explicitly ordered, contiguous occurrences at original
rate. It refuses implicit stretch, gaps, mixing, fades or channel conversion.
Compare baseline and alternatives with `practice_compare`; query revalidated
evidence with `practice_query`. Record actual attributed reports using
`practice_feedback`, exact render handles and frame intervals. Agent reports stay
separate from human listening. Signal readiness never establishes musical approval.
The same public calls are available through CLI (`--spec`) and MCP.

Select retained evidence with `interpretation_create`, then bind that exact
interpretation through `context_bind_interpretation`. Keep abstention unresolved;
an onset is not automatically bar one. Use `context_edit` for explicit source
slips, timeline shifts and anchor rebindings, naming linked occurrences and locks.
Read the preservation receipt with `context_edit_query`. For child revisions use
`practice_compare_revisions` with exact edit lineage and full output occurrence
correspondence. Retrieve original, potentially contradictory reports through
`practice_feedback_query`; do not infer preferences from filtered notes.

Only when explicitly requested, `practice_envelope` applies a declared linear
fade-out/in at an actual occurrence join. It retains the exact baseline, timing
and input warnings. `practice_compare_processed` compares those derivatives;
5/15 ms example variants are technical probes, not approved musical defaults.
For a browser player, `practice_preview` creates a declared original-rate PCM16
copy of an exact render (nearest-even rounding, no dither; unrepresentable
samples are refused, never clamped). Its bytes are the player's input, not proof
of device output or listening. When someone reviewed that preview, pass it as
`preview` to `practice_feedback`: the v2 report keeps the exact preview and the
interval heard, plus the mapped render interval. For a person listening, launch
`pocket practice-review` on the comparison (see the
[practice review guide](../../docs/practice-review.md)); only their explicit save
creates a human report, and playback never does.
See the [installed contracts guide](../../docs/contracts.md) for generated current
Python/CLI/MCP schemas and opt-in versioned errors. Pocket has no remote HTTP
service; [Clasp](../../docs/clasp.md) serves local micro-apps strictly on
`127.0.0.1`.

The [synthetic demo](../../examples/practice_context.py) exercises the complete
file-only path. It does not qualify acoustic musical usefulness, native behavior
or live real-time performance. Discover installed operations through `capabilities_list`.

For a real recording, the [reference exercise](../../examples/exercise_practice_recording.py)
uses explicit twenty-second captures and declared A/B boundary probes. Retain
abstention and competing pulse candidates; a nominal clock is not detected tempo.
Preserve decoded overs and mark signal readiness separately. The exercise records
agent technical reports only. Keep actual recordings and their receipts in the
ignored `private/` folder.

## Selection and improvisation

1. Establish the record bag from exact catalog identities or local assets. Preserve editions, duplicate appearances, unavailable entries and user changes. Spotify import is deterministic metadata transfer; independently identify acquired local audio before treating it as the same recording. Keep unknown musical fields absent or null, and attribute subjective profiles as `agent_hypothesis` or `user`.
2. Write a setting, duration and musical intent. Use MCP `weave`, CLI `weave plan`, or Python `pocket_music.weave.plan_set_routes` to retain a deterministic annotation baseline and creative alternatives. Relative-order anchors do not pin an opener, closer or timestamp. Positional energy contours are planning targets. Check duration shortfalls and actual phrase possibilities before calling a route viable.
3. Try alternatives. MCP `weave_feedback` (Python `record_plan_feedback`) binds an exact route or adjacent directed pair to its bag/brief; `weave_replan` (Python `replan_set`) preserves the previous attempt. Do not call a mechanical test or your own inference listener feedback. Compare passages using the existing transition workflow below.
4. For improvisation, prepare a session before performance with MCP `whisker_prepare` or Python `pocket_music.whisker.prepare_session`. Read bounded MCP `whisker` (Python `session_options`); preserve hold, lift and left-turn choices and their unknowns. Use `whisker_update` (Python `update_session`) with the observed revision and SHA. Refresh with `whisker_snapshot` (Python `session_snapshot`) after a stale-view error rather than silently overwriting the human's newer choice. CLI `whisker` offers the same prepare, snapshot, options and update actions. Manual choices update history; a new session is an explicit reset.
5. Optional local embeddings add coarse similarity, not beat-one, key, cue or compatibility proof. Verify the pinned model/cache and exact source frames, audio hashes and provenance. Build vectors before the live loop. Keep imported Spotify content out of the model path. Model selection and its limitations are in [music embeddings](../../docs/music-embeddings.md).
6. When Spotify export is authorized, prepare a new playlist plan and verify actual order/privacy through the API or an honestly labeled UI observation. A planned export is not a created playlist. Reconcile uncertain writes before retrying. Tokens stay in the process environment.
7. When acquisition is authorized, use yt-dlp's best available audio by default (`bestaudio/best`, the acquisition provider's existing policy). Inspect candidates and choose the recording explicitly; “best audio” chooses an encoding, not the right performance or edition. Retain original codecs and strict decode receipts. `inspect_source_formats` plus a newly sealed `format_id` plan supports a reviewed retry; a decoder error with exit zero still fails. No automatic normalization, fades or claim that a float WAV is a fidelity upgrade.

## Exact passages and transitions

1. Identify the exact saved project and recording version. Preserve the baseline. Start with MCP `thread` or CLI `thread`; retain the summary's immutable handle. Python `pocket_music.thread.inspect_set` still returns a full map; `pocket_music.thread_queries.inspect_set_summary` returns the bounded summary. Keep caches and full exports outside Git.
2. Use MCP `thread_find_clips` and `thread_region` for a timestamp and bounded duration; the corresponding Python functions remain `find_clips` and `query_set_region`. Inspect relevant controls, supported source mappings, omissions and pagination. Reinspect when a handle is stale; never silently reuse the old map. Export heavy raw state explicitly with `thread_export` when needed. Source frames, source seconds, arrangement seconds and arrangement beats are distinct clocks.
3. For each valid audio interval, pass its `analyze_region_frame_args` directly to MCP `peek` or Python `pocket_music.peek.analyze_region` with the exact source path. In the CLI use `peek --start-frame N --frames N`; do not convert back through decimal seconds or mix addressing modes. An unknown or out-of-bounds mapping must stay unknown until verified. Review competing acoustic phases, `crop_stability` and `phase_count_continuity` alongside tempo drift and local tonal evidence. Stable tempo or stable tested crops cannot establish musical beat one or an integer count. A score never authorizes a clip move.
4. Test a small musical hypothesis. Change one aspect where possible: media position, fine timing, tonal overlap or the phrase handoff approach. Name every additional change. Use identical monitoring gain unless level is explicitly the experiment.
5. Compare exact excerpts from the relevant renders with MCP `stitch`, Python `pocket_music.stitch.create_trial`, or CLI `stitch create`. No hidden fades, normalization, resampling or crop widening. Keep output and parent hashes with the source windows.
6. Record the listener's correction about the specific variant, interval and aspect with MCP `stitch_feedback` or Python `record_feedback`. Use MCP `stitch_feedback_list`, Python `query_feedback`, or CLI `stitch feedback-list --spec ...` to retrieve claims by exact output hash, local frame interval and scope. Preserve the original ranges, text and conflicting claims; an overlap match does not extend approval. Approval of bar position does not approve timing, harmony or the full mix.

MCP `stitch_prepare_native` (Python `prepare_native_trial`) prepares only its declared limited edit in a new destination. Version 2 collects active audio and supported Max files and records their hashes and reference rewrites. Run MCP `stitch_validate_native` or Python `validate_native_trial` after relocation. Filesystem readiness cannot prove Live loaded the media: explicitly inspect Live's missing/external-file state before exporting. Check exact range and settings, wait for completion, then use MCP `stitch_attach_render` (Python `attach_completed_render`) to attach the actual float WAV with a timestamped observation bound to the candidate hash. Never fabricate these observations. The provider labels them as operator reports.

`similar_phase_at_tested_midpoints` means only that the crop fits agreed at those instants. It does not check their boundary drift. Full Peek reports can be much larger than timestamp queries; store them locally and bring only the relevant fields into a decision.

Read artifact validity, signal disposition, native loading, export observation and `ready_to_compare` separately. Silent or near-silent expected music, non-finite samples and sample overload cannot become ready through a successful export alone. Intentional silence requires an explicit expectation and note at preparation. Readiness still carries no listening judgment. Do not overwrite an immutable candidate when Live wants to normalize it—save a separate file and preserve the chain of evidence. Re-preparing from a relocated source with stale absolute references currently requires deliberate relinking; old v1 native trials must remain preserved and be freshly prepared as v2.

Prefer existing local recordings. Follow the current task's authorization for optional model preparation, acquisition and playlist writes; these are not implicit in a read-only map request. General project editing and public sharing remain separate scopes. Keep generated outputs, recordings, personal notes, credentials and machine paths outside Git. Publishing, releases and repository settings are the maintainer's decisions.

## Open session observations and saved keep decisions

Use MCP `baste` or CLI `pocket baste` for the currently open, possibly unsaved Live
session. Build the real editable device with `baste_build_device` / `baste-device`
and deliberately load it with all adjacent scripts. Coordinate native use of Live
with other tasks first. See [Baste](../../docs/baste.md) for setup and failure
dispositions. Read observation timing and completeness; never reuse a runtime ID
as a durable handle, infer a saved revision, or call a failed/empty read success.
The observer has no Live mutation or save capability.

Use MCP `pipette` / CLI `pipette promote` only for an explicitly kept **saved**
Stitch v2 candidate and one selected usable render attachment. Supply exact trial,
candidate and attachment hashes, a new destination and the actual decision maker's
name, kind and reason. An agent's technical keep is not human listening approval.
Pipette preserves the parent/trial, collects the child, proves only its dependency
hints changed, seals lineage and returns a normal Thread handle. Use
`pipette_validate` / `pipette validate` after moving the whole project. Keep the
sealed baseline immutable and save later work separately. Native loading and
listening remain separate checks; mutable Baste observations cannot be promoted.
See [Pipette](../../docs/pipette.md) for rejection rules and evidence scope.

## MIDI layers and sound exploration

Read the [MIDI guide](../../docs/midi.md), [capability matrix](../../docs/midi-capabilities.md)
and [composable examples](../../examples/midi-workflow/README.md) for the requested operation.
For an audio-to-MIDI handover, state the musical question, source uncertainty and
listening requirements explicitly.
Discover current availability with `capabilities_list`; a closed native gate is not a callable tool.
Use public providers directly, through matching MCP names, or through hyphenated CLI names with `--spec`.

1. Establish the musical question, exact source and passage. Keep no addition available. Ask for a role or pitch when it matters; key estimates and note statistics do not choose it for the music maker.
2. Import supplied material with `material_import` or propose explicit patterns with `midi_generate`. Neither requires Live, Serum, or a complete arrangement. Preserve source bytes, uncertain events and fidelity reports. A supplied valid material handle can replace generation at any point.
3. Query a bounded selection with `material_query`; make a specific revision with `midi_transform`. Use field locks for what should stay fixed. Review the semantic difference and `midi_export` loss report before native import. A refused projection requires another supported route or an explicit revision, never dropping expression silently.
4. Explore sounds independently with `instrument_inspect`, `preset_catalog` and `sound_plan`, or their Serum-specific providers. Supplied descriptors are observations with limited coverage. Plans do not load presets or write parameters. Native Serum operations remain gated separately from file planning.
5. For the supported stock layer, use `candidate_prepare` to copy the audio-only parent and dependencies. Coordinate the single native session, import in the isolated copy, verify clip boundaries and sound controls, save and reopen. Use `candidate_seal` only with actual attributed observations. Unknown source differences block sealing. The original audio-only Stitch v2 API retains its own restrictions.
6. Use `audition_plan` and `attach_candidate_render` for baseline and alternatives with identical context, gain and tail. Compare the exact renders with public Stitch comparison tools or an external player. Stop after four repeats or 90 seconds by default. Record actual listener statements through `audition_feedback`; playback or successful rendering never supplies a verdict.
7. An explicit keep may use `promote_candidate`, then `validate_candidate_promotion`. Reopen the relocated child before claiming native portability. Record an agent technical keep as such, separately from any human choice. Keep artifact integrity, native verification, render measurements, listening and decision as five distinct evidence layers.

Retain handles and completed receipts to resume without replaying mutations. Use public `request_status` with the same store and request ID to inspect a failed or interrupted operation; never manufacture a fresh success or steal a live lock. Revalidate external state through the original provider before continuing. This recipe supplies musical judgment and sequencing only. All tool calls use independently available public providers; native save, reopen and render remain supervised steps.

Use `midi_analyze` with explicit `voice_leading` or `role_overlap` when symbolic relationships help answer the question. Retain chord, overlap and tuning abstentions; gate overlap is not acoustic masking. For a requested deletion, later copy, grid adjustment or dynamics map, use the corresponding typed `midi_transform` operation. State the selection, timing policy and locks explicitly. Do not quantize automatically or implement note copying inside a recipe. Copies get new identities and preserve the existing controller timeline, so they may sound different at their new positions. Query a copied child before editing its new notes.

For file-based controller movement, create a clip-local curve with `curve_transform`, then pass its artifact directly to `midi_export` using an explicit `cc_step_bindings` entry with the destination clip, CC1 or CC11, and `same_tick_order:"before_existing"`. Keep the original material and curve unchanged; do not insert curves or recompute revisions privately in a recipe. Read the sidecar's ordering scope and loss report. This route encodes exact absolute 7-bit steps only; it does not move a native controller, initialize a receiver, encode MPE or establish listening. The ordinary-note native candidate profile still rejects controller-bearing material.

For native notes, coordinate the session and deliberately load the separate device built by `build_native_midi_device`. Call `native_midi_read` on an explicit arrangement target; candidate preparation is unnecessary for a read. Follow returned page inputs against the retained observation, and use a new request ID for a fresh native read. Optional saved binding verifies identity and primary mapping, not complete unsaved expression. `native_midi_status` inspects the retained journal without redispatch. The reader device has no native write route.

For the separately qualified ordinary-note fixture, use `build_native_midi_writer` and the same public `native_midi_write` from either CLI or MCP. Supply the exact copied workspace/revision, saved binding, current observation, device handle and explicit session supervision. The current profile allows one to three nonoverlapping notes in an empty primary clip, or one velocity change bound to its same-session insertion terminal. Review every other field as locked. Save, reread and reopen through the native host; remove the writer before sealing. A recipe must not bypass the provider guards or expand this profile.

If a native outcome is unknown, inspect `native_midi_status` with the returned recovery arguments. Never redispatch to discover whether it worked. Use `candidate_native_reconcile` only with a verified matching terminal and unchanged files. Otherwise, coordinate closure of the old session, unload the writer and close the disposable project without saving; capture a fresh observation of a different stopped project, then call `candidate_native_abandon` with explicit attributed closure. This preserves the unknown result permanently and requires a fresh candidate. A lost connection is not proof that native work stopped. Prepared cancellation remains unqualified and unavailable on the public surface.

For longer material, use `material_structure` to retain explicit phrase spans, motif references, returns and their uncertainty. Bind every node to the exact material revision and note membership; attribute relationship claims to their source. Query members, then obtain a fresh `material_query` selection before editing. Keep old structures with old revisions and create a new attributed structure when the material changes. The graph organizes declared musical ideas; it does not certify similarity or execute an arrangement.

For literal note construction, use `midi_transform` with `add` into an exact existing clip and a revision-bound selection (which may be empty). Use `split` or `merge` only with explicit retrigger/removal intent and compatible locks, source and expression coverage. New identities require a new query before another edit. For timing templates, use the explicit `groove` operation: it preserves deviations from nominal anchors while applying declared offsets. Do not infer a groove or force notes to a grid from a vague request. These file edits do not expand native writer support.

Use `material_sequence` for declared whole-clip canonical occurrences: state the destination clock, placements and total length, preserve full parent handles, and inspect the returned identity proof. Source clip origins do not establish shared timing. Controller/expression/native-bearing sources refuse this narrow route. Compose subsequent edits through a fresh material query; keep earlier occurrences and the unchanged source available.

For a supplied harmonic alternative, use `midi_transform` with strict `revoice` destinations for every selected original note and an attributed hypothesis. Keep competing readings and the unchanged parent. Pitch destinations preserve declared voices and all non-pitch fields; no automatic tuning conversion, voice leading, audible contour or receiver bend-range claim follows.

Use `midi_develop` when the music maker or agent explicitly supplies a seed phrase, later occurrence placements and permissible endpoint choices. Retain literal A, constrained B, unchanged seed and no-addition. Its symbolic identity proof is not a judgment that a motif still feels right; listen through the surrounding transition before deciding. For sustain/tail questions, `midi_lifecycle` requires explicit initial pedal values, horizon, ordering and a declared tail. An unresolved hold or same-pitch ambiguity is a reason to qualify the interpretation; the analyzer never authorizes channel reuse, panic or native playback.

Use `midi_arrangement_develop` for several explicitly placed whole-clip sections from an attributed phrase graph. Bind the exact graph revision, preserve locked sections and choose bounded endpoint domains for later unlocked sections. Keep the full unchanged graph and sources, literal A, varied B and the silent destination. Query sections and sparse changes with `midi_arrangement_query`; paginate rather than dropping proof to accommodate a long set. These tools preserve supplied structure and rests. They do not infer an arrangement, prove perceptual motif identity or control native playback. The [long-span recipe](../../examples/midi-arrangement/README.md) is sparse synthetic evidence, not musical acceptance.

For per-note pitch, pressure or slide, preserve the supplied rich material and use `midi_expression_plan` with explicit lifecycle, receiver assumptions and error tolerances. The tool allocates channels through declared sustain/tails, refuses exhaustion, and retains exact quantization/reset proof. `midi_export(expression=...)` consumes the same configuration or plan handle for a single-clip step realization. Read the file sidecar and retain the source. A declared bend range or zone is not an observed receiver configuration; no setup, native preservation, audible independence or transport recovery is established. Keep linear/performed gestures separate until a qualified route exists. The [expression recipe](../../examples/midi-expression/README.md) is synthetic file evidence only.

Use `audition_feedback_query` with explicit feedback handles when recalling earlier decisions. Match exact render bytes and frame intervals, retain the actor and evidence kind, and keep agent reports separate from human listening. An unchanged or no-addition decision remains valid; retrieval never creates approval or a listener preference.

### Explicit audio interpretation to MIDI timing

Use public `midi_timing_alternatives` only after the caller has explicitly matched
selected note IDs to active authored attack/pulse corrections. Keep competing
interpretations and the unchanged music available. Declare the original recording
SHA, source frames, unwarped host alignment and musical-time map; do not infer warp,
latency, a pulse lattice, kick identity or masking improvement. Pulse points are
caller-authored rational choices, separate from retained floating model estimates.

Supply all selected-note matches in their intended order, exact strength/maximum
shift and locks. The provider composes the existing public editor and may refuse
an intermediate overlap. Do not bypass that refusal with a private editor or
weakened preservation policy. `unchanged` and `no_addition` both mean keeping the
original music. Query the retained proof with `midi_timing_query`; readback uses
temporary isolated public-edit replay and leaves the caller's store unchanged.
The profile supports at most 16 ordinary notes and two alternatives, with stricter
combined evidence budgets described in `docs/midi.md`. Broader ancestry may need a
smaller request. The synthetic recipe is `examples/midi-audio-timing/example.py`.

## Audio analysis and hypotheses

These providers analyze exact local recordings and keep every result as a hypothesis until someone authors a correction or decision. The [MIDI guide](../../docs/midi.md) documents their inputs and profiles; Peek covers bounded timing and tonal inspection.

For audio-derived suggestions, identify exact local source bytes and frames before `audio_hypotheses`. Keep the full-set context separately; a bounded analysis crop cannot decide fit across a set. Inspect competing pulse/attack evidence and abstentions before proposing anything. Use `audio_hypothesis_correct` for explicitly attributed alternatives supported by retained evidence; never relabel an authored pitch or phrase as detector output. Retain originals and superseded interpretations. `audio_hypothesis_query` provides bounded revision-bound pages. No automatic kick, instrument, note, harmony or musical-approval inference is available.

For a passage in a long recording, use `audio_region_capture` then `audio_region_hypotheses`, or supply the explicit source inline to the latter. Confirm the supported PCM profile and exact frame range. The full original stays externally retained; Pocket hashes it during capture and stores only exact selected PCM and the original identity/mapping. `audio_region_query` keeps crop-local evidence beside original-source coordinates. Preserve gaps and competing interpretations; joining passage reports does not establish full-set coverage.

Use `audio_region_correct` for an attributed alternative in explicitly declared local or original coordinates. Support pointers still identify the local retained evidence. Preserve uncertain floating pulse estimates separately from exact crop offsets. Use `audio_region_submit` when a long capture needs an owned cancellable worker; its durable job precedes full-file hashing. Read fresh status and distinguish cancellation requested from acknowledged. The [synthetic hour recipe](../../examples/audio-regions/README.md) demonstrates three explicit passages; real musical acceptance still needs the music maker's exact source, passages and task intent.

For optional learned pulse evidence, use an explicit local model declaration with `audio_model_inspect` or supply the inline declaration directly to `audio_pulse_hypotheses`. Synthetic qualification establishes the bounded execution profile, not accuracy. Inspect retained raw evidence, fractional source positions and excluded boundaries before proposing timing changes; preserve false or competing hypotheses. Retained model queries and authored corrections use the existing hypothesis tools without rerunning a model. Never install or download a model implicitly.

Use `audio_pulse_submit` for the optional learned primitive or `audio_hypothesis_submit` for deterministic analysis only when an owned local worker is useful; synchronous analysis remains independently callable. Inspect fresh state with `job_status`; submit replay is a historical receipt. `job_cancel` needs the exact current revision. Pending cancellation is not acknowledgement, and a held execution lease is not proof of progress. Cancelled/failed/interrupted work has no committed result and must not be retried automatically. Staging artifacts are diagnostics. No worker controls the native host or establishes live-performance readiness. See the [audio recipe](../../examples/audio-hypotheses/README.md).

For floating-point source recordings, use the qualified exact FLOAT32 passage profile rather than silently converting to integer PCM. Selected finite samples retain their original bits; unsupported headers or selected NaN/infinity refuse. Capture support does not expand any analyzer’s separately qualified input profile.

When uncertain audio-derived pitch would answer a concrete musical question, use the separately optional `audio_note_model_inspect`/`audio_note_hypotheses` providers with explicit existing runtime and known-weight hashes. Do not install or fetch a model implicitly. For new work, set `decoder` to `basic_pitch_0_4_0_false_false_v2`; v1 can drop a note still sounding at the end of the region and exists to replay earlier records. Its fixed CPU profile accepts narrow PCM16/FLOAT32 mono/stereo source crops; arithmetic downmix can cancel opposite-phase material. Preserve raw windows, alternative note hypotheses, timing estimates, pitch-bin/tuning assumptions and the choice to abstain. Model amplitude is not MIDI velocity, and contour output is not MPE. Use ordinary `audio_hypothesis_query`/`audio_hypothesis_correct` or `audio_region_hypotheses` with `learned_notes` and exact crop mapping. Query/correction need only retained artifacts. Explicitly author corrections before treating model pitches or attacks as musical decisions. The built-in silence/tone qualification and technical model execution do not establish source harmony, bass ownership, actual human listening or musical acceptance on real material. Optional `audio_note_submit` has owned cancellation; it is not a live scheduling path.

## AURAL whole-recording analysis

Use [AURAL](../../docs/aural.md) as the portable SQLite evidence backbone (`pocket.aural/v1`) whenever work spans an entire recording, compares two editions or bridges audio with notation and MIDI.

- Build a portable `.aural` store into a fresh path with `aural_build` (`profile="musical"` by default, `"signal"` for fast spectral/loudness measurement, or `"dj_prep"` for single-pass percussive beat-grid prep). Inspect with `aural_inspect`, page bounded intervals with `aural_query`, inspect embedded source records with `aural_detail`, audit levels/silences with `aural_render_audit` and verify integrity with `aural_validate`. See [inside an `.aural` store](../../docs/aural-format.md).
- Summarize tempo and detect `3:4`, `4:3`, `3:2` or `5:8` metric folds with `aural_tempo_summary`, `check_tempo_fold_sanity` and `detect_tempo_fold_autocorr`. Estimate `0.005`-BPM steady tempo within explicit bounds via `estimate_phase_histogram_bpm`, solve two-endpoint kick/backbeat grid lock with `lock_kick_and_clap_grid`, and track gradual live/vinyl/tape drift with `compute_drift_tracked_warps`. Evaluate phrase-by-phrase onset stability, linear BPM drift and breakdown shifts with `analyze_grid_stability` (`automatic_edit_authorized: false`). Scan rolling bar-grid phase continuity for discrete turnaround resets with `scan_grid_phase_continuity`, zoom out across contiguous phase segments when cue-local parity is ambiguous with `resolve_cue_downbeat_zoom_out`, and evaluate whole-recording `1.1.1` and `16`/`14`/`12`-step bar-cycle hypotheses with `certify_recording_phrase_grid`. Measure straight vs. triplet feel and brightness with `aural_groove_feel`, check quarter-note downbeat parity with `score_bar1_beat1_parity` / `verify_kick_step0_lock`, and rank evolving cue windows with `aural_cue_candidates`. See [rhythm, harmony and comparisons](../../docs/aural-analysis.md).
- Compare two recordings' chroma with `aural_harmonic_compatibility` (rank naturalness-weighted integer semitone shifts with `recommend_harmonic_pitch_shift`, and zoom out across multi-scale windows for candidate diatonic collections and internal modulations when local tonal specificity is low via `resolve_tonal_context_zoom_out`), enrich a child edition (`aural_enrich` with `triad_v1` or split-register `jazz_v1`), compare sibling editions bar by bar (`aural_compare_editions`), attach/export polyphonic scores (`aural_score_attach`, `aural_score_export`), attach/search timed passages (`aural_passage_attach`, `aural_passage_search`), and bridge with Pocket Core stores via `aural_to_material` and `material_to_aural_score`. See [scores, passages and bridges](../../docs/aural-scores-and-bridges.md).
- Audit overlapping layers and transitions with `aural_layer_audit` (supporting independent `host_start_sec`, `layer_start_sec`, `duration_sec` and `recommended_host_mid_duck_db`), `measure_overlap_flams` (beat-folded flam lag, Beat-1/3 swap risk and `300–3500 Hz` snare collisions), `aural_handoff` and `aural_handoff_batch`. For live streams, tail committed windows with `aural_live_read` and seal finished captures with `aural_live_seal`.
- Scan local folders read-only for byte-SHA duplicates and duration/title hygiene with `audit_crate_candidates`, enrich record bags with verified AURAL measurements using `create_aural_record_bag` (never overwriting caller notes) and cluster feel/brightness chapters with `cluster_groove_chapters`. Measurements and hypotheses never establish beat one, key proof or listening approval.

## Chalk multi-part transcription and notation

Use [Chalk](../../docs/chalk.md) (`chalk` capability domain) when turning aligned multitrack stems or a mixed stereo recording into inspectable multi-part note hypotheses and engraved draft notation inside an `.aural` edition:

- Separate parts explicitly with `chalk_separate` (`mode="sam"` using `peel`/`hybrid`/`parallel` strategies with hallucination gating, or opt-in zero-ML `deterministic_hpss_register` / `deterministic_hpss_stereo_register`). Never fall back silently if `mode="sam"` fails preflight.
- Transcribe into an immutable `.aural` draft (`pocket.chalk-transcription/v1`) with `chalk_transcribe` (monophonic YIN/VQT, polyphonic iterative harmonic subtraction, multiband drums, optional Basic Pitch ONNX / custom subprocess adapters, `tonal_focus=True` for Lead/Harmony/Bass splits, `horns_focus=True` for isolated brass/woodwind staves, and SHA-256-verified, crop-rebased `aural_reconcile=True` clock/bleed reconciliation).
- Inspect parts, tuning offset, `suppressed_bleed`, `conflicts` and quantization residuals with `chalk_inspect`. Export hypothesis-labeled MIDI, ABC, MusicXML 4.0 and optional PDF/`.mscz` to a fresh folder with `chalk_export`.
- Promote a draft into an authored `pocket.aural-score/v1` child edition (and optional Pocket Core MIDI bridge) only via `chalk_promote` with explicit caller attribution after review.

## Harmony, voicings, playable zones, stems and DSP

- **Harmony and reference synthesis** ([guide](../../docs/harmony.md)): Create, edit, query and diff rational-time chord progressions with `harmony_progression_create`, `harmony_progression_edit`, `harmony_progression_query` and `harmony_progression_diff`. Attach enharmonic spellings with `material_spell`. Generate bounded voicing alternatives (`shell_3_7_plus_bass/v1`, `rootless_type_a_b/v1`, `drop2_closed/v1`, `quartal_modal/v1`) alongside `no_addition` using `harmony_voicing_propose`. Synthesize deterministic reference audio with `midi_reference_render` and bundle A/B listening comparisons for `pocket practice-review` with `midi_reference_compare`. Reference audio is never exact-source PCM or production audio.
- **Playable sample zones** ([guide](../../docs/playable-materials.md)): Build source-frame pad kits with `sample_material_create`, query with `sample_material_query`, revise triggers with `sample_material_transform` or `sample_material_replace_pattern`, export self-contained receiver packages with `playable_export`, and recover recorded MIDI clips with `performance_import` and `performance_extract`.
- **Stem isolation** ([guide](../../docs/stems.md)): Prefer deterministic zero-phase Mid/Side + Butterworth carving (`stem_extract_eq`) whenever a clean spectral pocket exists. Only invoke local offline ML separation (`stem_model_inspect`, `stem_separate_sam`) with an explicitly chosen executable and checkpoint; rely on the isolated Metal/MLX preflight and keep raw model stems untouched when opting into `trim_and_polish`.
- **Explicit DSP adapters** ([guide](../../docs/dsp-adapters.md)): Discover available backends with `discover_dsp_adapters` / `discover_external_tools` without installing binaries. Run explicit resampling (`resample_audio`), pitch-preserving time-stretching (`warp_audio`) or integer-bar quantized pre-roll warping (`warp_slice_with_quantized_preroll`) only to fresh paths under named profiles (`catmull_rom_cubic/v1`, `libsoxr_28bit/v1`, `librubberband_mixed_formant/v1`, optional `[dsp]` `pedalboard_dsp/v1`).

## Offline Ableton Live set building and audition

Use [the offline set builder](../../docs/set-builder.md) when assembling or revising a multi-track `.als` set from a declarative slot spec:

- Build tempo terraces and constant-BPM overlap plateaus with `build_continuous_tempo_curve`, build three-endpoint speed-invariant piecewise `WarpMarkers` across instant metric-modulation tempo portals with `build_portal_speed_invariant_warps`, check two-endpoint overlap phase/slope lock (`<= 15 ms`) with `solve_all_overlap_phases`, verify downbeat parity with `verify_bar1_beat1_parity` and pre-warp pitch-locked slot slices with `prepare_pitch_locked_slot_media`. Preflight transition structures (`audit_transition_structure`), seam/host RMS energy (`check_seam_energy`) and K-weighted + stationary-bed perceptual slot loudness and `< 110 Hz` excess-sub balance (`measure_perceptual_slot_loudness`) before rendering.
- Generate the non-destructive `.als` project and `build_manifest.json` with `set_build_als` (explicit four-band transition styles including `harmonic_weave`, `rotary_groove_blend`, `stem_handoff`, `melodic_cadence_handoff`, `isolator_dub_wash`, `chapter_breath`, `harmonic_echo_clear` / `echo_tail_breath`, `subdivision_pivot`, `breakbeat_quick_blend` and `tight_hat_breakbeat`, plus `staging_mode="hardlink"`, `phase_trim_sec`, `gap_before_beats`, `low_mid_carve_db`, `headroom_contour`, `sparse_intro_hold`, `metric_mod_indices`, third- and fourth-deck `aux_clips`, and automatic four-gate `validate_als_integrity` checks).
- Stage transition-window audition manifests (supporting `master_only=True` bounces and `reconcile_als=True` edited-`.als` clip/tempo XML reconciliation, plus opt-in rough previews or single-pass formant-preserved `staging_mode="open_master"` `-18.0 dBFS` RMS / `-1.50 dBFS` ceiling full-set audition renders) with `set_audition_plan`, run single-hash multi-cue diagnostics (`master_render_sha256`-verified on `master_only=True`) and branch diffs with `set_audition_review`, audit multi-slice overlap chroma, 3rd/4th-deck slice consonance and deck speed continuity with `audit_complex_set_execution`, run rhythm-profile-aware five-axis post-render verification (`four_on_floor`, `auto`, `broken_2step`, `halftime_beat3`, `amen_jungle`, `ambient_beatless`) with `set_render_audit`, audit finished master/stem bounces end to end with `verify_render_delivery`, and package non-overwriting `.cue`, `_TRACKLIST.md` and optional FLAC/320k MP3 deliverables with `set_export_deliverables`. Keep saved `.als` intent, offline audition prints and human listening reports strictly separate.

