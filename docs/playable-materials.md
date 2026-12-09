# Play sample zones and keep a variation

> **In brief.** Cut exact passages from a recording into pad triggers, edit the
> trigger pattern without altering the source audio, and export a self-contained
> package to load manually into Ableton Live. You can also import a recorded MIDI
> clip and turn a selected phrase back into triggers.
>
> **You need** local WAV audio, and Ableton Live only if you load and record
> the exported kit.

Pocket prepares exact sample zones, editable trigger patterns, and complete
packages for manual loading into Ableton Live. You can retain an exported MIDI
take and turn a selected phrase back into sample triggers. Native playback and
musical acceptance require separate checks in the host.

A sample trigger chooses a recording zone. Its MIDI key is a pad address, not a
claim about the recording's pitch. [Pitched MIDI material](midi.md) remains a
separate path for notes you supply or author. [Key ideas](concepts.md) explains
source frames, musical time, immutable materials, and listening evidence.

## Prepare the material

Run [the executable example](../examples/playable-materials/README.md) in a new
output directory. It synthesizes three passages, exports two sample packages, and
transposes an independently authored pitched phrase through the existing editor.
The original source and pattern remain intact. No transcription model is needed.

Use `sample_material_create` for exact source-frame zones and explicit key,
channel, playback, choke, retrigger, and velocity bindings. Query the returned
handle with `sample_material_query`. Pass the returned `revision_sha256` to
`sample_material_transform` when shifting, duplicating, deleting, or reassigning
triggers, or use `sample_material_replace_pattern` to retain the exact zones and
original source bytes while publishing a fresh trigger pattern revision. Export
each chosen revision with `playable_export` into a new directory.
A trigger's gate stays distinct from the recording's duration in one-shot mode.

These public functions also have CLI commands with hyphenated names and MCP tools
with the same underscore names. The example retains exact input JSON for separate
calls. Providers accept explicit handles and stores; no selected session or hidden
conversation state is required.

Each package retains sources, exact slices, `triggers.mid`, the source material,
`mapping.json`, `receiver-settings.json`, a loss report, and a file manifest.
The receiver profile names the target Live build and manual Drum Rack recipe.
Its qualification remains `unverified` until an actual native check is retained.
Generated files alone do not establish a playable instrument.

## Load a fresh receiver in Live

Coordinate ownership of the running Live instance before opening a set. Use a
new project so another music maker's active work remains available. The initial
receiver recipe targets Live 12.4.7 and uses one Simpler per zone in a Drum Rack.
The [Live rack manual](https://www.ableton.com/en/live-manual/12/instrument-drum-and-effect-racks/)
describes receive keys, play keys, and choke groups. The
[Live instrument reference](https://www.ableton.com/en/live-manual/12/live-instrument-reference/)
describes Simpler's One-Shot, Trigger, Gate, and Warp behavior.

1. Create one MIDI track and an empty Drum Rack. Set the track's input channel to
   the declared package channel. Use numeric MIDI keys because octave labels vary.
2. Load each `media/zone-N.wav` into its own pad's Simpler. Match each pad's receive
   key to `mapping.json`. Set its play key to 60 as declared by this receiver recipe.
3. Set each Simpler to **One-Shot**. Apply the declared **Trigger** or **Gate** mode,
   choke group, retrigger, and voice settings from `receiver-settings.json`.
4. Turn Warp and Snap off so the host does not adjust the source boundaries.
   Apply the declared sample bounds, tuning, gain, fades, filter,
   LFO, pan, sends, and effects settings explicitly. Default host settings do not
   establish compliance with the package.
5. Set velocity-to-volume to 0% for fixed receiver volume. The Ableton export
   refuses linear velocity bindings. Native measurements disproved the proposed
   100% mapping to linear amplitude. Trigger velocities remain editable, but this
   receiver does not use them to change volume. Qualify fixed-volume gain separately.
6. Import `triggers.mid` onto that same track. Set Live's tempo from the sample
   material's `pattern.tempo_bpm`. Preserve the imported clip as the original.

The pitched MIDI example needs its own instrument track. Its octave transform
changes musical pitch; applying that transform to sample-trigger keys would
select different zones.

## Check the instrument before recording

Retain the exact host build and saved project beside your private acceptance
record. Check the following behaviors in that project:

- Play each key separately and confirm the intended complete zone sounds.
- Play soft and hard attacks. Check that fixed-volume playback stays at the same
  level. Measure gain separately from deciding whether the response feels useful.
- Release a key early and compare the result with the declared Trigger or Gate
  behavior. Retrigger the same key before its zone ends and check restart behavior.
- Overlap different keys and check the declared choke behavior. A null choke group
  must allow independent zones to continue.
- Change tempo with Warp off. Check that source pitch and each one-shot zone's
  duration stay fixed while trigger spacing follows the host tempo.
- Save a new project with **Collect All and Save**, reopen it, and check every pad,
  dependency, and imported clip again.

Keep technical observations separate from actual human playing and listening.
An audible response alone does not establish the exact velocity, choke, gate, or
save/reopen contract.

The trigger timeline records requested MIDI times. A sampler can smooth or delay
an active voice restart; the `restart` binding does not promise an instantaneous,
sample-exact audio splice. Retain measured receiver behavior separately from the
unchanged trigger times and source slices.

## Record and recover an editable phrase

Let Live and the music maker's controller handle playback and MIDI recording.
Duplicate the original clip before improvising. Record a variation, preserve it,
and export its MIDI into a new file. Keep audio or saved project evidence as
separate files when available. Baste remains read-only and is not the recorder.

Use `performance_import` with the MIDI path, expected SHA-256, explicit
`recorded_clip_export` evidence kind, declared gaps, and attribution. Choose
`clock_mapping={"kind":"clip_local_only"}` unless you have evidence for a declared
arrangement origin. A declared origin still does not calibrate wall-clock timing.

Query the returned material with `material_query`, then pass its exact selection
to `performance_extract`. Choose `interpretation.kind="sample_triggers"` and the
original sample-material handle. Key and channel must match a declared binding.
The result preserves selected onsets, gates, velocities, source zones, and take
lineage without automatic quantization or phrase rebasing. The parent's tempo and
pattern length remain explicit. Out-of-range triggers fail rather than crop.

Inspect any requested loss approval. Non-note events and release velocity cannot
all enter the trigger profile. Explicitly approved projection keeps their original
bytes in the parent take while recording the loss in extraction evidence.
`interpretation.kind="pitched_notes"` provides the independent ordinary-note path
and retains the existing editor's provenance and controller guards.

Export the extracted sample material into another package. Load its trigger MIDI
onto the same verified receiver, keeping the original and recorded clips.
Compare the phrases in context and record the music maker's bounded keep or change
decision. The package, host check, recorded performance, and musical decision are
four separate records. This workflow qualifies neither realtime agent scheduling
nor automatic Serum, Splice, or Serato Studio control.
