# SPDX-License-Identifier: AGPL-3.0-only
"""Retain externally supplied MIDI takes and explicitly select reusable material.

This is an offline file boundary, not a recorder. SMF clip coordinates do not
establish wall-clock performance timing, transport history or instrument recall.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .artifact_store import _verify_handles, canonical_bytes, digest, put_record, read_bytes, read_record, receipt, run_request
from .errors import PocketError
from .material import load_material, material_import, material_query, qn, rational, resolve_selection
from .material_types import ArtifactHandle, MaterialSelection
from .midi_edit import midi_transform

SCHEMA = 'pocket.performance-take/v1'


def _attribution(value):
    if (not isinstance(value, dict) or set(value) != {'actor', 'statement'} or
            any(not isinstance(value[key], str) or not value[key].strip() for key in value)):
        raise PocketError('Performance attribution requires nonempty actor and statement')


def _clock(value):
    if value == {'kind': 'clip_local_only'}:
        return
    if (not isinstance(value, dict) or set(value) != {'kind', 'origin_qn', 'evidence'} or
            value['kind'] != 'declared_arrangement_origin' or
            not isinstance(value['evidence'], str) or not value['evidence'].strip()):
        raise PocketError('Declare clip_local_only or an explicit declared_arrangement_origin with evidence')
    if rational(value['origin_qn']) < 0:
        raise PocketError('Declared arrangement origin must be nonnegative')


def _gaps(gaps):
    if not isinstance(gaps, list) or len(gaps) > 1024:
        raise PocketError('gaps_qn must contain at most 1024 increasing clip-local spans')
    previous_end = None
    for gap in gaps:
        if not isinstance(gap, list) or len(gap) != 2:
            raise PocketError('Each gap requires a half-open quarter-note pair')
        start, end = (rational(value) for value in gap)
        if start < 0 or end <= start or previous_end is not None and start < previous_end:
            raise PocketError('Gaps must be nonnegative, ordered and nonoverlapping')
        previous_end = end


def _coverage(evidence_kind, gaps, clock_mapping):
    return {'evidence_kind': evidence_kind, 'raw_midi': 'exact_received_bytes',
            'controllers': 'all_ordered_wire_events_retained', 'gaps_qn': gaps,
            'gesture_history': 'not_established', 'transport_history': 'unknown',
            'wall_clock': 'unmapped', 'arrangement_alignment':
            'unmapped' if clock_mapping['kind'] == 'clip_local_only' else 'caller_declared_not_calibrated',
            'native_playback': 'not_verified', 'listening': 'not_performed'}


def _timeline(material):
    if not material['sources'][0].get('ppq'):
        raise PocketError('Performance clip mapping requires PPQ MIDI; SMPTE import is not qualified')
    if material['sources'][0].get('format') == 2:
        raise PocketError('Asynchronous type-2 MIDI has no single performance clip timeline')


def _request(parent, stage):
    return 'performance-' + digest({'parent_request': parent, 'stage': stage})[:48]


def performance_import(*, source: dict, clock_mapping: dict, attribution: dict,
                       store_root: str, request_id: str) -> dict:
    """Retain exact supplied SMF bytes and declare what the file can establish.

    source has kind=smf, path, expected_sha256, evidence_kind (recorded_clip_export
    or supplied_midi_phrase), and gaps_qn (declared missing clip-local spans).
    A recorded clip export establishes final clip contents, never a complete
    performed gesture history. No timing quantization or arrangement alignment
    is inferred. A declared origin is an attributed claim, not calibration.
    """
    fields = {'kind', 'path', 'expected_sha256', 'evidence_kind', 'gaps_qn'}
    if (not isinstance(source, dict) or set(source) != fields or source['kind'] != 'smf' or
            source['evidence_kind'] not in ('recorded_clip_export', 'supplied_midi_phrase')):
        raise PocketError('Performance import requires an exact SMF source and explicit evidence_kind/gaps_qn')
    _gaps(source['gaps_qn'])
    _clock(clock_mapping)
    _attribution(attribution)
    # Read/check again on retries: a path is not an immutable source identity.
    if not isinstance(source['path'], str) or not source['path']:
        raise PocketError('Performance source requires a path')
    try:
        payload = Path(source['path']).expanduser().read_bytes()
    except OSError as error:
        raise PocketError(f'Cannot read performance MIDI: {error}') from error
    if hashlib.sha256(payload).hexdigest() != source['expected_sha256']:
        raise PocketError('Stale or missing expected performance MIDI hash')
    inputs = {'source': source, 'clock_mapping': clock_mapping, 'attribution': attribution}

    def work():
        imported = material_import({key: source[key] for key in ('kind', 'path', 'expected_sha256')},
                                   store_root, _request(request_id, 'import'))
        material = load_material(imported['material'], store_root)
        _timeline(material)
        # SMF origins share file zero; actual launch/loop occurrences remain unknown.
        coverage = _coverage(source['evidence_kind'], source['gaps_qn'], clock_mapping)
        take = {'schema': SCHEMA, 'occurrence_id': 'take:' + digest(inputs | {'request_id': request_id}),
                'material': imported['material'], 'original_midi': material['sources'][0]['raw'],
                'clock_mapping': clock_mapping, 'coverage': coverage, 'attribution': attribution}
        handle = put_record(take, store_root)
        return receipt(request_id=request_id, artifacts={'take': handle, 'material': imported['material']},
                       take=handle, material=imported['material'], coverage=coverage,
                       uncertainty=['Clip export is final clip content, not complete performed gesture history.'])

    return run_request(store_root, request_id, 'performance_import', inputs, work)


def _load_take(take, store_root):
    record = read_record(take, store_root, SCHEMA)
    if set(record) != {'schema', 'occurrence_id', 'material', 'original_midi', 'clock_mapping',
                       'coverage', 'attribution'}:
        raise PocketError('Expected a complete performance take')
    _verify_handles(record, store_root)
    material = load_material(record['material'], store_root)
    if (len(material['sources']) != 1 or material['sources'][0].get('kind') != 'smf' or
            material['sources'][0].get('raw') != record['original_midi']):
        raise PocketError('Performance original MIDI must match the imported material source')
    # A fabricated canonical note must not borrow a genuine source-file handle.
    from .midi_io import import_smf
    if canonical_bytes(import_smf(read_bytes(record['original_midi'], store_root), store_root)) != canonical_bytes(material):
        raise PocketError('Performance material must exactly match the received MIDI import')
    _timeline(material)
    if (not isinstance(record['occurrence_id'], str) or
            re.fullmatch(r'take:[0-9a-f]{64}', record['occurrence_id']) is None):
        raise PocketError('Performance occurrence identity is malformed')
    coverage = record['coverage']
    if not isinstance(coverage, dict) or coverage.get('evidence_kind') not in ('recorded_clip_export', 'supplied_midi_phrase'):
        raise PocketError('Performance evidence must declare an exact evidence kind')
    _clock(record['clock_mapping'])
    _attribution(record['attribution'])
    _gaps(coverage.get('gaps_qn'))
    expected = _coverage(coverage['evidence_kind'], coverage['gaps_qn'], record['clock_mapping'])
    if canonical_bytes(coverage) != canonical_bytes(expected):
        raise PocketError('Performance coverage must preserve unverified clocks, controls and native/listening boundaries')
    return record, material


def performance_extract(*, take: ArtifactHandle, selection: MaterialSelection, interpretation: dict,
                        attribution: dict, store_root: str, request_id: str) -> dict:
    """Select a new pitched revision or explicitly project keys to sample zones.

    Coordinates and clip lengths remain unchanged. Pitched extraction retains
    every raw controller/meta event, including events outside the selected notes.
    Sample extraction retains the whole parent take and requires approval for
    controls/metadata or release velocity that trigger material cannot realize.
    """
    record, material = _load_take(take, store_root)
    selected = resolve_selection(material, selection, require_hash=True)
    if not selected['note_ids']:
        raise PocketError('Performance extraction requires a nonempty exact note selection')
    if material['coverage'].get('editing_allowed') is not True:
        raise PocketError('Performance extraction refuses ambiguous/unqualified note projections')
    _attribution(attribution)
    if not isinstance(interpretation, dict) or interpretation.get('kind') not in ('pitched_notes', 'sample_triggers'):
        raise PocketError('Declare pitched_notes or sample_triggers interpretation')
    expected = {'pitched_notes': {'kind'},
                'sample_triggers': {'kind', 'sample_material', 'approved_losses'}}[interpretation['kind']]
    if set(interpretation) != expected:
        raise PocketError('Interpretation fields must exactly match its declared kind')
    inputs = {'take': take, 'selection': selection, 'interpretation': interpretation, 'attribution': attribution}

    def work():
        ids = set(selected['note_ids'])
        losses = []
        projection = None
        if interpretation['kind'] == 'pitched_notes':
            outside = [note['id'] for note in material['notes'] if note['id'] not in ids]
            edit_selection = material_query(record['material'], store_root,
                selection={'note_ids': outside or selected['note_ids']}, max_bytes=65536)['selection']
            if edit_selection is None:
                raise PocketError('Selection exceeds the existing MIDI edit budget; choose a smaller take')
            operations = ([{'op': 'delete', 'controller_timeline': 'preserve_existing'}] if outside
                          else [{'op': 'shift', 'delta_qn': 0}])
            child = midi_transform(record['material'], edit_selection, operations, store_root,
                                   _request(request_id, 'extract-pitched'))['material']
        else:
            from .sample_material import load_sample_material, sample_material_replace_pattern
            sample = load_sample_material(interpretation['sample_material'], store_root)
            chosen = [note for note in material['notes'] if note['id'] in ids]
            owners = {clip['id'] for clip in material['clips'] if ids.intersection(clip['note_ids'])}
            if len(owners) != 1:
                raise PocketError('Sample trigger extraction requires one explicit clip-local timeline')
            if any(event['message_type'] not in ('note_on', 'note_off', 'end_of_track', 'track_name')
                   for event in material['events']):
                losses.append('non_note_events_not_realized')
            if any(note['release_velocity']['value'] != 0 for note in chosen):
                losses.append('release_velocity_not_realized')
            approvals = interpretation['approved_losses']
            if (not isinstance(approvals, list) or any(not isinstance(value, str) for value in approvals) or
                    len(set(approvals)) != len(approvals) or set(approvals) != set(losses)):
                raise PocketError('Sample trigger projection requires exact approved_losses: ' + ', '.join(losses))
            bindings = {(binding['channel'], binding['key']): binding['zone_id'] for binding in sample['bindings']}
            triggers = []
            for note in chosen:
                key = (note['channel'], note['pitch']['midi_note'])
                if key not in bindings:
                    raise PocketError('Performed key/channel has no exact sample-zone binding')
                if rational(note['onset']) + rational(note['duration_qn']) > rational(sample['pattern']['length_qn']):
                    raise PocketError('Performed trigger exceeds sample pattern length; no implicit crop/extension')
                triggers.append({'id': note['id'], 'zone_id': bindings[key],
                    'onset_qn': qn(rational(note['onset'])), 'duration_qn': note['duration_qn'],
                    'velocity': note['velocity']['value']})
            source_clip = next(clip for clip in material['clips'] if clip['id'] in owners)
            projection = {'source_clip_length_qn': source_clip['length_qn'],
                          'destination_pattern_length_qn': sample['pattern']['length_qn'],
                          'destination_tempo_bpm': sample['pattern']['tempo_bpm'],
                          'source_tempo_map': material['tempo_map_ref'],
                          'tempo_policy': 'destination_sample_tempo_retained_source_meta_not_realized',
                          'length_policy': 'destination_length_retained_selected_notes_fit_without_crop'}
            pattern = {**sample['pattern'], 'triggers': triggers}
            child = sample_material_replace_pattern(material=interpretation['sample_material'],
                store_root=store_root, request_id=_request(request_id, 'extract-triggers'),
                pattern=pattern, attribution=attribution)['artifacts']['material']
        extraction = {'schema': 'pocket.performance-extraction/v1', 'take': take,
                      'selection': selected, 'interpretation': interpretation, 'material': child,
                      'attribution': attribution, 'losses': losses, 'projection': projection,
                      'coordinates': 'original_clip_qn_no_rebase',
                      'controls': 'retained_in_parent_take' if losses else 'retained_in_material_and_parent_take'}
        evidence = put_record(extraction, store_root)
        return receipt(request_id=request_id, artifacts={'extraction': evidence, 'material': child},
                       material=child, extraction=evidence,
                       coverage={'native_playback': 'not_verified', 'listening': 'not_performed',
                                 'coordinates': extraction['coordinates'], 'controls': extraction['controls'],
                                 'projection': projection},
                       warnings=losses)

    return run_request(store_root, request_id, 'performance_extract', inputs, work)
