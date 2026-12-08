# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic received files exercise provenance, clocks and controller retention."""
import hashlib
import io

import pytest

from pocket_music.artifact_store import read_bytes, read_record
from pocket_music.errors import PocketError
from pocket_music.material import load_material, material_query, rational
from pocket_music.performance import performance_extract, performance_import


def supplied(tmp_path, *, evidence='recorded_clip_export', midi_type=1):
    import mido
    midi = mido.MidiFile(type=midi_type, ticks_per_beat=480)
    track = mido.MidiTrack()
    midi.tracks.append(track)
    track.extend([
        mido.MetaMessage('set_tempo', tempo=500000),
        mido.Message('control_change', channel=0, control=64, value=127),
        mido.Message('note_on', channel=0, note=36, velocity=90, time=17),
        mido.Message('pitchwheel', channel=0, pitch=99, time=11),
        mido.Message('note_off', channel=0, note=36, velocity=64, time=109),
        mido.Message('note_on', channel=0, note=37, velocity=103, time=353),
        mido.Message('control_change', channel=0, control=64, value=0, time=17),
        mido.Message('note_off', channel=0, note=37, velocity=0, time=121),
        mido.MetaMessage('end_of_track', time=1292),
    ])
    buffer = io.BytesIO()
    midi.save(file=buffer)
    path = tmp_path / 'received.mid'
    path.write_bytes(buffer.getvalue())
    return {'kind': 'smf', 'path': str(path), 'expected_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'evidence_kind': evidence, 'gaps_qn': []}


def imported(tmp_path, **kwargs):
    return performance_import(source=supplied(tmp_path, **kwargs), clock_mapping={'kind': 'clip_local_only'},
        attribution={'actor': 'fixture', 'statement': 'Synthetic test file, no human performance.'},
        store_root=str(tmp_path / 'store'), request_id='received')


def test_import_retains_exact_file_controls_and_honest_clocks(tmp_path):
    source = supplied(tmp_path)
    result = performance_import(source=source, clock_mapping={'kind': 'clip_local_only'},
        attribution={'actor': 'fixture', 'statement': 'Final exported clip only'},
        store_root=str(tmp_path / 'store'), request_id='take')
    take = read_record(result['take'], tmp_path / 'store')
    assert read_bytes(take['original_midi'], tmp_path / 'store') == (tmp_path / 'received.mid').read_bytes()
    assert take['coverage']['gesture_history'] == 'not_established'
    assert take['coverage']['wall_clock'] == 'unmapped'
    assert take['coverage']['arrangement_alignment'] == 'unmapped'
    assert take['coverage']['native_playback'] == 'not_verified'
    material = load_material(result['material'], str(tmp_path / 'store'))
    assert rational(material['notes'][0]['onset']) == rational({'n': 17, 'd': 480})
    assert [event['message_type'] for event in material['events']].count('control_change') == 2
    assert any(event['message_type'] == 'pitchwheel' for event in material['events'])


def test_selected_phrase_preserves_all_controller_evidence_and_parent(tmp_path):
    result = imported(tmp_path)
    store = str(tmp_path / 'store')
    parent = load_material(result['material'], store)
    selection = material_query(result['material'], store,
        selection={'note_ids': [parent['notes'][1]['id']]})['selection']
    args = dict(take=result['take'], selection=selection, interpretation={'kind': 'pitched_notes'},
        attribution={'actor': 'fixture', 'statement': 'Keep second note'}, store_root=store, request_id='extract')
    child_result = performance_extract(**args)
    child = load_material(child_result['material'], store)
    assert child['notes'] == [parent['notes'][1]]
    assert child['events'] == parent['events']
    assert child['curves'] == parent['curves']
    assert child['clips'][0]['length_qn'] == parent['clips'][0]['length_qn']
    assert child['parent_revision'] == parent['revision_sha256']
    assert load_material(result['material'], store) == parent
    evidence = read_record(child_result['extraction'], store)
    assert evidence['take'] == result['take']
    assert evidence['coordinates'] == 'original_clip_qn_no_rebase'
    assert performance_extract(**args) == child_result
    with pytest.raises(PocketError, match='Stale'):
        performance_extract(**(args | {'selection': selection | {'material_revision': '0' * 64},
                                      'request_id': 'stale'}))


def test_full_selection_creates_new_revision_without_changing_notes(tmp_path):
    result = imported(tmp_path, evidence='supplied_midi_phrase')
    store = str(tmp_path / 'store')
    parent = load_material(result['material'], store)
    selection = material_query(result['material'], store)['selection']
    child = performance_extract(take=result['take'], selection=selection, interpretation={'kind': 'pitched_notes'},
        attribution={'actor': 'fixture', 'statement': 'Select full phrase'}, store_root=store, request_id='all')
    extracted = load_material(child['material'], store)
    assert extracted['notes'] == parent['notes']
    assert extracted['revision_sha256'] != parent['revision_sha256']


def test_import_declared_origin_stays_a_declaration_and_retains_gaps(tmp_path):
    source = supplied(tmp_path) | {'gaps_qn': [[1, 2]]}
    result = performance_import(source=source,
        clock_mapping={'kind': 'declared_arrangement_origin', 'origin_qn': 16, 'evidence': 'Actor says bar five'},
        attribution={'actor': 'fixture', 'statement': 'Declared origin only'},
        store_root=str(tmp_path / 'store'), request_id='declared')
    assert result['coverage']['arrangement_alignment'] == 'caller_declared_not_calibrated'
    assert result['coverage']['gaps_qn'] == [[1, 2]]


@pytest.mark.parametrize('bad', [{'kind': 'wall_clock'},
    {'kind': 'declared_arrangement_origin', 'origin_qn': 0, 'evidence': ''}])
def test_unknown_or_unattributed_clocks_rejected(tmp_path, bad):
    with pytest.raises(PocketError, match='evidence'):
        performance_import(source=supplied(tmp_path), clock_mapping=bad,
            attribution={'actor': 'fixture', 'statement': 'test'}, store_root=str(tmp_path / 'store'), request_id='bad')


def test_retry_rechecks_received_bytes_and_referenced_artifacts(tmp_path):
    source = supplied(tmp_path)
    args = dict(source=source, clock_mapping={'kind': 'clip_local_only'},
        attribution={'actor': 'fixture', 'statement': 'test'}, store_root=str(tmp_path / 'store'), request_id='same')
    result = performance_import(**args)
    assert performance_import(**args) == result
    (tmp_path / 'received.mid').write_bytes(b'changed')
    with pytest.raises(PocketError, match='hash'):
        performance_import(**args)
    raw = read_record(result['take'], tmp_path / 'store')['original_midi']
    (tmp_path / 'store' / raw['artifact_uri']).write_bytes(b'corrupt')
    with pytest.raises(PocketError, match='integrity'):
        performance_extract(take=result['take'], selection={}, interpretation={'kind': 'pitched_notes'},
            attribution={'actor': 'fixture', 'statement': 'test'}, store_root=args['store_root'], request_id='corrupt')


def test_unknown_gesture_claim_and_async_timeline_rejected(tmp_path):
    source = supplied(tmp_path)
    args = dict(clock_mapping={'kind': 'clip_local_only'}, attribution={'actor': 'fixture', 'statement': 'test'},
                store_root=str(tmp_path / 'store'), request_id='bad')
    with pytest.raises(PocketError, match='evidence_kind'):
        performance_import(source=source | {'evidence_kind': 'complete_gesture_history'}, **args)
    with pytest.raises(PocketError, match='type-2'):
        performance_import(source=supplied(tmp_path, midi_type=2), **args)


def sample_kit(tmp_path):
    import numpy as np
    import soundfile as sf
    from pocket_music.sample_material import sample_material_create
    path = tmp_path / 'source.wav'
    sf.write(path, np.zeros(2000, dtype=np.float32), 8000, subtype='PCM_16')
    return sample_material_create(store_root=str(tmp_path / 'store'), request_id='kit',
        sources=[{'id': 'source', 'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}],
        zones=[{'id': 'a', 'source_id': 'source', 'start_frame': 0, 'end_frame': 500},
               {'id': 'b', 'source_id': 'source', 'start_frame': 500, 'end_frame': 1000}],
        bindings=[{'zone_id': zone, 'key': key, 'channel': 1, 'playback': 'one_shot',
                   'choke_group': None, 'retrigger': 'restart', 'velocity': 'linear'}
                  for zone, key in [('a', 36), ('b', 37)]],
        pattern={'length_qn': 4, 'tempo_bpm': 123, 'triggers': []},
        attribution={'actor': 'fixture'})['artifacts']['material']


def test_sample_keys_project_to_zones_only_with_explicit_losses(tmp_path):
    from pocket_music.sample_material import load_sample_material
    result = imported(tmp_path)
    kit = sample_kit(tmp_path)
    store = str(tmp_path / 'store')
    material = load_material(result['material'], store)
    selection = material_query(result['material'], store)['selection']
    args = dict(take=result['take'], selection=selection,
        attribution={'actor': 'fixture', 'statement': 'Explicit projection'}, store_root=store)
    with pytest.raises(PocketError, match='approved_losses'):
        performance_extract(**args, request_id='unapproved',
            interpretation={'kind': 'sample_triggers', 'sample_material': kit, 'approved_losses': []})
    projected = performance_extract(**args, request_id='project', interpretation={
        'kind': 'sample_triggers', 'sample_material': kit,
        'approved_losses': ['non_note_events_not_realized', 'release_velocity_not_realized']})
    child = load_sample_material(projected['material'], store)
    parent = load_sample_material(kit, store)
    assert child['sources'] == parent['sources']
    assert child['zones'] == parent['zones']
    assert child['pattern']['length_qn'] == 4
    assert child['pattern']['tempo_bpm'] == 123
    assert [row['zone_id'] for row in child['pattern']['triggers']] == ['a', 'b']
    assert [rational(row['onset_qn']) for row in child['pattern']['triggers']] == [
        rational(note['onset']) for note in material['notes']]
    assert all('pitch' not in row for row in child['pattern']['triggers'])
    evidence = read_record(projected['extraction'], store)
    assert evidence['take'] == result['take']
    assert evidence['projection']['destination_tempo_bpm'] == 123
    assert evidence['projection']['source_tempo_map'] == material['tempo_map_ref']
    assert load_material(result['material'], store)['events'] == material['events']


def test_sample_projection_rejects_unmapped_keys_and_implicit_extension(tmp_path):
    from pocket_music.sample_material import sample_material_replace_pattern
    result = imported(tmp_path)
    kit = sample_kit(tmp_path)
    store = str(tmp_path / 'store')
    selected = material_query(result['material'], store)['selection']
    shorter = sample_material_replace_pattern(material=kit, store_root=store, request_id='shorter',
        pattern={'length_qn': 1, 'tempo_bpm': 123, 'triggers': []}, attribution={'actor': 'fixture'})
    with pytest.raises(PocketError, match='no implicit'):
        performance_extract(take=result['take'], selection=selected,
            interpretation={'kind': 'sample_triggers', 'sample_material': shorter['artifacts']['material'],
                'approved_losses': ['non_note_events_not_realized', 'release_velocity_not_realized']},
            attribution={'actor': 'fixture', 'statement': 'Cannot clip to fit'}, store_root=store, request_id='too-long')
    # Rebind the MIDI file rather than changing retained material under its source hash.
    import mido
    source = supplied(tmp_path)
    midi = mido.MidiFile(source['path'])
    midi.tracks[0][2].note = 99
    midi.tracks[0][4].note = 99
    midi.save(source['path'])
    source['expected_sha256'] = hashlib.sha256((tmp_path / 'received.mid').read_bytes()).hexdigest()
    unmapped = performance_import(source=source, clock_mapping={'kind': 'clip_local_only'},
        attribution={'actor': 'fixture', 'statement': 'Unmapped external key'}, store_root=store, request_id='unmapped')
    with pytest.raises(PocketError, match='no exact sample-zone'):
        performance_extract(take=unmapped['take'], selection=material_query(unmapped['material'], store)['selection'],
            interpretation={'kind': 'sample_triggers', 'sample_material': kit,
                'approved_losses': ['non_note_events_not_realized', 'release_velocity_not_realized']},
            attribution={'actor': 'fixture', 'statement': 'Cannot infer key meaning'}, store_root=store, request_id='no-key')


def test_forged_equal_numeric_source_metadata_does_not_borrow_raw_identity(tmp_path):
    from pocket_music.artifact_store import put_record
    from pocket_music.material import finalize_material
    result = imported(tmp_path)
    store = str(tmp_path / 'store')
    record = read_record(result['take'], store)
    material = load_material(record['material'], store)
    # The ordinary material schema retains opaque source metadata. Python ==
    # would consider the fabricated float field equal to a genuine integer PPQ.
    material['sources'][0]['ppq'] = float(material['sources'][0]['ppq'])
    record['material'] = put_record(finalize_material(material), store)
    forged_take = put_record(record, store)
    with pytest.raises(PocketError, match='exactly match'):
        performance_extract(take=forged_take, selection={}, interpretation={'kind': 'pitched_notes'},
                            attribution={'actor': 'fixture', 'statement': 'Not a real import'},
                            store_root=store, request_id='forged-equal-types')


@pytest.mark.parametrize('field,value', [
    ('native_playback', 'verified'), ('listening', 'accepted'), ('wall_clock', 'calibrated'),
    ('controllers', 'dropped'), ('gaps_qn', [[2, 1]]),
])
def test_forged_take_cannot_upgrade_or_corrupt_evidence_boundaries(tmp_path, field, value):
    from pocket_music.artifact_store import put_record
    result = imported(tmp_path)
    store = str(tmp_path / 'store')
    record = read_record(result['take'], store)
    record['coverage'][field] = value
    forged_take = put_record(record, store)
    with pytest.raises(PocketError, match='coverage|Gaps'):
        performance_extract(take=forged_take, selection={}, interpretation={'kind': 'pitched_notes'},
                            attribution={'actor': 'fixture', 'statement': 'Forged evidence is rejected'},
                            store_root=store, request_id='forged-coverage')
