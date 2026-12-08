# SPDX-License-Identifier: MIT
"""Prepare three playable zones, or import an explicitly supplied host MIDI clip.

Run from the checkout with Pocket's MIDI extra installed. This script never opens
or controls a host and never manufactures a performed take.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import tempfile
import wave
from pathlib import Path

from pocket_music import (
    material_import,
    material_query,
    midi_export,
    midi_transform,
    performance_extract,
    performance_import,
    playable_export,
    sample_material_create,
    sample_material_query,
    sample_material_transform,
)

RECEIVER = {'kind': 'ableton_drum_rack_manual', 'host_version': '12.4.7'}
ATTRIBUTION = {'actor': 'Pocket synthesized example',
               'statement': 'Explicitly authored example, without listening or native acceptance.'}


def save(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write('\n')


def call(output, name, provider, arguments):
    """Keep exact callable inputs for separate CLI or MCP use."""
    save(output / f'{name}-input.json', arguments)
    result = provider(**arguments)
    save(output / f'{name}-result.json', result)
    return result


def synthesize(path):
    """Author three half-second PCM16 passages at 48 kHz, without later DSP."""
    rate = 48000
    zone_frames = 24000
    def sample(zone, frame):
        t = frame / rate
        # Envelopes are part of the explicitly authored source, not crop fades.
        envelope = math.sin(math.pi * frame / (zone_frames - 1)) ** 2
        if zone == 0:
            signal = math.sin(2 * math.pi * (72 * t + 18 * (1 - math.exp(-12 * t))))
        elif zone == 1:
            signal = (math.sin(2 * math.pi * 330 * t)
                      + .4 * math.sin(2 * math.pi * 990 * t)) / 1.4
        else:
            signal = sum(math.sin(2 * math.pi * hz * t) for hz in (220, 277.18, 329.63)) / 3
        return round(14000 * envelope * signal)
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(b''.join(struct.pack('<h', sample(zone, frame))
                                   for zone in range(3) for frame in range(zone_frames)))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(output):
    output.mkdir(parents=True, exist_ok=False)
    store = str(output / 'store')
    source = output / 'authored-source.wav'
    source_sha = synthesize(source)
    zone_ids = ['low', 'bright', 'chord']
    created = call(output, 'sample-create', sample_material_create, {
        'store_root': store, 'request_id': 'three-zones',
        'sources': [{'id': 'source', 'path': str(source), 'sha256': source_sha}],
        'zones': [{'id': zone, 'source_id': 'source', 'start_frame': index * 24000,
                   'end_frame': (index + 1) * 24000} for index, zone in enumerate(zone_ids)],
        'bindings': [{'zone_id': zone, 'key': 36 + index, 'channel': 1,
                      'playback': 'one_shot', 'choke_group': None,
                      'retrigger': 'restart', 'velocity': 'fixed'}
                     for index, zone in enumerate(zone_ids)],
        'pattern': {'length_qn': 8, 'tempo_bpm': 100,
                    'triggers': [{'id': f'trigger-{index}', 'zone_id': zone,
                                  'onset_qn': onset, 'duration_qn': {'n': 1, 'd': 4},
                                  'velocity': velocity}
                                 for index, (zone, onset, velocity) in enumerate([
                                     ('low', 0, 110), ('bright', 1, 84), ('chord', 2, 94),
                                     ('low', 4, 104), ('bright', 5, 74), ('chord', 6, 88)])]},
        'attribution': ATTRIBUTION})
    original = created['artifacts']['material']
    variation = call(output, 'sample-transform', sample_material_transform, {
        'store_root': store, 'request_id': 'three-zones-variation', 'material': original,
        'expected_revision': sample_material_query(material=original, store_root=store)[
            'sample_material']['revision_sha256'],
        'operations': [{'kind': 'shift', 'trigger_ids': ['trigger-4'],
                        'amount_qn': {'n': 1, 'd': 8}},
                       {'kind': 'duplicate', 'trigger_ids': ['trigger-1'],
                        'amount_qn': {'n': 5, 'd': 2}}],
        'attribution': ATTRIBUTION})['artifacts']['material']
    for name, material in [('original', original), ('variation', variation)]:
        call(output, f'package-{name}', playable_export, {
            'store_root': store, 'request_id': f'package-{name}', 'material': material,
            'output_dir': str(output / f'package-{name}'), 'receiver_profile': RECEIVER})

    # Independent authored pitched-note input. No audio transcription or generation.
    fixture = Path(__file__).parents[1] / 'midi-workflow' / 'external-import.json'
    authored = json.loads(fixture.read_text())['source']
    pitched = call(output, 'pitched-import', material_import, {
        'store_root': store, 'request_id': 'authored-pitched', 'source': authored})['material']
    selected = material_query(material=pitched, store_root=store)['selection']
    transposed = call(output, 'pitched-transform', midi_transform, {
        'store_root': store, 'request_id': 'authored-pitched-octave',
        'material': pitched, 'selection': selected,
        'operations': [{'op': 'transpose', 'semitones': 12}],
        'locks': {'outside_selection': 'all', 'selected_fields': [
            'onset', 'duration_qn', 'velocity', 'release_velocity', 'channel']}})['material']
    for name, material in [('original', pitched), ('octave', transposed)]:
        call(output, f'pitched-export-{name}', midi_export, {
            'store_root': store, 'request_id': f'pitched-export-{name}', 'material': material,
            'output_path': str(output / f'pitched-{name}.mid')})
    if hashlib.sha256(source.read_bytes()).hexdigest() != source_sha:
        raise RuntimeError('Source bytes changed')
    report = {'sample_material': original, 'sample_variation': variation,
              'pitched_material': pitched, 'pitched_octave': transposed,
              'source_sha256': source_sha, 'source_preserved': True,
              'receiver_profile': RECEIVER, 'native_verified': False,
              'performed_take': None, 'listening': 'not_performed',
              'musical_acceptance': 'not_requested'}
    save(output / 'report.json', report)
    print(json.dumps({'output': str(output), **report}, indent=2))


def import_take(output, midi, actor, statement, note_ids, approved_losses):
    report = json.loads((output / 'report.json').read_text())
    source_sha = hashlib.sha256(midi.read_bytes()).hexdigest()
    destination = Path(tempfile.mkdtemp(prefix=f'take-{source_sha[:12]}-', dir=output))
    request_prefix = destination.name
    store = str(output / 'store')
    attribution = {'actor': actor, 'statement': statement}
    imported = call(destination, 'performance-import', performance_import, {
        'store_root': store, 'request_id': f'{request_prefix}-import',
        'source': {'kind': 'smf', 'path': str(midi), 'expected_sha256': source_sha,
                   'evidence_kind': 'recorded_clip_export', 'gaps_qn': []},
        'clock_mapping': {'kind': 'clip_local_only'}, 'attribution': attribution})
    selection = material_query(material=imported['artifacts']['material'], store_root=store,
                               selection={'note_ids': note_ids} if note_ids else None)['selection']
    extracted = call(destination, 'performance-extract', performance_extract, {
        'store_root': store, 'request_id': f'{request_prefix}-extract',
        'take': imported['artifacts']['take'], 'selection': selection,
        'interpretation': {'kind': 'sample_triggers',
                           'sample_material': report['sample_material'], 'approved_losses': approved_losses},
        'attribution': attribution})
    package = call(destination, 'package-performed', playable_export, {
        'store_root': store, 'request_id': f'{request_prefix}-package',
        'material': extracted['artifacts']['material'],
        'output_dir': str(destination / 'package'), 'receiver_profile': RECEIVER})
    save(destination / 'report.json', {'source_sha256': source_sha, 'take': imported,
         'extracted': extracted, 'package': package, 'native_replay_verified': False,
         'listening': 'not_recorded', 'musical_acceptance': 'not_recorded'})
    print(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    prepare_parser = subparsers.add_parser('prepare')
    prepare_parser.add_argument('output', type=Path)
    take_parser = subparsers.add_parser('import-take')
    take_parser.add_argument('output', type=Path)
    take_parser.add_argument('midi', type=Path)
    take_parser.add_argument('--actor', required=True)
    take_parser.add_argument('--statement', required=True)
    take_parser.add_argument('--note-id', action='append', default=[])
    take_parser.add_argument('--approve-loss', action='append', default=[], choices=[
        'non_note_events_not_realized', 'release_velocity_not_realized'])
    args = parser.parse_args()
    if args.command == 'prepare':
        prepare(args.output.resolve())
    else:
        import_take(args.output.resolve(), args.midi.resolve(), args.actor, args.statement,
                    args.note_id, args.approve_loss)


if __name__ == '__main__':
    main()
