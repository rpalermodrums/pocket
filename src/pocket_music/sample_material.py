# SPDX-License-Identifier: AGPL-3.0-only
"""Source-bound sample triggers and complete, manually loaded receiver packages.

Keys select zones here; they never represent inferred musical pitch. Preparation
is offline and does not establish a qualified native instrument or listening.
"""
from __future__ import annotations

import copy
import hashlib
import io
import math
import os
from pathlib import Path

import numpy as np
import soundfile as sf

from .artifact_store import canonical_bytes, digest, put_bytes, put_record, read_bytes, read_record, receipt, run_request
from .errors import PocketError
from .material import integer, qn, rational

SCHEMA = 'pocket.sample-material/v1'
TREATMENTS = {'gain_db': 0, 'fade_in_frames': 0, 'fade_out_frames': 0,
              'resample': False, 'warp': False, 'transpose_semitones': 0}
SOURCE_FIELDS = {'id', 'audio', 'sample_rate', 'frames', 'channels', 'subtype'}


def _fields(value, fields, label):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise PocketError(f'{label} requires exactly: {", ".join(sorted(fields))}')


def _name(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise PocketError(f'{label} must be nonempty text up to 240 characters')


def _attribution(value):
    if not isinstance(value, dict) or not isinstance(value.get('actor'), str) or not value['actor'].strip():
        raise PocketError('Attribution requires a nonempty actor')
    canonical_bytes(value)


def _decode(payload):
    try:
        with sf.SoundFile(io.BytesIO(payload)) as audio:
            if audio.format not in {'WAV', 'WAVEX'} or audio.subtype not in {
                    'PCM_16', 'PCM_24', 'PCM_32', 'FLOAT', 'DOUBLE'}:
                raise PocketError('Sample sources require lossless PCM16/24/32 or float WAV')
            info = {'sample_rate': audio.samplerate, 'frames': audio.frames,
                    'channels': audio.channels, 'subtype': audio.subtype}
            samples = audio.read(dtype='float64', always_2d=True)
    except (RuntimeError, OSError) as error:
        raise PocketError(f'Cannot decode sample source: {error}') from error
    if len(samples) != info['frames'] or not len(samples) or not np.isfinite(samples).all():
        raise PocketError('Source must contain complete finite audio')
    return info, samples


def _revision(record):
    return digest({key: value for key, value in record.items() if key != 'revision_sha256'})


def _finalize(record):
    result = copy.deepcopy(record)
    result['revision_sha256'] = _revision(result)
    return validate_sample_material(result)


def validate_sample_material(record):
    _fields(record, {'schema', 'revision_sha256', 'parent_revision', 'sources', 'zones', 'bindings',
                     'pattern', 'attribution', 'treatments'}, 'Sample material')
    canonical_bytes(record)
    if record['schema'] != SCHEMA or record['revision_sha256'] != _revision(record):
        raise PocketError('Sample material schema or revision mismatch')
    if record['parent_revision'] is not None and (not isinstance(record['parent_revision'], str)
            or len(record['parent_revision']) != 64 or any(c not in '0123456789abcdef' for c in record['parent_revision'])):
        raise PocketError('Parent revision must be SHA-256 or null')
    # Type-sensitive comparison refuses False standing in for 0 in explicit treatments.
    if canonical_bytes(record['treatments']) != canonical_bytes(TREATMENTS):
        raise PocketError('This profile requires explicit unchanged gain/fade/rate/warp/tuning treatments')
    _attribution(record['attribution'])
    indexes = {}
    for field in ('sources', 'zones', 'bindings'):
        rows = record[field]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
            raise PocketError(f'{field} requires 1–128 rows')
        key = 'zone_id' if field == 'bindings' else 'id'
        for row in rows:
            if not isinstance(row, dict):
                raise PocketError(f'{field} row must be an object')
            _name(row.get(key), field + ' ID')
        indexes[field] = {row[key]: row for row in rows}
        if len(indexes[field]) != len(rows):
            raise PocketError(f'Duplicate {field} IDs')
    for source in record['sources']:
        _fields(source, SOURCE_FIELDS, 'Retained source')
        for field in ('sample_rate', 'frames', 'channels'):
            integer(source[field], field, 1)
        if source['subtype'] not in ('PCM_16', 'PCM_24', 'PCM_32', 'FLOAT', 'DOUBLE'):
            raise PocketError('Unsupported source subtype')
        handle = source['audio']
        _fields(handle, {'schema', 'artifact_uri', 'artifact_schema', 'sha256'}, 'Source artifact handle')
        if handle['schema'] != 'pocket.artifact-handle/v1' or handle['artifact_schema'] != 'pocket.sample-source-wav/v1':
            raise PocketError('Source requires a retained WAV artifact')
    for zone in record['zones']:
        _fields(zone, {'id', 'source_id', 'start_frame', 'end_frame'}, 'Zone')
        _name(zone['source_id'], 'zone source ID')
        if zone['source_id'] not in indexes['sources']:
            raise PocketError('Zone source is unresolved')
        start = integer(zone['start_frame'], 'zone start', 0)
        end = integer(zone['end_frame'], 'zone end', 1)
        if not start < end <= indexes['sources'][zone['source_id']]['frames']:
            raise PocketError('Zone requires an exact nonempty in-source frame interval')
    keys = set()
    if set(indexes['bindings']) != set(indexes['zones']):
        raise PocketError('Every zone requires exactly one key binding')
    for binding in record['bindings']:
        _fields(binding, {'zone_id', 'key', 'channel', 'playback', 'choke_group', 'retrigger', 'velocity'}, 'Binding')
        key = (integer(binding['channel'], 'channel', 1, 16), integer(binding['key'], 'trigger key', 0, 127))
        if key in keys:
            raise PocketError('Trigger channel/key bindings must be unique')
        keys.add(key)
        if binding['playback'] not in ('one_shot', 'gated') or binding['retrigger'] != 'restart':
            raise PocketError('Bindings require one_shot/gated playback and restart retrigger')
        if binding['velocity'] not in ('fixed', 'linear'):
            raise PocketError('Velocity must be fixed or linear')
        if binding['choke_group'] is not None:
            integer(binding['choke_group'], 'choke group', 1, 16)
    pattern = record['pattern']
    _fields(pattern, {'length_qn', 'tempo_bpm', 'triggers'}, 'Trigger pattern')
    length = rational(pattern['length_qn'])
    if length <= 0:
        raise PocketError('Pattern length must be positive')
    bpm = pattern['tempo_bpm']
    if isinstance(bpm, bool) or not isinstance(bpm, (float, int)) or not math.isfinite(bpm) or not 20 <= bpm <= 400:
        raise PocketError('Pattern tempo must be a finite 20–400 BPM')
    triggers = pattern['triggers']
    if not isinstance(triggers, list) or len(triggers) > 100000:
        raise PocketError('Pattern requires at most 100000 triggers')
    ids = set()
    for trigger in triggers:
        _fields(trigger, {'id', 'zone_id', 'onset_qn', 'duration_qn', 'velocity'}, 'Trigger')
        _name(trigger['id'], 'trigger ID')
        _name(trigger['zone_id'], 'trigger zone ID')
        if trigger['id'] in ids or trigger['zone_id'] not in indexes['zones']:
            raise PocketError('Trigger IDs must be unique and zones resolved')
        ids.add(trigger['id'])
        onset, duration = rational(trigger['onset_qn']), rational(trigger['duration_qn'])
        if onset < 0 or duration <= 0 or onset + duration > length:
            raise PocketError('Trigger onset/gate must fit the declared pattern without cropping')
        integer(trigger['velocity'], 'trigger velocity', 1, 127)
    # Overlapping same-key gates have ambiguous note-off ownership in MIDI 1.
    for zone_id in indexes['zones']:
        ordered = sorted((rational(t['onset_qn']), rational(t['onset_qn']) + rational(t['duration_qn']))
                         for t in triggers if t['zone_id'] == zone_id)
        if any(right[0] < left[1] for left, right in zip(ordered, ordered[1:])):
            raise PocketError('Overlapping same-key gates are ambiguous; shorten gates explicitly')
    return record


def load_sample_material(material: dict, store_root: str) -> dict:
    if not isinstance(material, dict):
        raise PocketError('material must be a sample material record or artifact handle')
    record = read_record(material, store_root, SCHEMA) if material.get('schema') == 'pocket.artifact-handle/v1' else copy.deepcopy(material)
    validate_sample_material(record)
    for source in record['sources']:
        info, _ = _decode(read_bytes(source['audio'], store_root))
        if any(info[field] != source[field] for field in info):
            raise PocketError('Retained audio metadata disagrees with source bytes')
    return record


def sample_material_create(store_root: str, request_id: str, sources: list[dict], zones: list[dict],
                           bindings: list[dict], pattern: dict, attribution: dict) -> dict:
    """Retain exact WAV sources and publish independently editable zone triggers."""
    if not isinstance(sources, list) or not 1 <= len(sources) <= 128:
        raise PocketError('sources requires 1–128 explicit WAV sources')
    retained = []
    for source in sources:
        _fields(source, {'id', 'path', 'sha256'}, 'Source')
        _name(source['id'], 'source ID')
        if not isinstance(source['path'], str) or not source['path']:
            raise PocketError('Source path must be explicit')
        try:
            path = Path(source['path']).expanduser()
            if path.stat().st_size > 512 * 1024 * 1024:
                raise PocketError('Source exceeds the 512 MiB offline sample bound')
            payload = path.read_bytes()
        except OSError as error:
            raise PocketError(f'Cannot retain sample source: {error}') from error
        if hashlib.sha256(payload).hexdigest() != source['sha256']:
            raise PocketError('Source bytes do not match the expected SHA-256')
        info, _ = _decode(payload)
        retained.append({'id': source['id'], 'audio': put_bytes(payload, store_root, 'source.wav',
                                                               'pocket.sample-source-wav/v1'), **info})
    record = _finalize({'schema': SCHEMA, 'parent_revision': None, 'sources': retained,
                        'zones': zones, 'bindings': bindings, 'pattern': pattern,
                        'attribution': attribution, 'treatments': TREATMENTS})
    def work():
        return receipt(request_id, artifacts={'material': put_record(record, store_root)},
                       change_summary={'zones': len(zones), 'triggers': len(pattern['triggers'])},
                       coverage={'key_semantics': 'zone_selector', 'native_playability': 'unverified'},
                       uncertainty=['No native loading, performance or listening is established.'])
    return run_request(store_root, request_id, 'sample_material_create',
                       {'sources': sources, 'record': record}, work)


def sample_material_query(material: dict, store_root: str) -> dict:
    """Return a verified sample material, including exact source frame coordinates."""
    record = load_sample_material(material, store_root)
    return receipt(sample_material=record, coverage={'native_playability': 'unverified'})


def sample_material_replace_pattern(material: dict, store_root: str, request_id: str,
                                    pattern: dict, attribution: dict) -> dict:
    """Retain zones and original source bytes while publishing a new trigger revision."""
    before = load_sample_material(material, store_root)
    after = _finalize({**before, 'parent_revision': before['revision_sha256'],
                       'pattern': pattern, 'attribution': attribution})
    return run_request(store_root, request_id, 'sample_material_replace_pattern',
                       {'material': material, 'pattern': pattern, 'attribution': attribution},
                       lambda: receipt(request_id, artifacts={'material': put_record(after, store_root)},
                                       change_summary={'parent_revision': before['revision_sha256']},
                                       coverage={'key_semantics': 'zone_selector', 'native_playability': 'unverified'}))


def sample_material_transform(material: dict, store_root: str, request_id: str,
                              expected_revision: str, operations: list[dict], attribution: dict) -> dict:
    """Shift, duplicate, delete or reassign explicitly selected trigger IDs; never quantize."""
    before = load_sample_material(material, store_root)
    if expected_revision != before['revision_sha256']:
        raise PocketError('Stale sample material revision')
    if not isinstance(operations, list) or not 1 <= len(operations) <= 128:
        raise PocketError('operations requires 1–128 bounded trigger edits')
    pattern = copy.deepcopy(before['pattern'])
    for index, operation in enumerate(operations):
        kind = operation.get('kind') if isinstance(operation, dict) else None
        fields = {'shift': {'amount_qn'}, 'duplicate': {'amount_qn'}, 'delete': set(), 'reassign': {'zone_id'}}
        if not isinstance(kind, str) or kind not in fields:
            raise PocketError('Unsupported sample trigger operation')
        _fields(operation, {'kind', 'trigger_ids'} | fields[kind], 'Operation')
        selected = operation['trigger_ids']
        if not isinstance(selected, list) or not selected or any(not isinstance(s, str) for s in selected) or len(set(selected)) != len(selected):
            raise PocketError('Trigger selection must contain unique IDs')
        by_id = {trigger['id']: trigger for trigger in pattern['triggers']}
        if any(trigger_id not in by_id for trigger_id in selected):
            raise PocketError('Unresolved selected trigger ID')
        if kind == 'delete':
            pattern['triggers'] = [t for t in pattern['triggers'] if t['id'] not in selected]
        else:
            for trigger_id in selected:
                row = by_id[trigger_id]
                if kind == 'duplicate':
                    row = copy.deepcopy(row)
                    row['id'] = 'trigger:' + digest([before['revision_sha256'], operations, index, trigger_id])[:32]
                    pattern['triggers'].append(row)
                if kind in {'shift', 'duplicate'}:
                    row['onset_qn'] = qn(rational(row['onset_qn']) + rational(operation['amount_qn']))
                else:
                    row['zone_id'] = operation['zone_id']
    after = _finalize({**before, 'parent_revision': before['revision_sha256'], 'pattern': pattern,
                       'attribution': attribution})
    return run_request(store_root, request_id, 'sample_material_transform',
                       {'material': material, 'expected_revision': expected_revision,
                        'operations': operations, 'attribution': attribution},
                       lambda: receipt(request_id, artifacts={'material': put_record(after, store_root)},
                                       change_summary={'parent_revision': before['revision_sha256'],
                                                       'triggers': len(pattern['triggers'])}))


def _trigger_midi(record):
    from .midi_io import _mido
    mido = _mido()
    pattern = record['pattern']
    times = [rational(pattern['length_qn'])] + [rational(t[f]) for t in pattern['triggers'] for f in ('onset_qn', 'duration_qn')]
    required_ppq = math.lcm(*(time.denominator for time in times))
    preferred_ppq = math.lcm(480, required_ppq)
    ppq = preferred_ppq if preferred_ppq <= 32767 else required_ppq
    if ppq > 32767:
        raise PocketError('Exact trigger timing exceeds SMF PPQ; no implicit quantization is permitted')
    tempo = mido.bpm2tempo(pattern['tempo_bpm'])
    # MIDI tempo has integer microseconds; retain the authored BPM in the manifest.
    midi = mido.MidiFile(type=0, ticks_per_beat=ppq)
    track = mido.MidiTrack()
    midi.tracks.append(track)
    track.append(mido.MetaMessage('set_tempo', tempo=tempo, time=0))
    bindings = {b['zone_id']: b for b in record['bindings']}
    events = []
    for trigger in pattern['triggers']:
        binding = bindings[trigger['zone_id']]
        start = int(rational(trigger['onset_qn']) * ppq)
        end = int((rational(trigger['onset_qn']) + rational(trigger['duration_qn'])) * ppq)
        for tick, priority, kind, velocity in ((start, 1, 'note_on', trigger['velocity']), (end, 0, 'note_off', 0)):
            events.append((tick, priority, mido.Message(kind, channel=binding['channel'] - 1,
                                                      note=binding['key'], velocity=velocity)))
    last = 0
    for tick, _, message in sorted(events, key=lambda event: (event[0], event[1])):
        track.append(message.copy(time=tick - last))
        last = tick
    track.append(mido.MetaMessage('end_of_track', time=int(rational(pattern['length_qn']) * ppq) - last))
    output = io.BytesIO()
    midi.save(file=output)
    return output.getvalue(), ppq, tempo


def _receiver_settings(record, receiver_profile):
    _fields(receiver_profile, {'kind', 'host_version'}, 'Receiver profile')
    if receiver_profile['kind'] != 'ableton_drum_rack_manual':
        raise PocketError('Only the manually loaded Ableton Drum Rack receiver profile is supported')
    _name(receiver_profile['host_version'], 'host version')
    if any(binding['velocity'] != 'fixed' for binding in record['bindings']):
        raise PocketError('Manual Ableton receiver supports fixed velocity only; native 100% velocity-to-volume '
                          'does not realize linear amplitude. Retain linear intent in material for another receiver.')
    # A Drum Rack receives one channel; a single pad uses one Simpler instance.
    if len({b['channel'] for b in record['bindings']}) != 1:
        raise PocketError('Manual Drum Rack profile requires one explicit MIDI channel')
    if any(s['channels'] > 2 for s in record['sources']):
        raise PocketError('Manual Simpler profile supports mono or stereo sources only')
    return {'schema': 'pocket.sample-receiver-settings/v1', 'receiver_profile': receiver_profile,
            'qualification': 'unverified', 'instances': len(record['bindings']),
            'required': {'one_simpler_per_zone': True, 'simpler_mode': 'One-Shot',
                         'warp': False, 'snap': False, 'transpose_semitones': 0, 'detune_cents': 0,
                         'filter': False, 'lfo': False, 'volume_db': 0,
                         'sample_start': 'first_frame', 'sample_end': 'last_frame_exclusive',
                         'fade_in': 0, 'fade_out': 0, 'chain_volume_db': 0,
                         'pan': 0, 'send_levels': 0, 'track_volume_db': 0,
                         'track_effects': [], 'master_effects': [],
                         'per_pad_polyphony': 1, 'retrigger': 'restart'},
            'bindings': [{**b, 'gate_mode': 'Trigger' if b['playback'] == 'one_shot' else 'Gate',
                          'velocity_to_volume_percent': 0,
                          'receive_key': b['key'], 'play_key': 60} for b in record['bindings']],
            'unknowns': ['Actual host playback/gate/choke/velocity behavior requires native qualification.',
                         'Fixed velocity-to-volume at 0% still requires native gain and playback qualification.',
                         'Native active-voice restart may smooth or delay audio; MIDI times do not promise an instantaneous sample-exact splice.']}


def playable_export(material: dict, store_root: str, request_id: str, output_dir: str,
                    receiver_profile: dict) -> dict:
    """Export verified source WAVs, exact slices, triggers, settings and explicit losses.

    The manual receiver recipe is complete preparation. Native qualification and
    musician acceptance must be obtained separately on the named installed host.
    """
    record = load_sample_material(material, store_root)
    settings = _receiver_settings(record, receiver_profile)
    midi, ppq, tempo = _trigger_midi(record)
    if not isinstance(output_dir, str) or not output_dir:
        raise PocketError('output_dir must be explicit')
    destination = Path(output_dir).expanduser().absolute()
    if any(path.is_symlink() for path in (destination, *destination.parents)):
        raise PocketError('Package output paths must not use symlinks')
    def work():
        if destination.exists():
            raise PocketError('Package destination already exists; exports never overwrite')
        files = {}
        sources = {}
        for index, source in enumerate(record['sources']):
            payload = read_bytes(source['audio'], store_root)
            sources[source['id']] = _decode(payload)[1]
            files[f'sources/source-{index + 1}.wav'] = payload
        mapping = []
        bindings = {b['zone_id']: b for b in record['bindings']}
        by_source = {s['id']: s for s in record['sources']}
        for index, zone in enumerate(record['zones']):
            source = by_source[zone['source_id']]
            samples = sources[zone['source_id']][zone['start_frame']:zone['end_frame']]
            output = io.BytesIO()
            sf.write(output, samples, source['sample_rate'], format='WAV', subtype=source['subtype'])
            payload = output.getvalue()
            decoded_info, decoded = _decode(payload)
            if not np.array_equal(decoded, samples) or decoded_info['sample_rate'] != source['sample_rate']:
                raise PocketError('Slice encoding changed source samples or sample rate')
            name = f'media/zone-{index + 1}.wav'
            files[name] = payload
            mapping.append({**zone, **bindings[zone['id']], 'media': name,
                            'source_sha256': source['audio']['sha256'],
                            'media_sha256': hashlib.sha256(payload).hexdigest(),
                            'sample_rate': source['sample_rate'], 'channels': source['channels'],
                            'frames': len(samples)})
        files['sample-material.json'] = canonical_bytes(record)
        files['triggers.mid'] = midi
        files['mapping.json'] = canonical_bytes({'schema': 'pocket.sample-key-map/v1',
                                                  'key_semantics': 'zone_selector', 'zones': mapping})
        files['receiver-settings.json'] = canonical_bytes(settings)
        losses = []
        realized_bpm = 60000000 / tempo
        if realized_bpm != record['pattern']['tempo_bpm']:
            losses.append({'kind': 'smf_integer_microsecond_tempo', 'authored_bpm': record['pattern']['tempo_bpm'],
                           'encoded_microseconds_per_qn': tempo, 'realized_bpm': realized_bpm,
                           'effect': 'Trigger quarter-note positions and gates remain exact; set host tempo explicitly.'})
        files['loss-report.json'] = canonical_bytes({'schema': 'pocket.playable-loss-report/v1',
                                                     'losses': losses, 'timing_ppq': ppq,
                                                     'audio_sample_changes': False,
                                                     'native_qualification': 'unverified',
                                                     'host_load': 'manual', 'musical_acceptance': 'not_requested'})
        files['README.txt'] = _instructions(mapping).encode('utf-8')
        manifest = {'schema': 'pocket.playable-package/v1', 'material': material,
                    'material_revision': record['revision_sha256'], 'receiver': receiver_profile,
                    'tempo_bpm': record['pattern']['tempo_bpm'],
                    'source_files': {s['id']: f'sources/source-{i + 1}.wav'
                                     for i, s in enumerate(record['sources'])},
                    'qualification': 'unverified', 'treatments': TREATMENTS,
                    'files': {name: put_bytes(payload, store_root, Path(name).name,
                                              'pocket.playable-package-file/v1') for name, payload in files.items()}}
        files['manifest.json'] = canonical_bytes(manifest)
        # A fresh destination directory is reserved exclusively. On failure retain
        # the partial package and failed journal; never guess that it is complete.
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            destination.mkdir()
            for name, payload in files.items():
                output = destination / name
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open('xb') as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError as error:
            raise PocketError(f'Package publication failed; inspect retained destination: {error}') from error
        return receipt(request_id, artifacts={'package': put_record(manifest, store_root)},
                       output_dir=str(destination), coverage={'media': 'verified_exact_samples',
                        'key_semantics': 'zone_selector', 'native_playability': 'unverified',
                        'performance': 'not_observed', 'musical_acceptance': 'not_requested'},
                       warnings=[loss['effect'] for loss in losses], next_actions=['Load and qualify the declared receiver in the host.'])
    result = run_request(store_root, request_id, 'playable_export',
                         {'material': material, 'output_dir': str(destination), 'receiver_profile': receiver_profile}, work)
    manifest = read_record(result['artifacts']['package'], store_root, 'pocket.playable-package/v1')
    for name, handle in manifest['files'].items():
        path = destination / name
        if path.is_symlink() or any(p.is_symlink() for p in path.parents):
            raise PocketError('Package files must not use symlinks')
        try:
            payload = path.read_bytes()
        except OSError as error:
            raise PocketError(f'Package file is missing: {name}') from error
        if hashlib.sha256(payload).hexdigest() != handle['sha256']:
            raise PocketError(f'Package file integrity mismatch: {name}')
    if (destination / 'manifest.json').is_symlink():
        raise PocketError('Package manifest must not use symlinks')
    if (destination / 'manifest.json').read_bytes() != canonical_bytes(manifest):
        raise PocketError('Package manifest integrity mismatch')
    return result


def _instructions(mapping):
    lines = ['Pocket source-bound sample kit — prepared; native qualification unverified.', '',
             'Coordinate ownership of Live before opening a fresh set. Do not replace an active project.',
             'Create one MIDI track and an empty Drum Rack. Each zone needs its own Simpler.',
             'Use the numeric receive keys below; octave names differ across applications.',
             'Set the Drum Rack track input channel to the declared channel.',
             'Load each media file into the corresponding pad/Simpler; set its outgoing play key to 60.',
             'Apply receiver-settings.json explicitly, including each pad gate/velocity/choke setting.',
             'Turn Snap off to preserve the declared source boundaries. Do not use automatic warp, fades, normalization, tuning or added effects.',
             'Import triggers.mid onto that same track. Set host tempo from sample-material.json pattern.tempo_bpm.', '',
             *[f"Zone {m['id']}: {m['media']} → channel {m['channel']}, key {m['key']}; "
               f"{m['playback']}, {m['velocity']} velocity, choke {m['choke_group']}." for m in mapping], '',
             'Verify all pads separately, then gates, velocity, retrigger and choke groups.',
             'Test a tempo change with warp disabled; pitches and zone lengths should remain unchanged.',
             'Save as a NEW project and Collect All and Save. Reopen and verify dependencies and playback.',
             'Let the musician improvise and record MIDI in Live; preserve the original clip.',
             'Export the recorded clip as MIDI and import it as retained performance evidence.',
             'A saved clip is a final snapshot, not proof of the whole history of performed gestures.',
             'Files and settings do not establish actual playback or musical acceptance.']
    return '\n'.join(lines) + '\n'
