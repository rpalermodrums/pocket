# SPDX-License-Identifier: AGPL-3.0-only
"""Thread: read saved Live 12 intent without changing projects or executing devices."""
from __future__ import annotations

import gzip
import hashlib
import math
import xml.etree.ElementTree as ET
import zlib
from collections import Counter, defaultdict
from pathlib import Path

from .errors import PocketError
from .timing import TempoMap, finite, warp_coordinate

SCHEMA = 'pocket.set-map/v1'
ALS_INTEGRITY_SCHEMA = 'pocket.als-integrity/v1'
STOCK_STRUCTURAL = frozenset({'Eq8', 'StereoGain', 'Operator', 'Drift', 'Reverb',
                              'Delay', 'AutoFilter', 'Compressor2', 'Limiter',
                              'Gate', 'Saturator', 'AudioEffectGroupDevice',
                              'InstrumentGroupDevice', 'MidiEffectGroupDevice'})
MAX_DEVICES = frozenset({'MxDeviceAudioEffect', 'MxDeviceInstrument', 'MxDeviceMidiEffect'})
WARP_MODES = {0: 'beats', 1: 'tones', 2: 'texture', 3: 'repitch', 4: 'complex', 6: 'complex_pro'}


def _value(node: ET.Element | None, path: str, default=None):
    child = node.find(path) if node is not None else None
    return child.get('Value', default) if child is not None else default


def _scalar(text):
    if text is None:
        return None
    if text in ('true', 'false'):
        return text == 'true'
    try:
        result = float(text)
        return result if math.isfinite(result) else text
    except (TypeError, ValueError):
        return text


def _number(node, path, default=None):
    value = _value(node, path, default)
    return None if value is None else finite(value, path)


def _tree(node):
    if node is None:
        return None
    return {'tag': node.tag, 'attributes': dict(node.attrib),
            'children': [_tree(child) for child in node]}


def _paths(root):
    result = {}
    def walk(node, path):
        result[node] = path
        counts = Counter(child.tag for child in node)
        seen = Counter()
        for child in node:
            ordinal = seen[child.tag]
            seen[child.tag] += 1
            part = child.tag + (f'[{ordinal}]' if counts[child.tag] > 1 else '')
            walk(child, path + '/' + part)
    walk(root, root.tag)
    return result


def _ancestors(node, parents):
    result = []
    while node in parents:
        node = parents[node]
        result.append(node)
    return result


def _warning(code, message, **context):
    return {'code': code, 'message': message, **context}


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _filesystem_version(path):
    """Observe a lexical reference and its target, including replacement/retiming.

    ctime catches in-place writes with restored mtime; lstat catches symlink
    retargeting. This is filesystem-version evidence, not a native load claim.
    """
    def fields(stat):
        return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
    try:
        link = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise PocketError(f'Cannot observe dependency: {error}') from error
    try:
        target = fields(path.stat())
    except FileNotFoundError:
        target = None
    except OSError as error:
        raise PocketError(f'Cannot observe dependency target: {error}') from error
    return {'link': fields(link), 'target': target}


def _project_root(path):
    return next((p for p in path.parent.parents if (p / 'Ableton Project Info').is_dir()),
                path.parent) if not (path.parent / 'Ableton Project Info').is_dir() else path.parent


def _dependency(ref, key, parents, paths, set_path, project_root, hash_sources):
    ancestors = _ancestors(ref, parents)
    tags = [n.tag for n in ancestors]
    provenance = any(t in tags for t in ('LastPresetRef', 'SourceContext', 'OriginalFileRef'))
    if provenance:
        kind, required = 'dormant_provenance', False
    elif 'MxPatchRef' in tags:
        kind, required = 'max_patch', True
    elif 'SampleRef' in tags:
        kind, required = 'audio_source', True
    else:
        kind, required = 'unclassified_file_reference', None
    saved = {child.tag: child.get('Value') for child in ref if 'Value' in child.attrib}
    absolute, relative = saved.get('Path', ''), saved.get('RelativePath', '')
    relative_type = saved.get('RelativePathType')
    candidates = []
    reference_paths = []
    # Native type 3 is project-relative. Type 1 is also emitted by the existing
    # offline builder; inspect both set-directory and project-root candidates.
    if relative and relative_type in ('1', '3'):
        for base in (project_root, set_path.parent):
            reference_paths.append(base / relative)
            candidate = (base / relative).resolve()
            if str(candidate) not in [c['path'] for c in candidates]:
                candidates.append({'origin': 'relative', 'path': str(candidate), 'exists': candidate.is_file()})
    if absolute and Path(absolute).is_absolute():
        reference_paths.append(Path(absolute))
        candidate = Path(absolute).resolve()
        if str(candidate) not in [c['path'] for c in candidates]:
            candidates.append({'origin': 'absolute', 'path': str(candidate), 'exists': candidate.is_file()})
    filesystem_snapshot = [{'path': str(p), 'version': _filesystem_version(p)}
                           for p in dict.fromkeys(reference_paths)]
    existing = [c for c in candidates if c['exists']]
    # A conflicting live absolute and relative target is not silently resolved.
    identities = {(Path(c['path']).stat().st_dev, Path(c['path']).stat().st_ino) for c in existing}
    conflict = len(identities) > 1
    resolved = existing[0]['path'] if existing and not conflict else None
    result = {'id': key, 'xml_path': paths[ref], 'kind': kind,
              'runtime_dependency': required, 'saved_reference': saved,
              'candidates': candidates, 'resolved_path': resolved,
              'status': 'ambiguous' if conflict else ('present' if existing else 'missing'),
              'header': None, 'sha256': None, 'filesystem_snapshot': filesystem_snapshot,
              'native_loaded_media': 'not_verified'}
    if resolved and kind == 'audio_source':
        source_stamp = _stamp(Path(resolved))
        try:
            import soundfile as sf
            info = sf.info(resolved)
            result['header'] = {'frames': info.frames, 'sample_rate': info.samplerate,
                                'channels': info.channels, 'duration_seconds': info.duration,
                                'format': info.format, 'subtype': info.subtype}
        except (RuntimeError, OSError) as error:
            result['header_error'] = str(error)
    if resolved and required and hash_sources:
        from .assets import sha256_file
        result['sha256'] = sha256_file(resolved)
    if resolved and kind == 'audio_source' and _stamp(Path(resolved)) != source_stamp:
        raise PocketError('Audio source changed while reading its header/identity')
    if any(_filesystem_version(Path(v['path'])) != v['version'] for v in filesystem_snapshot):
        raise PocketError('Dependency changed during inspection')
    result['asset_id'] = 'sha256:' + result['sha256'] if result['sha256'] else None
    return result


def _targets(root, paths):
    targets = defaultdict(list)
    for node in root.iter():
        for target in node.findall('AutomationTarget'):
            key = target.get('Id')
            targets[key].append({'parameter_path': paths[node],
                                 'manual': _scalar(_value(node, 'Manual')),
                                 'target_id': key})
    return dict(targets)


def _envelope(node, targets, paths):
    key = _value(node, 'EnvelopeTarget/PointeeId')
    events = []
    for event in node.findall('Automation/Events/*'):
        events.append({'type': event.tag, 'time': _scalar(event.get('Time')),
                       'value': _scalar(event.get('Value')),
                       'attributes': dict(event.attrib),
                       'children': [_tree(child) for child in event]})
    matches = targets.get(key, [])
    return {'native_id': node.get('Id'), 'xml_path': paths[node],
            'target_id': key, 'target_status': 'resolved' if len(matches) == 1 else
            ('ambiguous' if matches else 'unresolved'), 'targets': matches,
            'events': events, 'negative_events_preserved': True}


def _tempo(song, targets, paths):
    main = song.find('MainTrack')
    if main is None:
        main = song.find('MasterTrack')
    parameter = main.find('DeviceChain/Mixer/Tempo') if main is not None else None
    manual = _number(parameter, 'Manual')
    target = parameter.find('AutomationTarget') if parameter is not None else None
    key = target.get('Id') if target is not None else None
    lanes = [_envelope(e, targets, paths) for e in main.findall('AutomationEnvelopes/Envelopes/AutomationEnvelope')
             if _value(e, 'EnvelopeTarget/PointeeId') == key] if main is not None else []
    result = {'status': 'supported', 'manual_bpm': manual, 'target_id': key,
              'envelopes': lanes, 'points': [], 'interpolation': 'linear BPM in arrangement beats',
              'reason': None}
    try:
        if len(lanes) > 1:
            raise PocketError('Multiple tempo envelopes target the same parameter')
        events = lanes[0]['events'] if lanes else []
        if lanes and lanes[0]['target_status'] != 'resolved':
            raise PocketError('Tempo target is ambiguous or unresolved')
        for event in events:
            if event['type'] != 'FloatEvent' or event['children'] or set(event['attributes']) - {'Id', 'Time', 'Value'}:
                raise PocketError('Curved or unsupported tempo event shape; raw events retained')
        points = [{'beat': finite(e['time'], 'tempo event time'),
                   'bpm': finite(e['value'], 'tempo event BPM')} for e in events]
        if not points:
            points = [{'beat': 0.0, 'bpm': finite(manual, 'manual tempo')}]
        if (points[0]['beat'] <= -63072000 and not any(p['beat'] == 0 for p in points)
                and len(points) > 1 and points[1]['beat'] > 0
                and points[0]['bpm'] != points[1]['bpm']):
            raise PocketError('Initial sentinel and positive tempo event lack a verified zero anchor')
        TempoMap(points)
        result['points'] = points
    except PocketError as error:
        result.update(status='unsupported', reason=str(error))
    return result


def _devices(track, paths):
    devices = []
    for container in track.iter('Devices'):
        for device in container:
            tag = device.tag
            status = 'stock_parameters_only' if tag in STOCK_STRUCTURAL else (
                'external_max_dsp_not_evaluated' if tag in MAX_DEVICES else 'unsupported_dsp')
            parameters = []
            for node in device.iter():
                if node.find('Manual') is not None:
                    parameters.append({'path': paths[node], 'manual': _scalar(_value(node, 'Manual')),
                                       'automation_targets': [x.get('Id') for x in node.findall('AutomationTarget')]})
            # Direct scalar settings capture EQ type/bands, mode, Q, device on/off,
            # and other configuration without embedding opaque plugin state blobs.
            scalars = [{'path': paths[n], 'value': _scalar(n.get('Value'))} for n in device.iter()
                       if 'Value' in n.attrib and len(n.get('Value', '')) <= 256
                       and not any(t in paths[n] for t in ('LastPresetRef', 'SourceContext', '/FileRef/'))]
            devices.append({'id': paths[device], 'native_id': device.get('Id'), 'class': tag,
                            'on': _scalar(_value(device, 'On/Manual')), 'coverage': status,
                            'parameters': parameters, 'saved_scalar_settings': scalars,
                            'dsp_rendered': False})
    return devices


def _clip(node, track_id, clip_id, scope, paths, deps_by_element, targets):
    loop = {n.tag: _scalar(n.get('Value')) for n in node.findall('Loop/*')}
    audio = node.tag == 'AudioClip'
    sample = node.find('SampleRef')
    ref = sample.find('FileRef') if sample is not None else None
    dep = deps_by_element.get(ref)
    markers = [{'native_id': m.get('Id'), 'source_seconds': finite(m.get('SecTime'), 'warp seconds'),
                'beat': finite(m.get('BeatTime'), 'warp beat')} for m in node.findall('WarpMarkers/WarpMarker')]
    warped = _scalar(_value(node, 'IsWarped')) if audio else None
    result = {'id': clip_id, 'track_id': track_id, 'native_clip_id': node.get('Id'),
              'name': _value(node, 'Name', ''), 'type': 'audio' if audio else 'midi',
              'scope': scope, 'xml_path': paths[node], 'disabled': _scalar(_value(node, 'Disabled', 'false')),
              'start_beat': _number(node, 'CurrentStart'), 'end_beat': _number(node, 'CurrentEnd'),
              'saved_time_attribute': _scalar(node.get('Time')), 'loop': loop,
              'loop_coordinate_unit': 'seconds' if audio and warped is False else 'source_pulses',
              'warped': warped, 'warp_mode': _scalar(_value(node, 'WarpMode')),
              'warp_markers': markers, 'warp_markers_active': warped is True,
              'source_dependency_id': dep['id'] if dep else None,
              'source_identity': {'saved_default_frames': _number(sample, 'DefaultDuration'),
                                  'saved_sample_rate': _number(sample, 'DefaultSampleRate'),
                                  'resolved_path': dep['resolved_path'] if dep else None,
                                  'sha256': dep['sha256'] if dep else None,
                                  'asset_id': dep['asset_id'] if dep else None,
                                  'header': dep['header'] if dep else None} if audio else None,
              'sample_gain_amplitude': _number(node, 'SampleVolume') if audio else None,
              'pitch_semitones': _number(node, 'PitchCoarse') if audio else None,
              'pitch_cents': _number(node, 'PitchFine') if audio else None,
              'clip_fade_enabled': _scalar(_value(node, 'Fade')),
              'fades': _tree(node.find('Fades')),
              'clip_envelopes': [_envelope(e, targets, paths) for e in node.findall('Envelopes/Envelopes/AutomationEnvelope')],
              'groove_id': _value(node, 'GrooveSettings/GrooveId'),
              'tempo_leader': _scalar(_value(node, 'IsSongTempoLeader', 'false'))}
    if audio:
        result['warp_mode_name'] = WARP_MODES.get(result['warp_mode'], 'unknown')
    else:
        # Preserve notes/velocity/probability/release IDs and expression structures.
        result['notes'] = _tree(node.find('Notes'))
        result['note_count'] = len(node.findall('.//MidiNoteEvent'))
    return result


def _mapping_reason(set_map, clip):
    if clip['type'] != 'audio':
        return 'MIDI clip timing is inventoried; no audio-source mapping exists'
    if clip['scope'] != 'arrangement':
        return 'Session clips have no fixed Arrangement placement'
    if clip['loop'].get('LoopOn') is not False:
        return 'Looping or unknown loop state is unsupported for source mapping'
    if clip['loop'].get('StartRelative') != 0:
        return 'Nonzero or unknown StartRelative semantics are not verified'
    if clip['tempo_leader']:
        return 'Clip tempo-leader interaction is not evaluated'
    if clip['groove_id'] not in (None, '-1'):
        return 'Active groove timing is not evaluated'
    if clip['start_beat'] is None or clip['end_beat'] is None or clip['end_beat'] <= clip['start_beat']:
        return 'Missing or invalid Arrangement bounds'
    if clip['loop'].get('LoopStart') is None:
        return 'Missing source start'
    if clip['warped'] is True:
        try:
            warp_coordinate(clip['warp_markers'], 0)
        except PocketError as error:
            return str(error)
    elif clip['warped'] is False:
        if set_map['tempo']['status'] != 'supported':
            return 'Natural source mapping requires supported host tempo'
        if clip['pitch_semitones'] not in (0, None) or clip['pitch_cents'] not in (0, None):
            return 'Unwarped transposition playback-rate semantics are not implemented'
    else:
        return 'Unknown Warp state'
    return None


def _find_clip(set_map, clip_id):
    if isinstance(clip_id, dict):
        matches = [c for c in set_map['clips'] if str(c['native_track_id']) == str(clip_id.get('track_id'))
                   and str(c['native_clip_id']) == str(clip_id.get('clip_id'))]
    else:
        matches = [c for c in set_map['clips'] if c['id'] == clip_id]
    if len(matches) != 1:
        raise PocketError(f'Clip identifier resolves to {len(matches)} instances; use its canonical scoped id')
    return matches[0]


def source_position(set_map: dict, clip_id: str | dict, arrangement_beat: float) -> dict:
    """Map one in-clip Arrangement beat to original seconds, or explicit unknown.

    Includes the exact endpoint for inspection/inversion. This is a saved
    coordinate model, not a sample-exact promise about rendered warp DSP.
    """
    clip = _find_clip(set_map, clip_id)
    beat = finite(arrangement_beat, 'arrangement beat')
    reason = _mapping_reason(set_map, clip)
    if reason:
        return {'status': 'unknown', 'clip_id': clip['id'], 'reason': reason}
    if not clip['start_beat'] <= beat <= clip['end_beat']:
        raise PocketError('Arrangement beat lies outside the clip instance')
    tempo = TempoMap(set_map['tempo']['points']) if set_map['tempo']['status'] == 'supported' else None
    pulse = clip['loop']['LoopStart'] + beat - clip['start_beat'] if clip['warped'] else None
    seconds = warp_coordinate(clip['warp_markers'], pulse, inverse=True) if clip['warped'] else (
        clip['loop']['LoopStart'] + tempo.between(clip['start_beat'], beat))
    header = clip['source_identity']['header']
    inside_source = None if not header else 0 <= seconds <= header['duration_seconds']
    return {'status': 'mapped', 'clip_id': clip['id'], 'arrangement_beat': beat,
            'arrangement_seconds': tempo.beat_to_seconds(beat) if tempo else None,
            'source_seconds': seconds, 'source_pulse': pulse,
            'source_frame_float': seconds * header['sample_rate'] if header else None,
            'within_decoded_source_bounds': inside_source,
            'basis': 'saved warp map' if clip['warped'] else 'Warp-off source clock plus integrated host tempo',
            'dsp_sample_exact': False}


def arrangement_position(set_map: dict, clip_id: str | dict, source_seconds: float) -> dict:
    """Inverse supported source mapping; reject out-of-instance source positions."""
    clip = _find_clip(set_map, clip_id)
    seconds = finite(source_seconds, 'source seconds')
    reason = _mapping_reason(set_map, clip)
    if reason:
        return {'status': 'unknown', 'clip_id': clip['id'], 'reason': reason}
    if clip['warped']:
        beat = clip['start_beat'] + warp_coordinate(clip['warp_markers'], seconds) - clip['loop']['LoopStart']
    else:
        tempo = TempoMap(set_map['tempo']['points'])
        beat = tempo.seconds_to_beat(tempo.beat_to_seconds(clip['start_beat']) + seconds - clip['loop']['LoopStart'])
    if beat < clip['start_beat'] - 1e-9 or beat > clip['end_beat'] + 1e-9:
        raise PocketError('Source position lies outside the selected clip instance')
    return source_position(set_map, clip['id'], min(clip['end_beat'], max(clip['start_beat'], beat)))


def inspect_set(path: str | Path, *, hash_sources: bool = False) -> dict:
    """Inspect one saved gzip/plain-XML Live set. Never modifies files or Live.

    Runtime output contains local paths. Keep those inspection artifacts outside
    a public repository. Source hashing is opt-in; audio headers are read only.
    """
    set_path = Path(path).expanduser().resolve()
    try:
        original_stamp = _stamp(set_path)
        payload = set_path.read_bytes()
        xml = gzip.decompress(payload) if payload[:2] == b'\x1f\x8b' else payload
        if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
            raise PocketError('XML entity declarations are not supported')
        root = ET.fromstring(xml)
    except (OSError, EOFError, zlib.error, ET.ParseError) as error:
        raise PocketError(f'Cannot read saved Ableton set: {error}') from error
    song = root.find('LiveSet')
    if root.tag != 'Ableton' or song is None:
        raise PocketError('Expected an Ableton document containing LiveSet')
    parents = {child: parent for parent in root.iter() for child in parent}
    paths = _paths(root)
    project_root = _project_root(set_path)
    targets = _targets(root, paths)
    dependencies = [_dependency(ref, f'dep:{i}', parents, paths, set_path, project_root, hash_sources)
                    for i, ref in enumerate(root.iter('FileRef'))]
    deps_by_element = dict(zip(root.iter('FileRef'), dependencies))
    warnings = []
    for dep in dependencies:
        if dep['runtime_dependency'] is True and dep['status'] != 'present':
            warnings.append(_warning('runtime_dependency_' + dep['status'],
                                     'Potential loaded media/device dependency needs resolution', dependency_id=dep['id']))
        elif dep['runtime_dependency'] is None:
            warnings.append(_warning('unclassified_dependency', 'File reference is retained without claiming load behavior', dependency_id=dep['id']))
        if dep.get('header_error'):
            warnings.append(_warning('unreadable_audio_header', 'Audio reference exists but its decoded header could not be read', dependency_id=dep['id']))
    tracks = list(song.findall('Tracks/*')) + [n for n in song if n.tag in ('MainTrack', 'MasterTrack', 'PreHearTrack')]
    native_track_counts = Counter(t.get('Id', t.tag) for t in tracks)
    result_tracks, clips = [], []
    for index, track in enumerate(tracks):
        native_id = track.get('Id', track.tag)
        track_id = f'track:{native_id}' + (f'@{index}' if native_track_counts[native_id] > 1 else '')
        track_clips = [c for c in track.iter() if c.tag in ('AudioClip', 'MidiClip')]
        local_counts = Counter(c.get('Id') for c in track_clips)
        canonical_ids = []
        for clip_index, node in enumerate(track_clips):
            clip_id = f'{track_id}/clip:{node.get("Id")}' + (f'@{clip_index}' if local_counts[node.get('Id')] > 1 else '')
            ancestors = _ancestors(node, parents)
            tags = {n.tag for n in ancestors}
            scope = 'arrangement' if {'ArrangerAutomation', 'MainSequencer'} <= tags else (
                'freeze_cache' if 'FreezeSequencer' in tags else
                ('session' if 'ClipSlot' in tags else 'unknown'))
            clip = _clip(node, track_id, clip_id, scope, paths, deps_by_element, targets)
            clip['native_track_id'] = native_id
            clips.append(clip)
            canonical_ids.append(clip_id)
        if any(n > 1 for n in local_counts.values()):
            warnings.append(_warning('duplicate_local_clip_id', 'Use canonical instance IDs, not the repeated local ID', track_id=track_id))
        devices = _devices(track, paths)
        for d in devices:
            if d['coverage'] in ('unsupported_dsp', 'external_max_dsp_not_evaluated'):
                warnings.append(_warning(d['coverage'], 'Saved device state does not establish its audible processing', device_id=d['id']))
        lanes = [_envelope(e, targets, paths) for e in track.findall('AutomationEnvelopes/Envelopes/AutomationEnvelope')]
        result_tracks.append({'id': track_id, 'native_id': native_id, 'type': track.tag, 'index': index,
                              'name': _value(track, 'Name/EffectiveName', _value(track, 'Name/UserName', '')),
                              'clip_ids': canonical_ids, 'devices': devices, 'automation': lanes,
                              'mixer': _tree(track.find('DeviceChain/Mixer')),
                              'routing': [_tree(track.find('DeviceChain/' + tag)) for tag in
                                          ('AudioInputRouting', 'AudioOutputRouting', 'MidiInputRouting', 'MidiOutputRouting')],
                              'frozen': _scalar(_value(track, 'Freeze'))})
    tempo = _tempo(song, targets, paths)
    if tempo['status'] != 'supported':
        warnings.append(_warning('unsupported_tempo', tempo['reason']))
    result = {'schema': SCHEMA, 'path': str(set_path), 'filename': set_path.name,
              'sha256': hashlib.sha256(payload).hexdigest(), 'creator': root.get('Creator'),
              'format_attributes': dict(root.attrib), 'project_root': str(project_root),
              'tracks': result_tracks, 'clips': clips, 'dependencies': dependencies,
              'automation_targets': targets, 'tempo': tempo,
              'transport': _tree(song.find('Transport')),
              'locators': [_tree(n) for n in song.findall('Locators/Locators/Locator')],
              'warnings': warnings, 'read_only': True,
              'scope': 'Saved arrangement and device intent; no live unsaved state, audio rendering, audibility or musical bar-one inference.'}
    for clip in clips:
        reason = _mapping_reason(result, clip)
        clip['mapping'] = {'status': 'unknown' if reason else 'supported', 'reason': reason}
        if reason:
            continue
        start = source_position(result, clip['id'], clip['start_beat'])
        end = source_position(result, clip['id'], clip['end_beat'])
        saved_end = clip['loop'].get('LoopEnd')
        saved_end_seconds = warp_coordinate(clip['warp_markers'], saved_end, inverse=True) if (
            clip['warped'] and saved_end is not None) else saved_end
        clip['source_cuts'] = {'start_seconds': start['source_seconds'],
                               'implied_end_seconds': end['source_seconds'],
                               'saved_loop_end_seconds': saved_end_seconds,
                               'implied_minus_saved_end_seconds': None if saved_end_seconds is None else end['source_seconds'] - saved_end_seconds,
                               'start_arrangement_seconds': start['arrangement_seconds'],
                               'end_arrangement_seconds': end['arrangement_seconds'],
                               'note': 'Saved markers and arrangement-implied end are separate observations, not proof of omitted rendered samples.'}
    result['summary'] = {'audio_tracks': sum(t['type'] == 'AudioTrack' for t in result_tracks),
                         'midi_tracks': sum(t['type'] == 'MidiTrack' for t in result_tracks),
                         'arrangement_audio_clips': sum(c['type'] == 'audio' and c['scope'] == 'arrangement' for c in clips),
                         'arrangement_midi_clips': sum(c['type'] == 'midi' and c['scope'] == 'arrangement' for c in clips),
                         'source_hashing_requested': hash_sources, 'warning_count': len(warnings)}
    try:
        if _stamp(set_path) != original_stamp:
            raise PocketError('Saved set changed during inspection; retry after saving completes')
    except OSError as error:
        raise PocketError(f'Saved set became unavailable during inspection: {error}') from error
    result['source_stability'] = 'Set device/inode/size/mtime unchanged during inspection; set hash binds the read bytes.'
    return result


def _eval_tempo_points(pts: list[tuple[float, float]], beat: float) -> float:
    if not pts:
        return 0.0
    if beat <= pts[0][0]:
        return pts[0][1]
    for idx in range(len(pts) - 1):
        b0, v0 = pts[idx]
        b1, v1 = pts[idx + 1]
        if beat <= b1:
            if b1 <= b0:
                return v1
            return v0 + (v1 - v0) * ((beat - b0) / (b1 - b0))
    return pts[-1][1]


def validate_als_integrity(
    path: str | Path,
    *,
    check_media: bool = True,
    check_project_cfg: bool = True,
    check_overlaps: bool = True,
    check_tempo_drift: bool = True,
    check_envelopes: bool = True,
    check_sample_volume: bool = True,
    check_solo_filter_drift: bool = True,
    strict_devices: bool = True,
    strict_solo_filters: bool = False,
    min_pointee_headroom: int = 5000,
    tempo_drift_tolerance_bpm: float = 0.05,
    solo_hpf_warn_hz: float = 65.0,
    solo_lpf_warn_hz: float = 12000.0,
    solo_filter_min_beats: float = 48.0,
    solo_filter_edge_pad_beats: float = 32.0,
) -> dict:
    """Validate Live 12 structural integrity gates (XML containers, list IDs, Pointee headroom,
    media, overlaps, envelope monotonicity/finiteness, clip SampleVolume bounds, and leaked
    solo-body EQ8 HPF/LPF filter ramps).

    Read-only structural verification. Never modifies the saved .als file or media.
    """
    if not isinstance(check_media, bool) or not isinstance(check_project_cfg, bool):
        raise PocketError('check_media and check_project_cfg must be booleans')
    if (
        not isinstance(check_overlaps, bool)
        or not isinstance(check_tempo_drift, bool)
        or not isinstance(check_envelopes, bool)
        or not isinstance(check_sample_volume, bool)
        or not isinstance(check_solo_filter_drift, bool)
        or not isinstance(strict_devices, bool)
        or not isinstance(strict_solo_filters, bool)
    ):
        raise PocketError(
            'check_overlaps, check_tempo_drift, check_envelopes, check_sample_volume, check_solo_filter_drift, strict_devices and strict_solo_filters must be booleans'
        )
    if isinstance(min_pointee_headroom, bool) or not isinstance(min_pointee_headroom, int) or min_pointee_headroom < 0:
        raise PocketError('min_pointee_headroom must be an integer >= 0')
    tol_bpm = finite(tempo_drift_tolerance_bpm, 'tempo_drift_tolerance_bpm')
    if tol_bpm < 0:
        raise PocketError('tempo_drift_tolerance_bpm must be >= 0')
    hpf_warn_hz = finite(solo_hpf_warn_hz, 'solo_hpf_warn_hz')
    lpf_warn_hz = finite(solo_lpf_warn_hz, 'solo_lpf_warn_hz')
    min_solo_b = finite(solo_filter_min_beats, 'solo_filter_min_beats')
    edge_pad_b = finite(solo_filter_edge_pad_beats, 'solo_filter_edge_pad_beats')
    if hpf_warn_hz <= 0 or lpf_warn_hz <= 0 or min_solo_b <= 0 or edge_pad_b < 0:
        raise PocketError('solo filter drift thresholds must be positive (edge_pad >= 0)')

    set_path = Path(path).expanduser().resolve()
    try:
        payload = set_path.read_bytes()
        xml = gzip.decompress(payload) if payload[:2] == b'\x1f\x8b' else payload
        if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
            raise PocketError('XML entity declarations are not supported')
        root = ET.fromstring(xml)
    except (OSError, EOFError, zlib.error, ET.ParseError) as error:
        raise PocketError(f'Cannot read saved Ableton set: {error}') from error
    song = root.find('LiveSet')
    if root.tag != 'Ableton' or song is None:
        raise PocketError('Expected an Ableton document containing LiveSet')

    als_sha256 = hashlib.sha256(payload).hexdigest()
    proj_dir = set_path.parent
    errors: list[dict] = []
    warnings: list[dict] = []

    # Gate 1: Zero Value="..." attributes on non-leaf XML container tags.
    non_leaf_tags = [node.tag for node in root.iter() if 'Value' in node.attrib and len(node) > 0]
    gate1_ok = len(non_leaf_tags) == 0
    if not gate1_ok:
        errors.append({
            'gate': 'gate1_non_leaf_value',
            'count': len(non_leaf_tags),
            'examples': dict(Counter(non_leaf_tags).most_common(10)),
            'message': 'Non-leaf container XML elements carry a Value attribute (corrupts Live 12 load)',
        })

    # Gate 2: Unique sibling Id attributes anywhere, plus contiguous <Devices> IDs (0, 1, 2, ...).
    duplicate_sibling_ids: list[dict] = []
    device_seq_errors: list[dict] = []

    def _walk_ids(node: ET.Element, xpath: str = '') -> None:
        cids = [ch.attrib['Id'] for ch in node if 'Id' in ch.attrib]
        if len(cids) != len(set(cids)):
            dups = sorted(k for k, count in Counter(cids).items() if count > 1)
            duplicate_sibling_ids.append({'path': xpath or node.tag, 'duplicate_ids': dups})
        if node.tag == 'Devices' and len(node) > 0:
            parsed: list[int] = []
            missing_or_bad = False
            for ch in node:
                raw_id = ch.attrib.get('Id')
                if raw_id is None:
                    device_seq_errors.append({'path': xpath or node.tag, 'detail': f'device {ch.tag} missing Id'})
                    missing_or_bad = True
                else:
                    try:
                        parsed.append(int(raw_id))
                    except ValueError:
                        device_seq_errors.append({'path': xpath or node.tag, 'detail': f'non-integer Id {raw_id!r}'})
                        missing_or_bad = True
            if not missing_or_bad:
                expected = list(range(len(parsed)))
                if parsed != expected:
                    device_seq_errors.append({
                        'path': xpath or node.tag,
                        'found': parsed,
                        'expected': expected,
                    })
        for ch in node:
            _walk_ids(ch, f'{xpath}/{ch.tag}' if xpath else ch.tag)

    _walk_ids(root)
    gate2_list_ok = len(duplicate_sibling_ids) == 0
    if not gate2_list_ok:
        errors.append({
            'gate': 'gate2_duplicate_sibling_ids',
            'count': len(duplicate_sibling_ids),
            'examples': duplicate_sibling_ids[:10],
            'message': 'Duplicate sibling Id attributes detected (triggers Live 12 Non-unique list ids error)',
        })
    gate2_devices_ok = len(device_seq_errors) == 0
    if not gate2_devices_ok:
        entry = {
            'gate': 'gate2_contiguous_devices',
            'count': len(device_seq_errors),
            'examples': device_seq_errors[:10],
            'message': 'Device chain <Devices> IDs are not contiguous 0..N-1',
        }
        if strict_devices:
            errors.append(entry)
        else:
            warnings.append(entry)

    # Gate 3: Global union of Pointee, *Target, ModulationSource IDs, orphan envelopes, NextPointeeId headroom.
    pt_union: dict[str, list[str]] = defaultdict(list)
    max_any_id = 0
    for el in root.iter():
        raw_id = el.attrib.get('Id')
        if raw_id is not None:
            try:
                iv = int(raw_id)
                if iv > max_any_id:
                    max_any_id = iv
            except ValueError:
                pass
            if el.tag == 'Pointee' or el.tag.endswith('Target') or el.tag == 'ModulationSource':
                pt_union[raw_id].append(el.tag)
    pt_dups = {k: v for k, v in pt_union.items() if len(v) > 1}
    if pt_dups:
        errors.append({
            'gate': 'gate3_duplicate_pointee_ids',
            'count': len(pt_dups),
            'examples': dict(list(pt_dups.items())[:10]),
            'message': 'Duplicate global Pointee/*Target/ModulationSource IDs (triggers Live 12 repair dialog)',
        })

    orphan_targets = [
        p.attrib.get('Value')
        for p in root.findall('.//AutomationEnvelope/EnvelopeTarget/PointeeId')
        if p.attrib.get('Value') not in pt_union
    ]
    if orphan_targets:
        errors.append({
            'gate': 'gate3_orphan_envelope_targets',
            'count': len(orphan_targets),
            'examples': orphan_targets[:10],
            'message': 'AutomationEnvelope references PointeeId absent from global target table',
        })

    np_el = song.find('NextPointeeId')
    next_pointee_id: int | None = None
    next_pointee_ok = False
    if np_el is None or 'Value' not in np_el.attrib:
        errors.append({
            'gate': 'gate3_next_pointee_headroom',
            'max_any_id': max_any_id,
            'next_pointee_id': None,
            'min_required': max_any_id + min_pointee_headroom + 1,
            'message': 'Missing LiveSet/NextPointeeId element',
        })
    else:
        try:
            next_pointee_id = int(np_el.attrib['Value'])
        except ValueError:
            next_pointee_id = None
        if next_pointee_id is None or next_pointee_id <= max_any_id + min_pointee_headroom:
            errors.append({
                'gate': 'gate3_next_pointee_headroom',
                'max_any_id': max_any_id,
                'next_pointee_id': next_pointee_id,
                'min_required': max_any_id + min_pointee_headroom + 1,
                'message': f'LiveSet/NextPointeeId ({next_pointee_id}) must exceed max_any_id ({max_any_id}) + {min_pointee_headroom}',
            })
        else:
            next_pointee_ok = True

    # Gate 4a: Ableton Project Info/Project8_1.cfg presence.
    cfg_path = proj_dir / 'Ableton Project Info' / 'Project8_1.cfg'
    project_cfg_present = cfg_path.is_file()
    if check_project_cfg and not project_cfg_present:
        errors.append({
            'gate': 'gate4_project_cfg',
            'expected_path': str(cfg_path),
            'message': 'Missing Ableton Project Info/Project8_1.cfg (Live may fail relative sample resolution)',
        })

    # Gate 4b: Referenced SampleRef/FileRef media files exist and are non-empty.
    referenced_samples = 0
    missing_samples: list[str] = []
    if check_media:
        for fref in root.findall('.//SampleRef/FileRef'):
            rel_el = fref.find('./RelativePath')
            path_el = fref.find('./Path')
            rel_s = rel_el.attrib.get('Value', '') if rel_el is not None else ''
            abs_s = path_el.attrib.get('Value', '') if path_el is not None else ''
            if not rel_s and not abs_s:
                continue
            referenced_samples += 1
            cand_rel = (proj_dir / rel_s) if rel_s else None
            cand_abs = Path(abs_s) if abs_s else None
            ok = False
            if cand_rel is not None and cand_rel.is_file() and cand_rel.stat().st_size > 0:
                ok = True
            elif cand_abs is not None and cand_abs.is_file() and cand_abs.stat().st_size > 0:
                ok = True
            if not ok:
                missing_samples.append(rel_s or abs_s)
        if missing_samples:
            errors.append({
                'gate': 'gate4_media_files',
                'referenced_count': referenced_samples,
                'missing_count': len(missing_samples),
                'examples': missing_samples[:10],
                'message': 'One or more referenced sample files are missing or zero-length',
            })

    # Gate 4c: Same-track arrangement clip overlaps & Gate 4d: BPM drift inside deck overlaps.
    same_track_overlaps: list[dict] = []
    deck_clips: list[tuple[str, float, float, str]] = []
    audio_tracks = song.findall('Tracks/AudioTrack')
    for idx, tr in enumerate(audio_tracks):
        tname = _value(tr, 'Name/EffectiveName', _value(tr, 'Name/UserName', f'Track{idx + 1}'))
        clips_on_track: list[tuple[float, float, str]] = []
        for clip in tr.findall('./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip'):
            cs = _value(clip, 'CurrentStart')
            ce = _value(clip, 'CurrentEnd')
            if cs is None or ce is None:
                continue
            s_val, e_val = float(cs), float(ce)
            cname = str(_value(clip, 'Name', '?'))
            clips_on_track.append((s_val, e_val, cname))
        clips_on_track.sort(key=lambda item: (item[0], item[1]))
        if check_overlaps:
            for prev_clip, next_clip in zip(clips_on_track, clips_on_track[1:]):
                if prev_clip[1] > next_clip[0] + 1e-4:
                    same_track_overlaps.append({
                        'track': str(tname),
                        'clip_a': prev_clip[2],
                        'clip_a_end_beat': round(prev_clip[1], 6),
                        'clip_b': next_clip[2],
                        'clip_b_start_beat': round(next_clip[0], 6),
                    })
        is_deck = idx < 2 or any(k in str(tname).lower() for k in ('deck', 'club', 'main', 'turntable'))
        if is_deck:
            for s_val, e_val, cname in clips_on_track:
                deck_clips.append((str(tname), s_val, e_val, cname))

    if check_overlaps and same_track_overlaps:
        errors.append({
            'gate': 'gate4_same_track_overlaps',
            'count': len(same_track_overlaps),
            'examples': same_track_overlaps[:10],
            'message': 'Same-track arrangement AudioClips overlap in beat time',
        })

    tempo_pts: list[tuple[float, float]] = []
    mt = song.find('MainTrack')
    if mt is None:
        mt = song.find('MasterTrack')
    if mt is not None:
        at = mt.find('./DeviceChain/Mixer/Tempo/AutomationTarget')
        if at is not None and 'Id' in at.attrib:
            tid = at.attrib['Id']
            for env in mt.findall('.//AutomationEnvelopes/Envelopes/AutomationEnvelope'):
                pid = env.find('./EnvelopeTarget/PointeeId')
                if pid is not None and pid.attrib.get('Value') == tid:
                    for fe in env.findall('./Automation/Events/FloatEvent'):
                        if 'Time' in fe.attrib and 'Value' in fe.attrib:
                            tempo_pts.append((float(fe.attrib['Time']), float(fe.attrib['Value'])))
                    break
    tempo_pts.sort(key=lambda x: x[0])

    overlap_tempo_drifts: list[dict] = []
    deck_overlap_count = 0
    if check_tempo_drift and tempo_pts:
        for i in range(len(deck_clips)):
            t1, s1, e1, n1 = deck_clips[i]
            for j in range(i + 1, len(deck_clips)):
                t2, s2, e2, n2 = deck_clips[j]
                if t1 == t2:
                    continue
                ov_s = max(s1, s2)
                ov_e = min(e1, e2)
                if ov_e - ov_s > 0.25:
                    deck_overlap_count += 1
                    vals = [
                        _eval_tempo_points(tempo_pts, ov_s),
                        _eval_tempo_points(tempo_pts, ov_e),
                    ] + [v for t, v in tempo_pts if ov_s < t < ov_e]
                    span_bpm = max(vals) - min(vals)
                    if span_bpm > tol_bpm:
                        overlap_tempo_drifts.append({
                            'overlap_beats': [round(ov_s, 4), round(ov_e, 4)],
                            'clip_a': n1,
                            'clip_b': n2,
                            'min_bpm': round(min(vals), 4),
                            'max_bpm': round(max(vals), 4),
                            'drift_bpm': round(span_bpm, 4),
                        })
        if overlap_tempo_drifts:
            errors.append({
                'gate': 'gate4_overlap_tempo_drift',
                'count': len(overlap_tempo_drifts),
                'examples': overlap_tempo_drifts[:10],
                'message': f'Tempo drifts by > {tol_bpm} BPM inside cross-deck clip overlaps',
            })

    # Gate 4e: AutomationEnvelope monotonic non-decreasing timestamps and finite FloatEvent values.
    envelope_violations: list[dict] = []
    envelopes_checked = 0
    envelope_events_checked = 0
    if check_envelopes:
        for env in song.findall('.//AutomationEnvelopes/Envelopes/AutomationEnvelope'):
            envelopes_checked += 1
            env_id = env.attrib.get('Id', '?')
            pid_el = env.find('./EnvelopeTarget/PointeeId')
            pointee_id = pid_el.attrib.get('Value', '?') if pid_el is not None else '?'
            events_parent = env.find('./Automation/Events')
            if events_parent is None:
                continue
            prev_t: float | None = None
            for ev in events_parent:
                envelope_events_checked += 1
                raw_t = ev.attrib.get('Time')
                if raw_t is not None:
                    try:
                        t_val = float(raw_t)
                    except ValueError:
                        t_val = float('nan')
                    if not math.isfinite(t_val):
                        envelope_violations.append({
                            'envelope_id': env_id,
                            'pointee_id': pointee_id,
                            'event_tag': ev.tag,
                            'reason': 'non_finite_time',
                            'time': raw_t,
                        })
                    else:
                        if prev_t is not None and t_val < prev_t - 1e-9:
                            envelope_violations.append({
                                'envelope_id': env_id,
                                'pointee_id': pointee_id,
                                'event_tag': ev.tag,
                                'reason': 'non_monotonic_time',
                                'prev_time': prev_t,
                                'time': t_val,
                            })
                        prev_t = t_val
                if ev.tag == 'FloatEvent':
                    raw_v = ev.attrib.get('Value')
                    if raw_v is not None:
                        try:
                            v_val = float(raw_v)
                        except ValueError:
                            v_val = float('nan')
                        if not math.isfinite(v_val):
                            envelope_violations.append({
                                'envelope_id': env_id,
                                'pointee_id': pointee_id,
                                'event_tag': ev.tag,
                                'reason': 'non_finite_value',
                                'time': raw_t,
                                'value': raw_v,
                            })
        if envelope_violations:
            errors.append({
                'gate': 'gate4_envelope_monotonicity',
                'count': len(envelope_violations),
                'examples': envelope_violations[:10],
                'message': 'One or more AutomationEnvelopes contain out-of-order timestamps or non-finite values',
            })

    # Gate 4f: Arrangement AudioClip SampleVolume finiteness and Ableton Live bounds [0.0, 2.0].
    sample_volume_violations: list[dict] = []
    clips_volume_checked = 0
    if check_sample_volume:
        for idx, tr in enumerate(audio_tracks):
            tname = str(_value(tr, 'Name/EffectiveName', _value(tr, 'Name/UserName', f'Track{idx + 1}')))
            for clip in tr.findall('./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip'):
                sv_raw = _value(clip, 'SampleVolume')
                if sv_raw is None:
                    continue
                clips_volume_checked += 1
                cname = str(_value(clip, 'Name', '?'))
                try:
                    sv_val = float(sv_raw)
                except (TypeError, ValueError):
                    sv_val = float('nan')
                if not math.isfinite(sv_val) or sv_val < 0.0 or sv_val > 2.0 + 1e-6:
                    sample_volume_violations.append({
                        'track': tname,
                        'clip': cname,
                        'sample_volume': sv_raw,
                        'valid_range': [0.0, 2.0],
                    })
        if sample_volume_violations:
            errors.append({
                'gate': 'gate4_sample_volume_bounds',
                'count': len(sample_volume_violations),
                'examples': sample_volume_violations[:10],
                'message': 'One or more arrangement AudioClips have non-finite or out-of-range SampleVolume (expected [0.0, 2.0])',
            })

    # Gate 4g: Unanchored solo-body EQ8 HPF/LPF linear ramp leak detection.
    # Catches silent sub-draining HPF ramps (e.g. 32 -> 136 Hz) or LPF leaks across solo clip
    # interiors while ignoring intentional track-wide static HPF lanes (e.g. 240-280 Hz aux weaves)
    # and short DJ sweeps (< solo_filter_min_beats).
    solo_filter_drifts: list[dict] = []
    solo_filter_spans_checked = 0
    if check_solo_filter_drift:
        def _extract_env_pts(tr_el: ET.Element, target_id: str) -> list[tuple[float, float]]:
            out: list[tuple[float, float]] = []
            for env in tr_el.findall('./AutomationEnvelopes/Envelopes/AutomationEnvelope'):
                pid_el = env.find('./EnvelopeTarget/PointeeId')
                if pid_el is None or pid_el.attrib.get('Value') != target_id:
                    continue
                for fe in env.findall('./Automation/Events/FloatEvent'):
                    try:
                        t_v = float(fe.attrib['Time'])
                        v_v = float(fe.attrib['Value'])
                    except (KeyError, ValueError):
                        continue
                    if t_v < -1000.0 or not (math.isfinite(t_v) and math.isfinite(v_v)):
                        continue
                    out.append((t_v, v_v))
                break
            out.sort(key=lambda pair: pair[0])
            return out

        def _subtract_intervals(span: tuple[float, float], cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
            rem = [span]
            for c0, c1 in cuts:
                nxt: list[tuple[float, float]] = []
                for r0, r1 in rem:
                    if c1 <= r0 or c0 >= r1:
                        nxt.append((r0, r1))
                    else:
                        if c0 > r0:
                            nxt.append((r0, c0))
                        if c1 < r1:
                            nxt.append((c1, r1))
                rem = nxt
            return rem

        # Collect per-track EQ8 HPF/LPF envelopes and arrangement clips.
        track_filter_meta: list[dict] = []
        for idx, tr in enumerate(audio_tracks):
            tname = str(_value(tr, 'Name/EffectiveName', _value(tr, 'Name/UserName', f'Track{idx + 1}')))
            eq8 = tr.find('./DeviceChain/DeviceChain/Devices/Eq8')
            hp_pts: list[tuple[float, float]] = []
            lp_pts: list[tuple[float, float]] = []
            hp_manual: float | None = None
            lp_manual: float | None = None
            if eq8 is not None:
                hp_at = eq8.find('./Bands.0/ParameterA/Freq/AutomationTarget')
                if hp_at is not None and 'Id' in hp_at.attrib:
                    hp_pts = _extract_env_pts(tr, hp_at.attrib['Id'])
                hp_m = _number(eq8, 'Bands.0/ParameterA/Freq/Manual')
                if hp_m is not None:
                    hp_manual = float(hp_m)
                lp_at = eq8.find('./Bands.7/ParameterA/Freq/AutomationTarget')
                if lp_at is not None and 'Id' in lp_at.attrib:
                    lp_pts = _extract_env_pts(tr, lp_at.attrib['Id'])
                lp_m = _number(eq8, 'Bands.7/ParameterA/Freq/Manual')
                if lp_m is not None:
                    lp_manual = float(lp_m)
            clips_tr: list[tuple[float, float, str]] = []
            for clip in tr.findall('./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip'):
                cs = _number(clip, 'CurrentStart')
                ce = _number(clip, 'CurrentEnd')
                if cs is not None and ce is not None and float(ce) > float(cs):
                    clips_tr.append((float(cs), float(ce), str(_value(clip, 'Name', '?'))))
            # Classify full-range decks (tracks whose HPF baseline is <= hpf_warn_hz) for cross-deck overlap exclusion.
            hp_base = hp_pts[0][1] if hp_pts else (hp_manual if hp_manual is not None else 32.0)
            is_fullrange = (hp_base <= hpf_warn_hz) or (hp_pts and min(v for _, v in hp_pts) <= hpf_warn_hz)
            track_filter_meta.append({
                'idx': idx,
                'name': tname,
                'hp_pts': hp_pts,
                'lp_pts': lp_pts,
                'hp_manual': hp_manual,
                'lp_manual': lp_manual,
                'clips': clips_tr,
                'is_fullrange': bool(is_fullrange),
            })

        sample_step = 2.0
        for tm in track_filter_meta:
            if not tm['clips']:
                continue
            other_deck_clips: list[tuple[float, float]] = [
                (c0, c1)
                for om in track_filter_meta
                if om['idx'] != tm['idx'] and om['is_fullrange']
                for (c0, c1, _) in om['clips']
            ]
            for c0, c1, cname in tm['clips']:
                inner0 = c0 + edge_pad_b
                inner1 = c1 - edge_pad_b
                if inner1 - inner0 < min_solo_b:
                    continue
                solo_spans = _subtract_intervals((inner0, inner1), other_deck_clips)
                for s0, s1 in solo_spans:
                    if s1 - s0 < min_solo_b:
                        continue
                    solo_filter_spans_checked += 1
                    n_steps = max(2, int((s1 - s0) / sample_step) + 1)
                    beats_grid = [s0 + (s1 - s0) * (k / (n_steps - 1)) for k in range(n_steps)]
                    step_len = (s1 - s0) / max(n_steps - 1, 1)

                    # Check HPF drift (only when track is full-range OR envelope actively ramps across solo interior).
                    if tm['hp_pts']:
                        vals_hp = [_eval_tempo_points(tm['hp_pts'], b) for b in beats_grid]
                        span_var_hp = max(vals_hp) - min(vals_hp)
                        if tm['is_fullrange'] or span_var_hp >= 5.0:
                            run_start: float | None = None
                            run_vals: list[float] = []
                            for b_cur, v_cur in zip(beats_grid, vals_hp):
                                if v_cur > hpf_warn_hz:
                                    if run_start is None:
                                        run_start = b_cur
                                    run_vals.append(v_cur)
                                else:
                                    if run_start is not None:
                                        run_dur = (len(run_vals) - 1) * step_len
                                        if run_dur >= min_solo_b:
                                            solo_filter_drifts.append({
                                                'track': tm['name'],
                                                'clip': cname,
                                                'filter': 'eq8_hpf',
                                                'beat_start': round(run_start, 2),
                                                'beat_end': round(run_start + run_dur, 2),
                                                'duration_beats': round(run_dur, 2),
                                                'min_hz': round(min(run_vals), 2),
                                                'max_hz': round(max(run_vals), 2),
                                                'threshold_hz': hpf_warn_hz,
                                            })
                                        run_start = None
                                        run_vals = []
                            if run_start is not None:
                                run_dur = (len(run_vals) - 1) * step_len
                                if run_dur >= min_solo_b:
                                    solo_filter_drifts.append({
                                        'track': tm['name'],
                                        'clip': cname,
                                        'filter': 'eq8_hpf',
                                        'beat_start': round(run_start, 2),
                                        'beat_end': round(run_start + run_dur, 2),
                                        'duration_beats': round(run_dur, 2),
                                        'min_hz': round(min(run_vals), 2),
                                        'max_hz': round(max(run_vals), 2),
                                        'threshold_hz': hpf_warn_hz,
                                    })

                    # Check LPF drift (depressed below lpf_warn_hz across >= min_solo_b beats).
                    if tm['lp_pts']:
                        lp_base = tm['lp_pts'][0][1]
                        vals_lp = [_eval_tempo_points(tm['lp_pts'], b) for b in beats_grid]
                        span_var_lp = max(vals_lp) - min(vals_lp)
                        if lp_base >= lpf_warn_hz or max(v for _, v in tm['lp_pts']) >= lpf_warn_hz or span_var_lp >= 500.0:
                            run_start = None
                            run_vals = []
                            for b_cur, v_cur in zip(beats_grid, vals_lp):
                                if v_cur < lpf_warn_hz:
                                    if run_start is None:
                                        run_start = b_cur
                                    run_vals.append(v_cur)
                                else:
                                    if run_start is not None:
                                        run_dur = (len(run_vals) - 1) * step_len
                                        if run_dur >= min_solo_b:
                                            solo_filter_drifts.append({
                                                'track': tm['name'],
                                                'clip': cname,
                                                'filter': 'eq8_lpf',
                                                'beat_start': round(run_start, 2),
                                                'beat_end': round(run_start + run_dur, 2),
                                                'duration_beats': round(run_dur, 2),
                                                'min_hz': round(min(run_vals), 2),
                                                'max_hz': round(max(run_vals), 2),
                                                'threshold_hz': lpf_warn_hz,
                                            })
                                        run_start = None
                                        run_vals = []
                            if run_start is not None:
                                run_dur = (len(run_vals) - 1) * step_len
                                if run_dur >= min_solo_b:
                                    solo_filter_drifts.append({
                                        'track': tm['name'],
                                        'clip': cname,
                                        'filter': 'eq8_lpf',
                                        'beat_start': round(run_start, 2),
                                        'beat_end': round(run_start + run_dur, 2),
                                        'duration_beats': round(run_dur, 2),
                                        'min_hz': round(min(run_vals), 2),
                                        'max_hz': round(max(run_vals), 2),
                                        'threshold_hz': lpf_warn_hz,
                                    })

        if solo_filter_drifts:
            finding = {
                'gate': 'gate4_solo_filter_drift',
                'count': len(solo_filter_drifts),
                'examples': solo_filter_drifts[:10],
                'message': (
                    f'Detected {len(solo_filter_drifts)} sustained EQ8 HPF/LPF filter drift(s) >= {min_solo_b:.0f} beats '
                    'across solo clip interiors (possible unanchored linear automation ramp)'
                ),
            }
            if strict_solo_filters:
                errors.append(finding)
            else:
                warnings.append(finding)

    return {
        'schema': ALS_INTEGRITY_SCHEMA,
        'path': str(set_path),
        'als_sha256': als_sha256,
        'passed': len(errors) == 0,
        'error_count': len(errors),
        'warning_count': len(warnings),
        'gates': {
            'gate1_non_leaf_value': gate1_ok,
            'gate2_unique_list_ids': gate2_list_ok,
            'gate2_contiguous_devices': gate2_devices_ok,
            'gate3_global_pointees': len(pt_dups) == 0 and len(orphan_targets) == 0,
            'gate3_next_pointee_headroom': next_pointee_ok,
            'gate4_project_cfg': project_cfg_present if check_project_cfg else None,
            'gate4_media_files': (len(missing_samples) == 0) if check_media else None,
            'gate4_same_track_overlaps': (len(same_track_overlaps) == 0) if check_overlaps else None,
            'gate4_overlap_tempo_drift': (len(overlap_tempo_drifts) == 0) if check_tempo_drift else None,
            'gate4_envelope_monotonicity': (len(envelope_violations) == 0) if check_envelopes else None,
            'gate4_sample_volume_bounds': (len(sample_volume_violations) == 0) if check_sample_volume else None,
            'gate4_solo_filter_drift': (len(solo_filter_drifts) == 0) if check_solo_filter_drift else None,
        },
        'metrics': {
            'max_any_id': max_any_id,
            'next_pointee_id': next_pointee_id,
            'pointee_headroom': (next_pointee_id - max_any_id) if next_pointee_id is not None else None,
            'referenced_samples': referenced_samples,
            'missing_samples': len(missing_samples),
            'deck_overlaps_checked': deck_overlap_count,
            'tempo_points_checked': len(tempo_pts),
            'envelopes_checked': envelopes_checked,
            'envelope_events_checked': envelope_events_checked,
            'clips_volume_checked': clips_volume_checked,
            'solo_filter_spans_checked': solo_filter_spans_checked,
            'solo_filter_drifts': len(solo_filter_drifts),
        },
        'errors': errors,
        'warnings': warnings,
        'read_only': True,
    }
