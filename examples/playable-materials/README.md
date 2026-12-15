# Prepare a playable sample kit

This example creates three distinct synthesized passages, assigns each passage a
numeric MIDI key, and exports an original trigger pattern and an editable
variation. It also imports an independently authored pitched phrase and uses the
existing MIDI editor to transpose it one octave while locking timing and dynamics.
It runs offline and does not open a DAW, install a plugin, or manufacture a performance.

Use an environment with Pocket and its `midi` extra already installed. From the
repository root, choose a destination that does not exist:

```sh
python examples/playable-materials/example.py prepare /tmp/pocket-playable-demo
```

The result contains two complete sample packages, two pitched MIDI files, a local
artifact store, and exact provider inputs and receipts. The sample patterns use
100 BPM and eight quarter notes. Keys 36, 37, and 38 select the low, bright, and
chord zones on channel 1. These numbers select recordings, not inferred pitches.
All three zones use one-shot playback, restart retrigger, no choke group, and
fixed receiver volume with velocity-to-volume at 0%. Trigger velocities remain in
the editable material and MIDI. The Ableton export refuses linear velocity
bindings because native measurements disproved the proposed 100% mapping.
Set Snap off as required by the package. Native checks found that Snap could
cut the source tail despite unchanged visible bounds. Fixed-volume gain and
playback still require separate native qualification.

The source has 72,000 mono PCM16 frames at 48 kHz. Each zone contains 24,000 frames.
The synthesis explicitly includes an envelope in the source. Export adds no
fades, gain, normalization, warp, resampling, or pitch shift. The variation delays
one bright trigger by 1/8 quarter note and adds another at 3.5 quarter notes.
The original material and original source remain available.

Each `*-input.json` can be supplied directly to its provider's CLI command. For
example, use `pocket sample-material-query --spec query.json` with a `query.json`
containing `store_root` and the returned `material` handle. MCP uses the same
underscore provider names and named inputs. Python calls, CLI calls, and MCP calls
share public providers. Repeating a completed request with unchanged inputs
verifies its artifacts. A changed output destination requires a new request ID.

Read [the loading and round-trip guide](../../docs/playable-materials.md) before
opening the kit in Live. Each package contains `README.txt`, `mapping.json`,
`receiver-settings.json`, `loss-report.json`, and `manifest.json`. Those files
specify the receiver and mapping; a prepared package has no native acceptance.

## Retain an actual recorded clip

After playing and recording a variation in Live, export that recorded clip as a
new MIDI file. Keep the original clip and save a new host project with its media.
Then run the explicit import action:

```sh
python examples/playable-materials/example.py import-take \
    /tmp/pocket-playable-demo /path/to/your-recorded-clip.mid \
    --actor 'Your name' --statement 'I recorded this clip through this sample kit.'
```

The action retains the received MIDI bytes and ordered events, maps the selected
notes' exact key and channel back to the original zones, and exports a new package.
It does not quantize, rebase the phrase, or infer arrangement or wall-clock timing.
Each invocation writes a new take directory. The original report stays unchanged.
A MIDI clip export establishes final clip content; it cannot establish the
complete history of controller gestures, transport changes, or loop occurrences.

By default, the recipe selects the imported material's notes. To choose a smaller
phrase, query its material with `material_query(query="events")` and repeat
`--note-id` with the exact note IDs. Selection retains the original clip coordinates.
The sample parent's eight-quarter-note length and 100 BPM remain the realization
clock. Notes outside that length fail. Longer takes need an explicitly longer
sample pattern through `sample_material_replace_pattern` before extraction.

If extraction refuses a projection loss, inspect the retained take and receipt.
Only after deciding that the loss is acceptable, repeat with the reported exact
`--approve-loss` values. Supported values are `non_note_events_not_realized` and
`release_velocity_not_realized`. Tempo, meter, controllers, and SysEx remain in the
parent take; the sample-trigger package does not replay those events. Approval
never deletes them. The recipe does not approve losses automatically.

Replay the new package through the same instrument. Record native checks,
actual playing, and the music maker's listening decision separately. A successful
Python run closes only offline preparation.
