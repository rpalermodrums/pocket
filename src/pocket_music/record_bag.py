# SPDX-License-Identifier: AGPL-3.0-only
"""Immutable local catalogues; attributed annotation is not measured sound."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from .assets import identify_audio, sha256_file
from .aural_store import _reader
from .errors import PocketError
from .selection_types import AuralBagTrackInput, BagHandle, BagTrackInput, MusicalProfile

TRACK_KEYS = frozenset(BagTrackInput.__annotations__)
AURAL_TRACK_KEYS = frozenset(AuralBagTrackInput.__annotations__)
PROFILE_KEYS = frozenset(MusicalProfile.__annotations__)
_ACOUSTIC_PROFILE_KEYS = frozenset({
    'energy', 'bpm', 'bpm_candidates', 'key', 'sub_bass_weight', 'spectral_centroid',
    'syncopation', 'intro_chroma', 'outro_chroma', 'integrated_lufs', 'crest_factor_db',
    'tonal_confidence', 'modulation_detected',
})


def _text(value, label, maximum=300, *, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise PocketError(f'{label} must be a nonempty string of at most {maximum} characters')
    return value


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise PocketError(f'{label} must be a finite number from {low} to {high}')
    return value


def _strings(value, label, *, maximum=100, item_maximum=300):
    if not isinstance(value, list) or len(value) > maximum:
        raise PocketError(f'{label} must be a list of at most {maximum} strings')
    for item in value:
        _text(item, label, item_maximum)
    return value


def _version(path):
    try:
        stat = path.stat()
    except OSError as error:
        raise PocketError(f'Cannot inspect local audio: {error}') from error
    return {'device': stat.st_dev, 'inode': stat.st_ino, 'size': stat.st_size,
            'mtime_ns': stat.st_mtime_ns, 'ctime_ns': stat.st_ctime_ns}


def _digest_json(value):
    payload = (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + '\n').encode()
    return payload, hashlib.sha256(payload).hexdigest()


def _write_manifest(manifest, output_dir, filename, handle_schema):
    """Publish only in a newly created directory; never overwrite a prior trial."""
    payload, digest = _digest_json(manifest)
    directory = Path(output_dir).expanduser().resolve()
    created = False
    try:
        directory.mkdir(parents=True, exist_ok=False)
        created = True
        path = directory / filename
        with path.open('xb') as stream:
            stream.write(payload)
        with (directory / (filename + '.sha256')).open('x') as stream:
            stream.write(digest + '\n')
    except OSError as error:
        if created:
            shutil.rmtree(directory)
        raise PocketError(f'Cannot create a new immutable output directory: {error}') from error
    return {'schema': handle_schema, 'path': str(path), 'sha256': digest}


def _load_manifest(handle, handle_schema, manifest_schema):
    if (not isinstance(handle, dict) or handle.get('schema') != handle_schema
            or not isinstance(handle.get('path'), str) or not isinstance(handle.get('sha256'), str)):
        raise PocketError(f'Expected a {handle_schema} handle')
    path = Path(handle['path']).expanduser()
    if not path.is_absolute():
        raise PocketError('Manifest handle path must be absolute')
    try:
        before = _version(path)
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        seal = path.with_name(path.name + '.sha256').read_text().strip()
        if digest != handle['sha256'] or seal != digest:
            raise PocketError('Manifest identity or seal mismatch')
        manifest = json.loads(payload)
        if not isinstance(manifest, dict) or manifest.get('schema') != manifest_schema:
            raise PocketError('Unsupported manifest schema')
        if _version(path) != before:
            raise PocketError('Manifest changed while loading')
        return manifest
    except (OSError, ValueError) as error:
        raise PocketError(f'Cannot load sealed manifest: {error}') from error


def _validate_profile(profile):
    if not isinstance(profile, dict) or set(profile) - PROFILE_KEYS:
        raise PocketError('Profile must use the shared attributed musical fields')
    if not profile:
        return
    if profile.get('provenance') not in ('user', 'agent_hypothesis', 'measured'):
        raise PocketError('A nonempty profile needs user, agent_hypothesis or measured provenance')
    for key in ('energy', 'vocal_density', 'sub_bass_weight', 'syncopation'):
        if profile.get(key) is not None:
            _number(profile[key], key, 0, 1)
    if profile.get('spectral_centroid') is not None:
        _number(profile['spectral_centroid'], 'spectral_centroid', 0, 200000)
    if profile.get('integrated_lufs') is not None:
        _number(profile['integrated_lufs'], 'integrated_lufs', -120, 12)
    if profile.get('crest_factor_db') is not None:
        _number(profile['crest_factor_db'], 'crest_factor_db', 0, 100)
    if profile.get('tonal_confidence') is not None:
        _number(profile['tonal_confidence'], 'tonal_confidence', -1, 1)
    if profile.get('modulation_detected') is not None and not isinstance(profile['modulation_detected'], bool):
        raise PocketError('modulation_detected must be a boolean or null')
    for key in ('intro_chroma', 'outro_chroma'):
        if profile.get(key) is not None:
            vec = profile[key]
            if not isinstance(vec, list) or len(vec) != 12:
                raise PocketError(f'{key} must be a 12-element pitch-class vector')
            for value in vec:
                _number(value, f'{key} element', 0, 1e9)
    if profile.get('bpm') is not None:
        _number(profile['bpm'], 'profile bpm', 20, 400)
    if profile.get('bpm_candidates') is not None:
        values = profile['bpm_candidates']
        if not isinstance(values, list) or len(values) > 8:
            raise PocketError('bpm_candidates must be a list of at most 8 numbers')
        for value in values:
            _number(value, 'bpm candidate', 20, 400)
    for key in ('tags', 'roles'):
        if profile.get(key) is not None:
            _strings(profile[key], key, maximum=50)
    for key, maximum in (('key', 100), ('notes', 4000)):
        if profile.get(key) is not None:
            _text(profile[key], key, maximum, empty=True)


def _prepare_tracks(tracks, *, allow_aural_path: bool = False):
    if not isinstance(tracks, list) or not tracks or len(tracks) > 10000:
        raise PocketError('tracks must contain from 1 to 10000 record entries')
    allowed_keys = AURAL_TRACK_KEYS if allow_aural_path else TRACK_KEYS
    prepared, seen = [], set()
    for input_track in tracks:
        if not isinstance(input_track, dict) or set(input_track) - allowed_keys:
            raise PocketError('Track input contains unsupported fields; derived audio is not caller input')
        track = deepcopy(input_track)
        key = _text(track.get('track_id'), 'track_id', 200)
        if key != key.strip():
            raise PocketError('track_id must not contain surrounding whitespace')
        if key in seen:
            raise PocketError(f'Duplicate track_id: {key}')
        seen.add(key)
        _text(track.get('title'), 'title', 500)
        _strings(track.get('artists'), 'artists', maximum=50)
        text_fields = [('spotify_uri', 1024), ('album', 500), ('version_note', 4000), ('local_path', 4096)]
        if allow_aural_path:
            text_fields.append(('aural_path', 4096))
        for name, maximum in text_fields:
            if track.get(name) is not None:
                _text(track[name], name, maximum)
        for name in ('explicit', 'available'):
            if track.get(name) is not None and not isinstance(track[name], bool):
                raise PocketError(f'{name} must be a boolean or null')
        if track.get('catalog_source') is not None and track['catalog_source'] not in ('spotify_ui', 'spotify_api', 'user_list', 'local_manifest'):
            raise PocketError('Unsupported catalog_source')
        if track.get('duration_seconds') is not None:
            _number(track['duration_seconds'], 'duration_seconds', .001, 86400)
        if track.get('profile') is not None:
            _validate_profile(track['profile'])
        if track.get('expected_audio_sha256') is not None:
            digest = track['expected_audio_sha256']
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(c not in '0123456789abcdef' for c in digest)):
                raise PocketError('expected_audio_sha256 must be a lowercase SHA-256 digest')
            if not track.get('local_path') and not (allow_aural_path and track.get('aural_path')):
                raise PocketError('expected_audio_sha256 requires local_path')
        if track.get('local_path'):
            reference = Path(track['local_path']).expanduser().absolute()
            source = reference.resolve()
            before = _version(source)
            identity = identify_audio(source)
            if _version(source) != before:
                raise PocketError('Audio changed during record-bag identification')
            if track.get('expected_audio_sha256') not in (None, identity['sha256']):
                raise PocketError(f'Local recording identity mismatch: {key}')
            track['audio'] = {'status': 'identified', 'identity': identity, 'file_version': before,
                              'reference_path': str(reference)}
        if track.get('regions') is not None:
            if not isinstance(track['regions'], list) or len(track['regions']) > 100 or 'audio' not in track:
                raise PocketError('Source regions require identified local audio and at most 100 regions')
            for region in track['regions']:
                if not isinstance(region, dict) or set(region) - {'start_frame', 'frames', 'role', 'note'}:
                    raise PocketError('Unsupported source-region fields')
                start, frames = region.get('start_frame'), region.get('frames')
                if (isinstance(start, bool) or not isinstance(start, int) or start < 0
                        or isinstance(frames, bool) or not isinstance(frames, int) or frames <= 0
                        or start + frames > track['audio']['identity']['frames']):
                    raise PocketError('Source region must lie inside complete recording frames')
                _text(region.get('role'), 'region role', 300)
                if region.get('note') is not None:
                    _text(region['note'], 'region note', 4000, empty=True)
        prepared.append(track)
    return prepared


def _check_audio_versions(tracks):
    for track in tracks:
        if 'audio' in track:
            audio = track['audio']
            if _version(Path(audio['identity']['local_path'])) != audio['file_version']:
                raise PocketError(f'Stale local audio for {track["track_id"]}; create a new bag revision')
            if Path(audio['reference_path']).resolve() != Path(audio['identity']['local_path']):
                raise PocketError(f'Local reference retargeted for {track["track_id"]}; create a new bag revision')


def _bag_summary(tracks, *, measured_musical_properties_added: int = 0):
    return {'track_count': len(tracks), 'identified_local_audio': sum('audio' in t for t in tracks),
            'catalog_only': sum('audio' not in t and 'aural' not in t for t in tracks),
            'unavailable': sum(t.get('available') is False for t in tracks),
            'with_attributed_profile': sum(bool(t.get('profile')) for t in tracks),
            'full_track_duration_known_count': sum(
                'audio' in t or 'aural' in t or t.get('duration_seconds') is not None for t in tracks),
            'measured_musical_properties_added': measured_musical_properties_added}


def _finite_number(value, low: float = -math.inf, high: float = math.inf) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if not low <= value <= high:
        return None
    return float(value)


def _l1_chroma(vectors: list[list[float]]) -> list[float] | None:
    if not vectors:
        return None
    accum = [0.0] * 12
    for vec in vectors:
        for i in range(12):
            accum[i] += max(0.0, float(vec[i]))
    total = sum(accum)
    if total <= 1e-12:
        return None
    return [round(v / total, 6) for v in accum]


def _extract_aural_profile(
    aural_path: str,
    *,
    expected_audio_identity: dict | None = None,
    expected_sha256: str | None = None,
) -> tuple[dict, dict]:
    aural_ref = Path(aural_path).expanduser().absolute()
    resolved = aural_ref.resolve()
    before = _version(resolved)
    aural_sha256 = sha256_file(resolved)
    with _reader(str(resolved)) as (db, meta):
        if _version(resolved) != before:
            raise PocketError('AURAL file changed during extraction')
        source_meta = meta['source']
        if expected_sha256 is not None and source_meta.get('sha256') != expected_sha256:
            raise PocketError('AURAL source sha256 does not match expected_audio_sha256')
        if expected_audio_identity is not None:
            for field in ('sha256', 'frames', 'sample_rate', 'channels'):
                if source_meta.get(field) != expected_audio_identity.get(field):
                    raise PocketError(
                        f'AURAL source {field} ({source_meta.get(field)}) does not match '
                        f'local audio ({expected_audio_identity.get(field)})'
                    )

        sr = int(source_meta['sample_rate'])
        total_frames = int(source_meta['frames'])
        dur_sec = total_frames / sr
        measured: dict = {}

        # 1. Rhythm grid / tempo hypotheses
        grid_rows = [
            json.loads(r['value'])
            for r in db.execute(
                "SELECT value FROM records WHERE layer IN ('rhythm.grid', 'x.pocket.grid_hypothesis') ORDER BY id"
            )
        ]
        grid_rows.sort(key=lambda h: (h.get('rank', 9999) if isinstance(h.get('rank'), int) else 9999))
        top_origin_sec = 0.0
        top_inlier_fraction: float | None = None
        bpm_candidates: list[float] = []
        for hyp in grid_rows:
            bpm_val = _finite_number(hyp.get('bpm'), 20.0, 400.0)
            if bpm_val is not None and round(bpm_val, 4) not in bpm_candidates:
                bpm_candidates.append(round(bpm_val, 4))
        if grid_rows:
            top = grid_rows[0]
            top_bpm = _finite_number(top.get('bpm'), 20.0, 400.0)
            if top_bpm is not None:
                measured['bpm'] = round(top_bpm, 4)
            orig = _finite_number(top.get('origin_seconds'), -60.0, 86400.0)
            if orig is not None:
                top_origin_sec = orig
            inlier = _finite_number(top.get('inlier_fraction'), 0.0, 1.0)
            if inlier is not None:
                top_inlier_fraction = inlier
        else:
            tempo_rows = [
                json.loads(r['value'])
                for r in db.execute("SELECT value FROM records WHERE layer='rhythm.tempo' ORDER BY id")
            ]
            for trow in tempo_rows:
                bpm_val = _finite_number(trow.get('bpm'), 20.0, 400.0)
                if bpm_val is not None:
                    rounded = round(bpm_val, 4)
                    if 'bpm' not in measured:
                        measured['bpm'] = rounded
                    if rounded not in bpm_candidates:
                        bpm_candidates.append(rounded)
        if bpm_candidates:
            measured['bpm_candidates'] = bpm_candidates[:8]

        # 2. Whole-recording harmony chroma profile
        chroma_row = db.execute(
            "SELECT value FROM records WHERE layer='harmony.chroma' AND producer='pocket.harmony.chroma-profile/v1' "
            "ORDER BY id LIMIT 1"
        ).fetchone()
        if chroma_row is not None:
            chroma_val = json.loads(chroma_row['value'])
            top_key = chroma_val.get('top_key')
            if isinstance(top_key, str) and top_key.strip() and len(top_key) <= 100:
                measured['key'] = top_key.strip()
            conf = _finite_number(chroma_val.get('tonal_confidence'), -1.0, 1.0)
            if conf is not None:
                measured['tonal_confidence'] = round(conf, 4)
            if isinstance(chroma_val.get('modulation_detected'), bool):
                measured['modulation_detected'] = chroma_val['modulation_detected']

        # 3. Windowed Peek chroma -> intro_chroma / outro_chroma
        peek_rows = db.execute(
            "SELECT start_frame, end_frame, value FROM records WHERE layer='harmony.chroma' "
            "AND producer LIKE 'pocket.peek/%' ORDER BY start_frame, end_frame"
        ).fetchall()
        valid_chroma: list[tuple[float, float, list[float]]] = []
        for row in peek_rows:
            val = json.loads(row['value'])
            pce = val.get('pitch_class_energy')
            if isinstance(pce, list) and len(pce) == 12:
                nums = [_finite_number(x, 0.0, 1e9) for x in pce]
                if all(x is not None for x in nums):
                    valid_chroma.append((row['start_frame'] / sr, row['end_frame'] / sr, [float(x) for x in nums]))
        if valid_chroma:
            edge_sec = min(32.0, 0.25 * dur_sec)
            intro_vecs = [v for s0, _s1, v in valid_chroma if s0 < edge_sec]
            if not intro_vecs:
                intro_vecs = [v for _, _, v in valid_chroma[:min(4, len(valid_chroma))]]
            outro_vecs = [v for _s0, s1, v in valid_chroma if s1 > (dur_sec - edge_sec)]
            if not outro_vecs:
                outro_vecs = [v for _, _, v in valid_chroma[-min(4, len(valid_chroma)):]]
            intro_vec = _l1_chroma(intro_vecs)
            outro_vec = _l1_chroma(outro_vecs)
            if intro_vec is not None:
                measured['intro_chroma'] = intro_vec
            if outro_vec is not None:
                measured['outro_chroma'] = outro_vec

        # 4. Signal windows -> sub_bass_weight, spectral_centroid, fallback active_rms_dbfs
        win_rows = db.execute(
            "SELECT start_frame, end_frame, producer, value FROM records WHERE layer='signal.window' "
            "ORDER BY start_frame, end_frame"
        ).fetchall()
        by_producer: dict[str, list[tuple[int, dict]]] = {}
        for row in win_rows:
            by_producer.setdefault(row['producer'], []).append(
                (int(row['end_frame'] - row['start_frame']), json.loads(row['value']))
            )
        chosen_wins: list[tuple[int, dict]] = []
        for prod in ('pocket.signal.rectangular/v2', 'pocket.signal.rectangular/v1', 'pocket.signal.live-runs/v1'):
            if prod in by_producer:
                chosen_wins = by_producer[prod]
                break
        if not chosen_wins and by_producer:
            chosen_wins = next(iter(by_producer.values()))

        active_wins = [
            (w, val) for w, val in chosen_wins
            if (_finite_number(val.get('mean_square'), 0.0) or 0.0) > 10 ** (-55 / 10)
        ]
        if not active_wins:
            active_wins = [
                (w, val) for w, val in chosen_wins
                if (_finite_number(val.get('mean_square'), 0.0) or 0.0) > 1e-12
            ]
        active_rms_dbfs: float | None = None
        if active_wins:
            tot_w = sum(w for w, _ in active_wins)
            tot_ms = sum(w * float(val['mean_square']) for w, val in active_wins)
            if tot_w > 0 and tot_ms > 0:
                active_rms_dbfs = 10.0 * math.log10(tot_ms / tot_w)

            low_wins = [(w, val) for w, val in active_wins if _finite_number(val.get('low_power'), 0.0) is not None]
            if low_wins:
                low_num = sum(w * float(val['low_power']) for w, val in low_wins)
                low_den = sum(w * float(val['mean_square']) for w, val in low_wins)
                if low_den > 1e-15:
                    measured['sub_bass_weight'] = round(min(1.0, max(0.0, low_num / low_den)), 6)

            cent_wins = [
                (w, val) for w, val in active_wins
                if _finite_number(val.get('centroid_hz'), 0.0, 200000.0) is not None
            ]
            if cent_wins:
                cent_num = sum(w * float(val['mean_square']) * float(val['centroid_hz']) for w, val in cent_wins)
                cent_den = sum(w * float(val['mean_square']) for w, val in cent_wins)
                if cent_den > 1e-15:
                    measured['spectral_centroid'] = round(cent_num / cent_den, 3)

        # 5. Signal loudness -> integrated_lufs, crest_factor_db, energy
        loud_rows = [
            json.loads(r['value'])
            for r in db.execute("SELECT value FROM records WHERE layer='signal.loudness' ORDER BY id")
        ]
        whole_loud = next((r for r in loud_rows if r.get('scope') == 'whole_recording'), loud_rows[0] if loud_rows else None)
        lufs_for_energy: float | None = None
        if whole_loud is not None:
            lufs = _finite_number(whole_loud.get('integrated_lufs'), -120.0, 12.0)
            if lufs is not None:
                measured['integrated_lufs'] = round(lufs, 3)
                if lufs > -70.0:
                    lufs_for_energy = lufs
            crest = _finite_number(whole_loud.get('crest_factor_db'), 0.0, 100.0)
            if crest is not None:
                measured['crest_factor_db'] = round(crest, 3)
        energy_ref = lufs_for_energy if lufs_for_energy is not None else active_rms_dbfs
        if energy_ref is not None:
            measured['energy'] = round(min(1.0, max(0.0, (energy_ref + 32.0) / 26.0)), 4)

        # 6. Syncopation from rhythm.attack relative to top grid
        attack_rows = db.execute(
            "SELECT start_frame, value FROM records WHERE layer='rhythm.attack' "
            "AND producer='pocket.rhythm.drum-bands/v1' ORDER BY start_frame"
        ).fetchall()
        if 'bpm' in measured and len(attack_rows) >= 4:
            period = 60.0 / measured['bpm']
            kick_total = kick_off = 0.0
            snare_total = snare_off = 0.0
            for row in attack_rows:
                val = json.loads(row['value'])
                band = val.get('band')
                raw_weight = _finite_number(val.get('strength_relative'), 0.0, 100.0)
                weight = 1.0 if raw_weight is None else raw_weight
                ph = (((row['start_frame'] / sr) - top_origin_sec) / period) % 1.0
                offbeat = min(ph, 1.0 - ph) > 0.12
                if band == 'kick_attack':
                    kick_total += weight
                    if offbeat:
                        kick_off += weight
                elif band == 'snare_clap':
                    snare_total += weight
                    if offbeat:
                        snare_off += weight
            if kick_total > 0 or snare_total > 0:
                if kick_total > 0 and snare_total > 0:
                    sync_val = 0.75 * (kick_off / kick_total) + 0.25 * (snare_off / snare_total)
                elif kick_total > 0:
                    sync_val = kick_off / kick_total
                else:
                    sync_val = snare_off / snare_total
                measured['syncopation'] = round(min(1.0, max(0.0, sync_val)), 4)
        elif top_inlier_fraction is not None:
            measured['syncopation'] = round(min(1.0, max(0.0, 1.0 - top_inlier_fraction)), 4)

        aural_meta = {
            'path': str(resolved),
            'reference_path': str(aural_ref),
            'sha256': aural_sha256,
            'recording_id': meta['recording_id'],
            'source': deepcopy(source_meta),
            'measured': deepcopy(measured),
        }
    return measured, aural_meta


def create_record_bag(tracks: list[BagTrackInput], output_dir: str, title: str) -> dict:
    """Preserve input catalogue/profile fields; derive only verified local identity."""
    return _create_bag(tracks, output_dir, title, None)


def create_aural_record_bag(tracks: list[AuralBagTrackInput], output_dir: str, title: str) -> dict:
    """Build a record bag enriched with verified AURAL measurements, separate from listener verdicts."""
    _text(title, 'bag title', 200)
    prepared = _prepare_tracks(tracks, allow_aural_path=True)
    _check_audio_versions(prepared)
    added = 0
    for track in prepared:
        aural_path = track.get('aural_path')
        if not aural_path:
            continue
        audio_identity = track['audio']['identity'] if 'audio' in track else None
        measured, aural_meta = _extract_aural_profile(
            aural_path,
            expected_audio_identity=audio_identity,
            expected_sha256=track.get('expected_audio_sha256'),
        )
        track['aural'] = aural_meta
        existing = deepcopy(track.get('profile') or {})
        caller_had_acoustic = (
            existing.get('provenance') in ('user', 'agent_hypothesis')
            and any(existing.get(k) is not None for k in _ACOUSTIC_PROFILE_KEYS)
        )
        if not existing:
            if measured:
                merged = {**measured, 'provenance': 'measured'}
                added += len(measured)
                _validate_profile(merged)
                track['profile'] = merged
        else:
            merged = deepcopy(existing)
            track_added = 0
            for key, value in measured.items():
                if merged.get(key) is None:
                    merged[key] = deepcopy(value)
                    track_added += 1
            if track_added > 0 and not caller_had_acoustic:
                merged['provenance'] = 'measured'
            added += track_added
            _validate_profile(merged)
            track['profile'] = merged

    manifest = {
        'schema': 'pocket.record-bag/v1',
        'title': title,
        'created_at': datetime.now(UTC).isoformat(),
        'parent': None,
        'tracks': prepared,
        'summary': _bag_summary(prepared, measured_musical_properties_added=added),
        'profile_scope': (
            'AURAL measurements and hypotheses are recorded separately from caller annotations '
            'and human listening verdicts; acoustic fields do not imply audition.'
        ),
        'recording_identity': 'Only audio.identity and verified aural.source bind local recording bytes; title and Spotify metadata do not.',
        'read_only_sources': True,
    }
    handle = _write_manifest(manifest, output_dir, 'record-bag.json', 'pocket.record-bag-handle/v1')
    return {'handle': handle, 'title': title, 'summary': manifest['summary'], 'parent': None}


def _create_bag(tracks, output_dir, title, parent):
    _text(title, 'bag title', 200)
    prepared = _prepare_tracks(tracks)
    _check_audio_versions(prepared)
    manifest = {'schema': 'pocket.record-bag/v1', 'title': title,
                'created_at': datetime.now(UTC).isoformat(), 'parent': parent,
                'tracks': prepared, 'summary': _bag_summary(prepared),
                'profile_scope': 'Values and attribution are supplied annotations, not measurements performed by this tool.',
                'recording_identity': 'Only audio.identity binds local recording bytes; title and Spotify metadata do not.',
                'read_only_sources': True}
    handle = _write_manifest(manifest, output_dir, 'record-bag.json', 'pocket.record-bag-handle/v1')
    return {'handle': handle, 'title': title, 'summary': manifest['summary'], 'parent': parent}


def load_record_bag(handle: BagHandle) -> dict:
    """Verify a sealed bag and its identified local versions; never mutate it."""
    manifest = _load_manifest(handle, 'pocket.record-bag-handle/v1', 'pocket.record-bag/v1')
    _check_audio_versions(manifest['tracks'])
    return manifest


def revise_record_bag(handle: BagHandle, tracks: list[BagTrackInput], output_dir: str,
                      title: str | None = None) -> dict:
    parent = load_record_bag(handle)
    return _create_bag(tracks, output_dir, title if title is not None else parent['title'], deepcopy(handle))


def query_record_bag(handle: BagHandle, query: str = '', *, limit: int = 20, offset: int = 0) -> dict:
    _text(query, 'query', 256, empty=True)
    for number, label, lower, upper in ((limit, 'limit', 1, 100), (offset, 'offset', 0, 1000000)):
        if isinstance(number, bool) or not isinstance(number, int) or not lower <= number <= upper:
            raise PocketError(f'{label} must be an integer from {lower} to {upper}')
    bag = load_record_bag(handle)
    needle = query.casefold()
    matches = [t for t in bag['tracks'] if needle in ' '.join((t['track_id'], t['title'], *t['artists'],
               *((t.get('profile') or {}).get('tags') or []))).casefold()]
    cards = []
    for track in matches[offset:offset + limit]:
        profile = track.get('profile') or {}
        cards.append({k: deepcopy(v) for k, v in track.items() if k in
                      ('track_id', 'title', 'artists', 'spotify_uri', 'album', 'duration_seconds', 'available', 'explicit')})
        cards[-1].update(profile={k: deepcopy(v) for k, v in profile.items() if k != 'notes'},
                         profile_note_available=bool(profile.get('notes')),
                         audio_asset_id=track.get('audio', {}).get('identity', {}).get('asset_id'))
    return {'schema': 'pocket.record-bag-query/v1', 'bag_sha256': handle['sha256'], 'title': bag['title'],
            'summary': bag['summary'], 'tracks': cards, 'total_matches': len(matches), 'offset': offset,
            'returned': len(cards), 'next_offset': offset + len(cards) if offset + len(cards) < len(matches) else None,
            'truncated': offset + len(cards) < len(matches)}
