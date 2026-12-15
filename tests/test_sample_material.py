# SPDX-License-Identifier: AGPL-3.0-only
"""Source/zone identity and observable package behavior; no native claims."""
import copy
import hashlib
import io
import json

import numpy as np
import pytest
import soundfile as sf

from pocket_music.artifact_store import read_record
from pocket_music.errors import PocketError
from pocket_music.material import qn
from pocket_music.sample_material import (
    load_sample_material, playable_export, sample_material_create, sample_material_query,
    sample_material_replace_pattern, sample_material_transform,
)


@pytest.fixture
def kit(tmp_path):
    source = tmp_path / 'original.wav'
    samples = np.column_stack((np.linspace(-0.8, 0.8, 2400), np.linspace(0.7, -0.7, 2400)))
    sf.write(source, samples, 48000, subtype='PCM_24')
    payload = source.read_bytes()
    inputs = {'store_root': str(tmp_path / 'store'), 'request_id': 'create',
              'sources': [{'id': 'source', 'path': str(source), 'sha256': hashlib.sha256(payload).hexdigest()}],
              'zones': [{'id': f'zone-{i}', 'source_id': 'source', 'start_frame': i * 800,
                         'end_frame': (i + 1) * 800} for i in range(3)],
              'bindings': [{'zone_id': f'zone-{i}', 'key': 36 + i, 'channel': 10,
                            'playback': 'one_shot', 'choke_group': None, 'retrigger': 'restart',
                            'velocity': 'fixed'} for i in range(3)],
              'pattern': {'length_qn': 4, 'tempo_bpm': 120,
                          'triggers': [{'id': f't{i}', 'zone_id': f'zone-{i}',
                                        'onset_qn': qn(i + 1/8), 'duration_qn': qn(1/4), 'velocity': 80 + i}
                                       for i in range(3)]},
              'attribution': {'actor': 'test fixture'}}
    return inputs, source, tmp_path


def created(kit):
    inputs, _, _ = kit
    return sample_material_create(**inputs)['artifacts']['material']


def export(kit, material=None, request_id='export', destination='package'):
    inputs, _, tmp_path = kit
    return playable_export(material=material or created(kit), store_root=inputs['store_root'],
                           request_id=request_id, output_dir=str(tmp_path / destination),
                           receiver_profile={'kind': 'ableton_drum_rack_manual', 'host_version': '12.4.7'})


def test_complete_package_preserves_original_and_exact_zone_samples(kit):
    inputs, source, tmp_path = kit
    result = export(kit)
    package = tmp_path / 'package'
    assert result['coverage']['native_playability'] == 'unverified'
    assert (package / 'sources/source-1.wav').read_bytes() == source.read_bytes()
    original, rate = sf.read(source, dtype='float64', always_2d=True)
    mapping = json.loads((package / 'mapping.json').read_bytes())
    assert mapping['key_semantics'] == 'zone_selector'
    for index, zone in enumerate(mapping['zones']):
        samples, slice_rate = sf.read(package / zone['media'], dtype='float64', always_2d=True)
        assert rate == slice_rate == 48000
        np.testing.assert_array_equal(samples, original[index * 800:(index + 1) * 800])
        assert zone['frames'] == 800
        assert zone['key'] == 36 + index
    assert json.loads((package / 'sample-material.json').read_bytes())['pattern'] == inputs['pattern']
    assert json.loads((package / 'loss-report.json').read_bytes())['audio_sample_changes'] is False
    manifest = read_record(result['artifacts']['package'], inputs['store_root'])
    for filename, handle in manifest['files'].items():
        assert hashlib.sha256((package / filename).read_bytes()).hexdigest() == handle['sha256']


def test_trigger_midi_retains_microtiming_gates_and_zone_keys(kit):
    mido = pytest.importorskip('mido')
    _, _, tmp_path = kit
    export(kit)
    midi = mido.MidiFile(file=io.BytesIO((tmp_path / 'package/triggers.mid').read_bytes()))
    tick = 0
    actual = []
    for message in midi.tracks[0]:
        tick += message.time
        if message.type in {'note_on', 'note_off'}:
            actual.append((message.type, message.note, message.channel + 1, tick / midi.ticks_per_beat))
    assert actual == [('note_on', 36, 10, 0.125), ('note_off', 36, 10, 0.375),
                      ('note_on', 37, 10, 1.125), ('note_off', 37, 10, 1.375),
                      ('note_on', 38, 10, 2.125), ('note_off', 38, 10, 2.375)]
    assert tick / midi.ticks_per_beat == 4


def test_source_identity_not_filename_and_retained_source_survives_original_change(kit):
    inputs, source, _ = kit
    handle = created(kit)
    source.write_bytes(b'changed')
    assert sample_material_query(handle, inputs['store_root'])['sample_material']['sources'][0]['frames'] == 2400
    with pytest.raises(PocketError, match='SHA-256'):
        sample_material_create(**{**inputs, 'request_id': 'new-attempt'})


@pytest.mark.parametrize('mutation,message', [
    (lambda i: i['zones'][0].update(start_frame=-1), 'zone start'),
    (lambda i: i['zones'][0].update(end_frame=2401), 'frame interval'),
    (lambda i: i['bindings'][1].update(key=36), 'unique'),
    (lambda i: i['bindings'][0].update(key=True), 'integer'),
    (lambda i: i['bindings'][0].update(playback='pitched'), 'playback'),
    (lambda i: i['pattern']['triggers'][0].update(onset_qn={'n': 1, 'd': 0}), 'denominator'),
    (lambda i: i['pattern']['triggers'][0].update(duration_qn=5), 'without cropping'),
    (lambda i: i['pattern']['triggers'][0].update(pitch=60), 'exactly'),
    (lambda i: i['zones'][0].update(fade_in_frames=10), 'exactly'),
    (lambda i: i['pattern']['triggers'].append(dict(i['pattern']['triggers'][0], id='overlap')), 'Overlapping'),
])
def test_invalid_sources_zones_and_triggers_are_rejected(kit, mutation, message):
    inputs = copy.deepcopy(kit[0])
    mutation(inputs)
    with pytest.raises(PocketError, match=message):
        sample_material_create(**inputs)


def test_transform_creates_new_revision_and_preserves_sources_and_original(kit):
    inputs, _, _ = kit
    handle = created(kit)
    before = load_sample_material(handle, inputs['store_root'])
    transformed = sample_material_transform(handle, inputs['store_root'], 'variation', before['revision_sha256'],
        [{'kind': 'shift', 'trigger_ids': ['t0'], 'amount_qn': qn(1/16)},
         {'kind': 'duplicate', 'trigger_ids': ['t1'], 'amount_qn': qn(1/2)},
         {'kind': 'reassign', 'trigger_ids': ['t2'], 'zone_id': 'zone-0'},
         {'kind': 'delete', 'trigger_ids': ['t1']}], {'actor': 'musician'})
    after = load_sample_material(transformed['artifacts']['material'], inputs['store_root'])
    assert after['parent_revision'] == before['revision_sha256']
    assert after['sources'] == before['sources']
    assert after['pattern']['triggers'][0]['onset_qn'] == qn(3/16)
    assert load_sample_material(handle, inputs['store_root']) == before
    assert len(after['pattern']['triggers']) == 3
    with pytest.raises(PocketError, match='Stale'):
        sample_material_transform(handle, inputs['store_root'], 'bad', '0' * 64,
                                  [{'kind': 'delete', 'trigger_ids': ['t0']}], {'actor': 'musician'})


def test_replace_pattern_preserves_receiver_bindings_and_timing(kit):
    inputs, _, _ = kit
    handle = created(kit)
    before = load_sample_material(handle, inputs['store_root'])
    pattern = copy.deepcopy(before['pattern'])
    pattern['triggers'][0]['onset_qn'] = {'n': 127, 'd': 32771}
    result = sample_material_replace_pattern(handle, inputs['store_root'], 'performed', pattern, {'actor': 'musician'})
    after = load_sample_material(result['artifacts']['material'], inputs['store_root'])
    assert after['pattern'] == pattern
    assert after['bindings'] == before['bindings']
    # Exact performed timing cannot be rounded to fit MIDI: reject the export.
    with pytest.raises(PocketError, match='PPQ'):
        export(kit, result['artifacts']['material'])


def test_export_replay_checks_all_external_files_and_never_overwrites(kit):
    inputs, _, tmp_path = kit
    material = created(kit)
    original = export(kit, material)
    assert export(kit, material) == original
    with pytest.raises(PocketError, match='already exists'):
        export(kit, material, request_id='other-export')
    (tmp_path / 'package/media/zone-1.wav').write_bytes(b'changed')
    with pytest.raises(PocketError, match='integrity mismatch'):
        export(kit, material)


def test_source_artifact_tampering_is_rejected(kit):
    inputs, _, _ = kit
    material = created(kit)
    record = load_sample_material(material, inputs['store_root'])
    from pathlib import Path
    (Path(inputs['store_root']) / record['sources'][0]['audio']['artifact_uri']).write_bytes(b'changed')
    with pytest.raises(PocketError, match='integrity mismatch'):
        sample_material_query(material, inputs['store_root'])


def test_unqualified_settings_and_multi_channel_receiver_are_explicit(kit):
    inputs, _, _ = kit
    inputs['bindings'][1]['channel'] = 11
    with pytest.raises(PocketError, match='one explicit MIDI channel'):
        export(kit)


def test_duplicate_identity_is_independent_of_request_id(kit):
    inputs, _, _ = kit
    handle = created(kit)
    before = load_sample_material(handle, inputs['store_root'])
    args = dict(material=handle, store_root=inputs['store_root'], expected_revision=before['revision_sha256'],
                operations=[{'kind': 'duplicate', 'trigger_ids': ['t0'], 'amount_qn': 3}],
                attribution={'actor': 'test fixture'})
    first = sample_material_transform(**args, request_id='first-copy')['artifacts']['material']
    second = sample_material_transform(**args, request_id='second-copy')['artifacts']['material']
    assert first == second


def test_manifest_symlink_is_rejected_even_for_identical_bytes(kit):
    _, _, tmp_path = kit
    handle = created(kit)
    export(kit, handle)
    manifest = tmp_path / 'package/manifest.json'
    alias_target = tmp_path / 'same-manifest.json'
    alias_target.write_bytes(manifest.read_bytes())
    manifest.unlink()
    manifest.symlink_to(alias_target)
    with pytest.raises(PocketError, match='manifest.*symlinks'):
        export(kit, handle)


def test_sample_metadata_never_accepts_equal_numeric_types(kit):
    inputs, _, _ = kit
    from pocket_music.sample_material import _finalize
    before = load_sample_material(created(kit), inputs['store_root'])
    before['sources'][0]['frames'] = float(before['sources'][0]['frames'])
    with pytest.raises(PocketError, match='integer'):
        _finalize(before)
    before = load_sample_material(created(kit), inputs['store_root'])
    before['treatments']['gain_db'] = False
    with pytest.raises(PocketError, match='unchanged'):
        _finalize(before)


def test_exact_unusual_ppq_is_used_instead_of_needless_rejection(kit):
    mido = pytest.importorskip('mido')
    inputs, _, tmp_path = kit
    handle = created(kit)
    before = load_sample_material(handle, inputs['store_root'])
    pattern = copy.deepcopy(before['pattern'])
    pattern['triggers'][0]['onset_qn'] = {'n': 127, 'd': 997}
    variation = sample_material_replace_pattern(handle, inputs['store_root'], 'unusual-clock', pattern,
                                               {'actor': 'test fixture'})['artifacts']['material']
    export(kit, variation)
    midi = mido.MidiFile(file=io.BytesIO((tmp_path / 'package/triggers.mid').read_bytes()))
    assert midi.ticks_per_beat == 7976
    ticks = 0
    for message in midi.tracks[0]:
        ticks += message.time
        if message.type == 'note_on':
            assert ticks == 1016
            break


def test_ableton_receiver_rejects_linear_velocity_without_creating_destination(kit):
    inputs, _, tmp_path = kit
    inputs['bindings'][0]['velocity'] = 'linear'
    handle = created(kit)
    # Authored linear intent remains valid material even when this host cannot realize it.
    before = load_sample_material(handle, inputs['store_root'])
    assert before['bindings'][0]['velocity'] == 'linear'
    with pytest.raises(PocketError, match='fixed velocity only'):
        export(kit, handle)
    assert not (tmp_path / 'package').exists()
    assert load_sample_material(handle, inputs['store_root']) == before


def test_fixed_receiver_disables_velocity_volume_but_keeps_trigger_velocities(kit):
    mido = pytest.importorskip('mido')
    inputs, _, tmp_path = kit
    export(kit)
    settings = json.loads((tmp_path / 'package/receiver-settings.json').read_bytes())
    assert all(binding['velocity_to_volume_percent'] == 0 for binding in settings['bindings'])
    midi = mido.MidiFile(tmp_path / 'package/triggers.mid')
    velocities = [message.velocity for track in midi.tracks for message in track
                  if message.type == 'note_on' and message.velocity]
    assert velocities == [trigger['velocity'] for trigger in inputs['pattern']['triggers']]
    assert settings['qualification'] == 'unverified'
    assert settings['required']['snap'] is False
    assert 'Turn Snap off' in (tmp_path / 'package/README.txt').read_text()
