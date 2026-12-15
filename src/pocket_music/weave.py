# SPDX-License-Identifier: AGPL-3.0-only
"""Weave: reproducible exploratory set routes, not playback or musical approval."""
from __future__ import annotations

import math
import random
from copy import deepcopy
from datetime import UTC, datetime
from itertools import pairwise
from statistics import median
from typing import Literal

from .errors import PocketError
from .record_bag import (
    _digest_json,
    _load_manifest,
    _number,
    _strings,
    _text,
    _write_manifest,
    load_record_bag,
)
from .selection_types import BagHandle, ChapterWaypoint, PlanHandle, SetBrief

WORKSHOP_VERSION = '1.1.1'
SETTINGS = frozenset({'warm_up', 'peak_time', 'after_hours', 'open'})
DIRECTIONS = frozenset({'hold', 'lift', 'left_turn', 'explore'})
HARMONIC_CHARACTERS = frozenset({'consonant', 'modal_jazz', 'monk_tension'})
TEMPO_ARCS = frozenset({'climb', 'arch', 'monotonic_descent'})
INTENT_KEYS = frozenset({'setting', 'direction', 'target_energy', 'tags', 'creativity',
                         'max_stretch_percent', 'require_local_audio', 'avoid_track_ids', 'avoid_pairs',
                         'harmonic_character', 'target_bpm'})
MAX_SEARCH_NODES = 2500


def _integer(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PocketError(f'{label} must be an integer from {low} to {high}')
    return value


def _pairs(value, ids, label):
    if not isinstance(value, list) or len(value) > 10000:
        raise PocketError(f'{label} must be a list of directed ID pairs')
    result = []
    for pair in value:
        if (not isinstance(pair, list) or len(pair) != 2 or any(not isinstance(p, str) for p in pair)
                or pair[0] == pair[1] or any(p not in ids for p in pair)):
            raise PocketError(f'{label} requires two distinct known track IDs in each directed pair')
        if pair not in result:
            result.append(pair)
    return result


def _known_ids(value, ids, label):
    _strings(value, label, maximum=10000, item_maximum=200)
    if len(set(value)) != len(value) or any(v not in ids for v in value):
        raise PocketError(f'{label} contains duplicate or unknown track IDs')
    return list(value)


def _attributed_bpm(track) -> float | None:
    profile = track.get('profile') or {}
    if profile.get('provenance') in ('user', 'agent_hypothesis', 'measured') and profile.get('bpm') is not None:
        return float(profile['bpm'])
    return None


def _is_tempo_arc_valid(bpms: list[float | None], arc: str | None) -> bool:
    if not arc:
        return True
    known = [b for b in bpms if b is not None]
    if len(known) < 2:
        return True
    if arc == 'climb':
        return all(a <= b + 1e-6 for a, b in pairwise(known))
    if arc == 'monotonic_descent':
        return all(a >= b - 1e-6 for a, b in pairwise(known))
    if arc == 'arch':
        descended = False
        for a, b in pairwise(known):
            if b < a - 1e-6:
                descended = True
            elif descended and b > a + 1e-6:
                return False
        return True
    return False


def _resolved_pins(brief: dict) -> tuple[dict[int, str], set[str], dict[str, str]]:
    count = brief['track_count']
    pinned: dict[int, str] = {}
    unpinned_waypoints: set[str] = set()
    waypoint_labels: dict[str, str] = {}
    if brief.get('opener_track_id'):
        pinned[0] = brief['opener_track_id']
    if brief.get('closer_track_id'):
        pinned[count - 1] = brief['closer_track_id']
    for item in brief.get('chapter_waypoints') or []:
        wp = {'track_id': item} if isinstance(item, str) else item
        tid = wp['track_id']
        if wp.get('label'):
            waypoint_labels[tid] = wp['label']
        if wp.get('position') is not None:
            pinned[wp['position'] - 1] = tid
        elif wp.get('route_progress') is not None:
            slot = round(wp['route_progress'] * (count - 1)) if count > 1 else 0
            pinned[slot] = tid
        else:
            unpinned_waypoints.add(tid)
    unpinned_waypoints -= set(pinned.values())
    return pinned, unpinned_waypoints, waypoint_labels


def _brief(brief, tracks):
    if not isinstance(brief, dict) or set(brief) - set(SetBrief.__annotations__):
        raise PocketError('Brief must use the shared SetBrief fields')
    result = deepcopy(brief)
    ids = {t['track_id'] for t in tracks}
    result.setdefault('title', 'Exploratory set')
    _text(result['title'], 'brief title', 200)
    intent = result.setdefault('intent', {})
    if not isinstance(intent, dict) or set(intent) - INTENT_KEYS:
        raise PocketError('Unsupported selection intent fields')
    result.setdefault('setting', intent.get('setting') or 'open')
    if result['setting'] not in SETTINGS:
        raise PocketError('Unsupported set setting')
    if intent.get('setting') is not None and intent['setting'] != result['setting']:
        raise PocketError('Brief and intent settings conflict')
    if result.get('harmonic_character') is not None and result['harmonic_character'] not in HARMONIC_CHARACTERS:
        raise PocketError('Unsupported harmonic_character')
    if intent.get('harmonic_character') is not None and intent['harmonic_character'] not in HARMONIC_CHARACTERS:
        raise PocketError('Unsupported intent harmonic_character')
    if (result.get('harmonic_character') is not None and intent.get('harmonic_character') is not None
            and result['harmonic_character'] != intent['harmonic_character']):
        raise PocketError('Brief and intent harmonic_character conflict')
    intent = {key: value for key, value in intent.items() if value is not None}
    result['intent'] = intent
    intent['setting'] = result['setting']
    if result.get('harmonic_character') is not None:
        intent['harmonic_character'] = result['harmonic_character']
    intent.setdefault('direction', 'explore')
    if intent['direction'] not in DIRECTIONS:
        raise PocketError('Unsupported intent direction')
    for key in ('target_energy', 'creativity'):
        if intent.get(key) is not None:
            _number(intent[key], key, 0, 1)
    if intent.get('target_bpm') is not None:
        _number(intent['target_bpm'], 'target_bpm', 20, 400)
    if intent.get('max_stretch_percent') is not None:
        _number(intent['max_stretch_percent'], 'max_stretch_percent', 0, 50)
    if intent.get('tags') is not None:
        _strings(intent['tags'], 'intent tags', maximum=100)
    if intent.get('require_local_audio') is not None and not isinstance(intent['require_local_audio'], bool):
        raise PocketError('require_local_audio must be a boolean')
    if result.get('tempo_arc') is not None and result['tempo_arc'] not in TEMPO_ARCS:
        raise PocketError('Unsupported tempo_arc')
    anchors = _known_ids(result.setdefault('anchor_track_ids', []), ids, 'anchor_track_ids')
    excluded = _known_ids(result.setdefault('excluded_track_ids', []), ids, 'excluded_track_ids')
    avoided = _known_ids(intent.setdefault('avoid_track_ids', []), ids, 'avoid_track_ids')
    unavailable = {t['track_id'] for t in tracks if t.get('available') is False
                   or (intent.get('require_local_audio') and t.get('audio', {}).get('status') != 'identified')}
    blocked = set(excluded) | set(avoided) | unavailable
    if set(anchors) & blocked:
        raise PocketError('An anchor is excluded, unavailable or lacks required local audio')

    opener = result.get('opener_track_id')
    closer = result.get('closer_track_id')
    for label, tid in (('opener_track_id', opener), ('closer_track_id', closer)):
        if tid is not None:
            _text(tid, label, 200)
            if tid not in ids:
                raise PocketError(f'Unknown {label}: {tid}')
            if tid in blocked:
                raise PocketError(f'{label} is excluded, unavailable or lacks required local audio')
    if opener is not None and closer is not None and opener == closer:
        raise PocketError('opener_track_id and closer_track_id must be distinct')

    waypoints_norm: list[dict] = []
    if result.get('chapter_waypoints') is not None:
        raw_wps = result['chapter_waypoints']
        if not isinstance(raw_wps, list) or len(raw_wps) > 100:
            raise PocketError('chapter_waypoints must be a list of at most 100 entries')
        seen_wp: set[str] = set()
        for item in raw_wps:
            if isinstance(item, str):
                wp = {'track_id': item}
            elif isinstance(item, dict):
                if set(item) - set(ChapterWaypoint.__annotations__):
                    raise PocketError('Unsupported chapter_waypoints fields')
                wp = deepcopy(item)
            else:
                raise PocketError('chapter_waypoints entries must be dictionaries or track IDs')
            wtid = _text(wp.get('track_id'), 'chapter_waypoint track_id', 200)
            if wtid not in ids:
                raise PocketError(f'Unknown chapter_waypoint track_id: {wtid}')
            if wtid in blocked:
                raise PocketError(f'chapter_waypoint {wtid} is excluded, unavailable or lacks required local audio')
            if wtid in seen_wp:
                raise PocketError(f'Duplicate chapter_waypoint track_id: {wtid}')
            seen_wp.add(wtid)
            if wp.get('position') is not None and wp.get('route_progress') is not None:
                raise PocketError('chapter_waypoint cannot specify both position and route_progress')
            if wp.get('position') is not None:
                _integer(wp['position'], 'chapter_waypoint position', 1, 100)
            if wp.get('route_progress') is not None:
                _number(wp['route_progress'], 'chapter_waypoint route_progress', 0, 1)
            if wp.get('label') is not None:
                _text(wp['label'], 'chapter_waypoint label', 200)
            waypoints_norm.append(wp)

    eligible = [t for t in tracks if t['track_id'] not in blocked]
    if not eligible:
        raise PocketError('No eligible tracks remain')
    pairs = _pairs(result.setdefault('avoid_pairs', []), ids, 'avoid_pairs')
    for pair in _pairs(intent.setdefault('avoid_pairs', []), ids, 'intent avoid_pairs'):
        if pair not in pairs:
            pairs.append(pair)
    result['avoid_pairs'] = pairs
    result.setdefault('performance_fraction', .75)
    result.setdefault('overlap_seconds', 20)
    _number(result['performance_fraction'], 'performance_fraction', .05, 1)
    _number(result['overlap_seconds'], 'overlap_seconds', 0, 300)
    if result.get('target_minutes') is not None:
        _number(result['target_minutes'], 'target_minutes', .1, 1440)

    mandatory_ids = set(anchors) | ({opener} if opener else set()) | ({closer} if closer else set()) | {w['track_id'] for w in waypoints_norm}
    min_count = max(len(mandatory_ids), 2 if (opener and closer) else 1)
    if 'track_count' in result:
        count = _integer(result['track_count'], 'track_count', 1, 100)
    elif result.get('target_minutes') is not None:
        durations = [d for t in eligible if (d := _full_duration(t)[0]) is not None]
        typical = median(durations) * result['performance_fraction'] if durations else 240.0
        count = min(len(eligible), 100, max(min_count,
                    math.ceil(result['target_minutes'] * 60 / max(30, typical - result['overlap_seconds']))))
    else:
        count = min(len(eligible), max(12, min_count))
    _integer(count, 'track_count', 1, 100)
    if count < min_count or count > len(eligible):
        raise PocketError('track_count cannot omit mandatory anchors/pins or exceed eligible unique tracks')
    result['track_count'] = count

    # Resolve slot pins and validate all positional / anchor / tempo_arc conflicts before search.
    pinned: dict[int, str] = {}
    if opener is not None:
        pinned[0] = opener
    if closer is not None:
        if (count - 1) in pinned and pinned[count - 1] != closer:
            raise PocketError('opener_track_id and closer_track_id collide on the same slot')
        pinned[count - 1] = closer
    for wp in waypoints_norm:
        slot = None
        if wp.get('position') is not None:
            if wp['position'] > count:
                raise PocketError('chapter_waypoint position exceeds track_count')
            slot = wp['position'] - 1
        elif wp.get('route_progress') is not None:
            slot = round(wp['route_progress'] * (count - 1)) if count > 1 else 0
        if slot is not None:
            existing = pinned.get(slot)
            if existing is not None and existing != wp['track_id']:
                raise PocketError(f'Conflicting pinned tracks at slot {slot + 1}')
            if wp['track_id'] in pinned.values() and pinned.get(slot) != wp['track_id']:
                raise PocketError(f'Track {wp["track_id"]} is pinned to multiple distinct slots')
            pinned[slot] = wp['track_id']

    # Validate anchor relative ordering against pinned slots and slot capacity.
    pinned_anchor_slots = [(slot, anchors.index(tid)) for slot, tid in sorted(pinned.items()) if tid in anchors]
    for (s1, a1), (s2, a2) in pairwise(pinned_anchor_slots):
        if a1 > a2:
            raise PocketError('Pinned opener/closer/chapter_waypoints conflict with anchor_track_ids ordering')
        unpinned_between = [k for k in anchors[a1 + 1:a2] if k not in pinned.values()]
        free_slots_between = sum(1 for s in range(s1 + 1, s2) if s not in pinned)
        if len(unpinned_between) > free_slots_between:
            raise PocketError('Insufficient unpinned slots between pinned anchors for anchor_track_ids')
    if pinned_anchor_slots:
        first_slot, first_a = pinned_anchor_slots[0]
        if len([k for k in anchors[:first_a] if k not in pinned.values()]) > sum(1 for s in range(first_slot) if s not in pinned):
            raise PocketError('Insufficient unpinned slots before first pinned anchor')
        last_slot, last_a = pinned_anchor_slots[-1]
        if len([k for k in anchors[last_a + 1:] if k not in pinned.values()]) > sum(1 for s in range(last_slot + 1, count) if s not in pinned):
            raise PocketError('Insufficient unpinned slots after last pinned anchor')

    by_id = {t['track_id']: t for t in eligible}
    tempo_arc = result.get('tempo_arc')
    if tempo_arc is not None:
        pinned_bpms = [_attributed_bpm(by_id[pinned[idx]]) for idx in sorted(pinned)]
        if not _is_tempo_arc_valid(pinned_bpms, tempo_arc):
            raise PocketError(f'tempo_arc {tempo_arc!r} conflicts with pinned opener/closer/waypoint BPMs')
        if count >= 2:
            if tempo_arc == 'climb':
                if opener is not None and (b_open := _attributed_bpm(by_id[opener])) is not None:
                    after_ok = [t for t in eligible if t['track_id'] != opener and (_attributed_bpm(t) is None or _attributed_bpm(t) >= b_open - 1e-6)]
                    if len(after_ok) < count - 1:
                        raise PocketError('tempo_arc climb conflicts with opener BPM')
                if closer is not None and (b_close := _attributed_bpm(by_id[closer])) is not None:
                    before_ok = [t for t in eligible if t['track_id'] != closer and (_attributed_bpm(t) is None or _attributed_bpm(t) <= b_close + 1e-6)]
                    if len(before_ok) < count - 1:
                        raise PocketError('tempo_arc climb conflicts with closer BPM')
            elif tempo_arc == 'monotonic_descent':
                if opener is not None and (b_open := _attributed_bpm(by_id[opener])) is not None:
                    after_ok = [t for t in eligible if t['track_id'] != opener and (_attributed_bpm(t) is None or _attributed_bpm(t) <= b_open + 1e-6)]
                    if len(after_ok) < count - 1:
                        raise PocketError('tempo_arc monotonic_descent conflicts with opener BPM')
                if closer is not None and (b_close := _attributed_bpm(by_id[closer])) is not None:
                    before_ok = [t for t in eligible if t['track_id'] != closer and (_attributed_bpm(t) is None or _attributed_bpm(t) >= b_close - 1e-6)]
                    if len(before_ok) < count - 1:
                        raise PocketError('tempo_arc monotonic_descent conflicts with closer BPM')

    return _canonical_brief_numbers(result), eligible


# Editorial planning targets, never measurements assigned to a recording.
_ENERGY_CONTOURS = {
    'warm_up': ((0.0, .22), (.5, .35), (1.0, .50)),
    'peak_time': ((0.0, .62), (.25, .85), (.75, .85), (1.0, .72)),
    'after_hours': ((0.0, .55), (.5, .40), (1.0, .25)),
}


def _arc_target_bpm(arc: str | None, progress: float, eligible_bpms: list[float] | None) -> float | None:
    if not arc or not eligible_bpms:
        return None
    lo, hi = min(eligible_bpms), max(eligible_bpms)
    if hi <= lo:
        return None
    if arc == 'climb':
        return round(lo + progress * (hi - lo), 3)
    if arc == 'monotonic_descent':
        return round(hi - progress * (hi - lo), 3)
    if arc == 'arch':
        return round(lo + (1.0 - abs(2.0 * progress - 1.0)) * (hi - lo), 3)
    return None


def _position_intent(intent, brief, position, *, eligible_bpms: list[float] | None = None):
    resolved = deepcopy(intent)
    progress = position / (brief['track_count'] - 1) if brief['track_count'] > 1 else .5
    target = intent.get('target_energy')
    basis = 'caller_explicit_target' if target is not None else 'unspecified'
    if target is None and brief['setting'] in _ENERGY_CONTOURS:
        knots = _ENERGY_CONTOURS[brief['setting']]
        for (left, a), (right, b) in pairwise(knots):
            if left <= progress <= right:
                target = round(a + (b - a) * (progress - left) / (right - left), 6)
                break
        basis = 'pocket_slot_planning_preset'
    if target is not None:
        resolved['target_energy'] = target
    target_bpm = _arc_target_bpm(brief.get('tempo_arc'), progress, eligible_bpms)
    if target_bpm is not None and 'target_bpm' not in resolved:
        resolved['target_bpm'] = target_bpm
    target_evidence = {'position': position + 1, 'route_progress': progress,
                       'target_energy': target, 'basis': basis, 'setting': brief['setting'],
                       'status': 'planning_intent_not_recording_measurement'}
    if target_bpm is not None:
        target_evidence['target_bpm'] = target_bpm
        target_evidence['tempo_arc'] = brief['tempo_arc']
    return resolved, target_evidence


def _ranking_provider():
    try:
        from .whisker import ON_DECK_VERSION, rank_next_tracks
    except ImportError as error:
        raise PocketError('Weave requires the Whisker ranking provider to generate routes') from error
    return rank_next_tracks, ON_DECK_VERSION


def _full_duration(track):
    audio = track.get('audio', {}).get('identity')
    if audio:
        return audio['frames'] / audio['sample_rate'], 'identified_local_recording'
    aural_src = (track.get('aural') or {}).get('source') or {}
    if aural_src.get('frames') and aural_src.get('sample_rate'):
        return aural_src['frames'] / aural_src['sample_rate'], 'identified_local_recording'
    return track.get('duration_seconds'), 'catalog_metadata' if track.get('duration_seconds') is not None else 'unknown'


def _durations(sequence, tracks, brief):
    fraction, overlap = brief['performance_fraction'], brief['overlap_seconds']
    known = [_full_duration(tracks[key])[0] for key in sequence]
    known_performances = [d * fraction for d in known if d is not None]
    # Unknown durations use an explicitly labelled planning allocation, never a
    # fabricated recording length or measured musical section.
    fallback = (brief['target_minutes'] * 60 + overlap * max(0, len(sequence) - 1)) / len(sequence) \
        if brief.get('target_minutes') is not None else (median(known_performances) if known_performances else 240.0)
    cards = []
    for key in sequence:
        full, basis = _full_duration(tracks[key])
        performance = full * fraction if full is not None else fallback
        cards.append({'track_id': key, 'full_track_seconds': full, 'full_track_duration_basis': basis,
                      'estimated_performance_seconds': performance,
                      'performance_basis': 'fraction_of_known_recording_duration' if full is not None else 'unverified_planning_allocation'})
    overlaps = [min(overlap, a['estimated_performance_seconds'] / 2, b['estimated_performance_seconds'] / 2)
                for a, b in pairwise(cards)]
    estimate = sum(c['estimated_performance_seconds'] for c in cards) - sum(overlaps)
    return {'tracks': cards, 'full_tracks_total_seconds': sum(known) if all(d is not None for d in known) else None,
            'known_full_track_seconds_subtotal': sum(d for d in known if d is not None),
            'unknown_full_track_count': sum(d is None for d in known),
            'estimated_performance_seconds': estimate, 'estimated_overlaps_seconds': overlaps,
            'target_seconds': brief['target_minutes'] * 60 if brief.get('target_minutes') is not None else None,
            'estimate_minus_target_seconds': estimate - brief['target_minutes'] * 60 if brief.get('target_minutes') is not None else None,
            'status': 'planning_estimate_not_arrangement_or_render',
            'limitation': 'No source sections, live blend lengths, fades or native timing have been validated.'}


def _binding(track):
    return {'track_id': track['track_id'], 'spotify_uri': track.get('spotify_uri'),
            'audio_sha256': track.get('audio', {}).get('identity', {}).get('sha256')}


def _canonical_brief_numbers(brief):
    """Normalize declared float fields in a copy; never rewrite sealed history."""
    result = deepcopy(brief)
    for record, keys in ((result, ('target_minutes', 'performance_fraction', 'overlap_seconds')),
                         (result.get('intent', {}), ('target_energy', 'creativity', 'max_stretch_percent', 'target_bpm'))):
        for key in keys:
            value = record.get(key)
            if type(value) in (int, float):
                record[key] = float(value) if value else 0.0
    if isinstance(result.get('chapter_waypoints'), list):
        for wp in result['chapter_waypoints']:
            if isinstance(wp, dict) and type(wp.get('route_progress')) in (int, float):
                wp['route_progress'] = float(wp['route_progress']) if wp['route_progress'] else 0.0
    return result


def _feedback_effects(parent, bag_handle, brief):
    brief_sha = _digest_json(brief)[1]
    legacy_same_brief = bool(parent) and _digest_json(_canonical_brief_numbers(parent['brief']))[1] == brief_sha
    applicable = []
    for feedback in (parent or {}).get('feedback', []):
        if feedback['bag_sha256'] != bag_handle['sha256']:
            continue
        if feedback['brief_sha256'] == brief_sha:
            applicable.append(feedback)
            continue
        if not legacy_same_brief:
            continue
        # Legacy integer JSON must keep its original binding. Only a verified
        # source plan with an otherwise identical brief can bridge numeric spelling.
        source = load_set_plan(feedback['source_plan'])
        if _digest_json(_canonical_brief_numbers(source['brief']))[1] != brief_sha:
            continue
        route = next((r for r in source['routes'] if r['route_id'] == feedback['route_id']), None)
        if (source['bag']['sha256'] != feedback['bag_sha256']
                or _digest_json(source['brief'])[1] != feedback['brief_sha256']
                or route is None or route['route_sha256'] != feedback['route_sha256']):
            raise PocketError('Legacy feedback does not match its exact source plan binding')
        pair = feedback.get('pair')
        scope = feedback.get('scope')
        if (feedback.get('track_ids') != route['track_ids']
                or feedback.get('disposition') not in ('prefer', 'avoid')
                or scope not in ('route', 'pair')
                or (scope == 'route' and pair is not None)
                or (scope == 'pair' and pair not in [list(p) for p in pairwise(route['track_ids'])])):
            raise PocketError('Legacy feedback target does not match its exact source route')
        source_tracks = {t['track_id']: t for t in load_record_bag(source['bag'])['tracks']}
        binding_ids = pair if scope == 'pair' else route['track_ids']
        if (any(key not in source_tracks for key in binding_ids)
                or feedback.get('track_bindings') != [_binding(source_tracks[key]) for key in binding_ids]):
            raise PocketError('Legacy feedback track bindings do not match its source bag')
        feedback_body = {key: value for key, value in feedback.items() if key != 'feedback_id'}
        if feedback.get('feedback_id') != 'feedback-' + _digest_json(feedback_body)[1][:20]:
            raise PocketError('Legacy feedback identity does not match its retained fields')
        applicable.append(feedback)
    avoid_pairs, prefer_pairs, avoid_routes, prefer_routes = set(), set(), set(), []
    # The most recent feedback on the exact same scoped target wins; history
    # remains retained and applicability is explicit.
    latest = {}
    for f in applicable:
        target = (f['scope'], tuple(f['pair'] if f['scope'] == 'pair' else f['track_ids']))
        latest[target] = f
    for (scope, target), f in latest.items():
        if scope == 'pair':
            (avoid_pairs if f['disposition'] == 'avoid' else prefer_pairs).add(target)
        elif f['disposition'] == 'avoid':
            avoid_routes.add(target)
        else:
            prefer_routes.append(target)
    return avoid_pairs, prefer_pairs, avoid_routes, prefer_routes, list(latest.values())


def _sequence_valid(sequence, eligible, brief, forbidden):
    if not (len(sequence) == brief['track_count'] and len(set(sequence)) == len(sequence)
            and set(sequence) <= set(eligible)
            and [key for key in sequence if key in brief['anchor_track_ids']] == brief['anchor_track_ids']
            and not any((a, b) in forbidden for a, b in pairwise(sequence))):
        return False
    pinned, unpinned_waypoints, _ = _resolved_pins(brief)
    if any(sequence[idx] != tid for idx, tid in pinned.items()):
        return False
    if not unpinned_waypoints <= set(sequence):
        return False
    tempo_arc = brief.get('tempo_arc')
    return not (tempo_arc and not _is_tempo_arc_valid([_attributed_bpm(eligible[k]) for k in sequence], tempo_arc))


def _search(tracks, brief, intent, rng, forbidden, preferred_pairs, blocked_routes, rank, *, explore=True):
    ids = {t['track_id'] for t in tracks}
    by_id = {t['track_id']: t for t in tracks}
    anchors, count = brief['anchor_track_ids'], brief['track_count']
    pinned, unpinned_waypoints, _ = _resolved_pins(brief)
    pinned_ids = set(pinned.values())
    tempo_arc = brief.get('tempo_arc')
    eligible_bpms = [b for t in tracks if (b := _attributed_bpm(t)) is not None]
    bpm_span = (max(eligible_bpms) - min(eligible_bpms)) if len(eligible_bpms) >= 2 else 0.0
    nodes = 0

    def search(prefix):
        nonlocal nodes
        nodes += 1
        if nodes > MAX_SEARCH_NODES:
            return None
        idx = len(prefix)
        if idx == count:
            return tuple(prefix) if tuple(prefix) not in blocked_routes else None
        remaining_anchors = [key for key in anchors if key not in prefix]
        remaining = count - idx
        current = prefix[-1] if prefix else None

        if idx in pinned:
            pin_tid = pinned[idx]
            if pin_tid in prefix or (current, pin_tid) in forbidden:
                return None
            if pin_tid in anchors and remaining_anchors and remaining_anchors[0] != pin_tid:
                return None
            allowed = {pin_tid}
        else:
            allowed = ids - set(prefix) - pinned_ids - set(remaining_anchors[1:])
            if remaining_anchors and remaining_anchors[0] in pinned_ids:
                allowed.discard(remaining_anchors[0])
            unpinned_slots_left = sum(1 for s in range(idx, count) if s not in pinned)
            unpinned_mandatory_left = {k for k in remaining_anchors if k not in pinned_ids} | (
                unpinned_waypoints - set(prefix) - pinned_ids
            )
            if unpinned_slots_left < len(unpinned_mandatory_left):
                return None
            if unpinned_slots_left == len(unpinned_mandatory_left):
                allowed &= unpinned_mandatory_left
                if remaining_anchors and remaining_anchors[0] in allowed:
                    # Preserve anchor relative ordering if it must be placed now vs non-anchor waypoint
                    pass
            # If a future pinned slot holds an anchor, ensure unpinned anchors before it have room and get placed.
            next_pinned_anchor = next(
                ((s, pinned[s]) for s in sorted(pinned) if s > idx and pinned[s] in anchors),
                None,
            )
            if next_pinned_anchor is not None:
                s_pin, pin_anchor = next_pinned_anchor
                anchor_pos = remaining_anchors.index(pin_anchor)
                unpinned_before_pin = [k for k in remaining_anchors[:anchor_pos] if k not in pinned_ids]
                free_before_pin = sum(1 for s in range(idx, s_pin) if s not in pinned)
                if free_before_pin < len(unpinned_before_pin):
                    return None
                if free_before_pin == len(unpinned_before_pin) and unpinned_before_pin:
                    allowed &= {unpinned_before_pin[0]}
            allowed = {key for key in allowed if (current, key) not in forbidden}

        if tempo_arc:
            prefix_bpms = [_attributed_bpm(by_id[k]) for k in prefix]
            future_pinned_bpms = [
                _attributed_bpm(by_id[pinned[s]])
                for s in sorted(pinned)
                if s > idx and _attributed_bpm(by_id[pinned[s]]) is not None
            ]
            arc_allowed = set()
            for key in allowed:
                cand_bpm = _attributed_bpm(by_id[key])
                if not _is_tempo_arc_valid([*prefix_bpms, cand_bpm], tempo_arc):
                    continue
                if cand_bpm is not None and future_pinned_bpms:
                    if tempo_arc == 'climb' and any(cand_bpm > fb + 1e-6 for fb in future_pinned_bpms):
                        continue
                    if tempo_arc == 'monotonic_descent' and any(cand_bpm < fb - 1e-6 for fb in future_pinned_bpms):
                        continue
                arc_allowed.add(key)
            allowed = arc_allowed

        if not allowed:
            return None
        ranking_tracks = [t for t in tracks if t['track_id'] in allowed or t['track_id'] == current]
        position_intent, _ = _position_intent(intent, brief, idx, eligible_bpms=eligible_bpms)
        options = rank(ranking_tracks, current, played_ids=prefix, intent=position_intent, limit=min(128, len(allowed)))
        options = [o for o in options if o['track_id'] in allowed]
        # Keep a mandatory next anchor or unpinned mandatory track in the frontier.
        if remaining_anchors and remaining_anchors[0] in allowed and not any(o['track_id'] == remaining_anchors[0] for o in options):
            anchor_tracks = [t for t in ranking_tracks if t['track_id'] in {current, remaining_anchors[0]}]
            options += rank(anchor_tracks, current, played_ids=prefix, intent=position_intent, limit=1)
        for missing_id in sorted(allowed - {o['track_id'] for o in options}):
            if missing_id in pinned_ids or missing_id in unpinned_waypoints:
                extra_tracks = [t for t in ranking_tracks if t['track_id'] in {current, missing_id}]
                options += rank(extra_tracks, current, played_ids=prefix, intent=position_intent, limit=1)
        # Preserve score differences. Variant one is a deterministic baseline;
        # later variants perturb only on the provider's small score scale.
        creativity = intent.get('creativity') if intent.get('creativity') is not None else .5
        score_scale = .004 + .035 * creativity ** 2 if explore and creativity > 0 else 0
        prev_bpm = _attributed_bpm(by_id[current]) if current is not None else None
        target_bpm = position_intent.get('target_bpm')
        ordered = []
        for option in options:
            score = option.get('score', 0)
            if not isinstance(score, (int, float)) or not math.isfinite(score):
                raise PocketError('Ranking provider returned a nonfinite score')
            tid = option['track_id']
            bonus = .35 if (current, tid) in preferred_pairs else 0
            if remaining_anchors and tid == remaining_anchors[0] and remaining <= len(remaining_anchors) * 3:
                bonus += .2
            if tempo_arc:
                cand_bpm = _attributed_bpm(by_id[tid])
                if cand_bpm is not None and target_bpm is not None and bpm_span > 0:
                    bonus += 0.15 * max(0.0, 1.0 - abs(cand_bpm - target_bpm) / max(bpm_span, 10.0))
                if (
                    (tempo_arc == 'climb' and prev_bpm is not None and cand_bpm is not None and cand_bpm > prev_bpm + 1e-6)
                    or (tempo_arc == 'monotonic_descent' and prev_bpm is not None and cand_bpm is not None and cand_bpm < prev_bpm - 1e-6)
                ):
                    bonus += 0.05
            perturbation = -math.log(-math.log(max(1e-12, min(1 - 1e-12, rng.random())))) * score_scale if score_scale else 0
            key = score + bonus + perturbation
            ordered.append((key, tid))
        for _, key in sorted(ordered, key=lambda item: (-item[0], item[1])):
            if nodes >= MAX_SEARCH_NODES:
                break
            result = search([*prefix, key])
            if result is not None:
                return result
        return None

    return search([]), nodes


def _route(sequence, lookup, bag_handle, brief, intent, rank, index, seed, from_preference, *, eligible_bpms=None):
    _, _, waypoint_labels = _resolved_pins(brief)
    transitions, played = [], []
    for position, (a, b) in enumerate(pairwise(sequence), 1):
        played.append(a)
        position_intent, target_evidence = _position_intent(intent, brief, position, eligible_bpms=eligible_bpms)
        options = rank([lookup[a], lookup[b]], a, played_ids=played, intent=position_intent, limit=1)
        option = next((o for o in options if o['track_id'] == b), None)
        if option is None:
            raise PocketError('Provider rejected a planned transition; no plan was published')
        transitions.append({'from_track_id': a, 'to_track_id': b, 'from_identity': _binding(lookup[a]),
                            'to_identity': _binding(lookup[b]), 'lane': option.get('lane'),
                            'planning_target': target_evidence, 'selection_intent': position_intent,
                            'reasons': deepcopy(option.get('reasons', [])), 'unknowns': deepcopy(option.get('unknowns', [])),
                            'tempo_options': deepcopy(option.get('tempo_options', [])),
                            'proposal': deepcopy(option.get('proposed_transition')),
                            'evidence': deepcopy(option.get('evidence')), 'status': 'proposal_not_auditioned'})
    position_targets = []
    for p, key in enumerate(sequence):
        pt = dict(_position_intent(intent, brief, p, eligible_bpms=eligible_bpms)[1], track_id=key)
        if key in waypoint_labels:
            pt['chapter_label'] = waypoint_labels[key]
        position_targets.append(pt)
    route = {'variant_index': index, 'track_ids': list(sequence), 'intent': intent,
             'tracks': [{'track_id': key, 'title': lookup[key]['title'], 'artists': lookup[key]['artists'],
                         'spotify_uri': lookup[key].get('spotify_uri')} for key in sequence],
             'transitions': transitions, 'duration': _durations(sequence, lookup, brief),
             'position_targets': position_targets,
             'origin': ('preferred_ordering_retained' if from_preference else
                        'annotation_baseline' if index == 0 else 'seeded_exploration'),
             'seed': seed, 'status': 'musical_hypothesis_not_performance',
             'anchor_semantics': 'Must appear in the given relative order; no fixed time or position is implied.'}
    route['route_id'] = 'route-' + _digest_json({'bag': bag_handle['sha256'], 'brief': brief,
                                               'track_ids': sequence, 'intent': intent, 'workshop_version': WORKSHOP_VERSION})[1][:20]
    route['route_sha256'] = _digest_json(route)[1]
    return route


def plan_set_routes(bag_handle: BagHandle, brief: SetBrief, output_dir: str, *, seed: int = 0,
                    route_count: int = 3, parent_plan: PlanHandle | None = None) -> dict:
    """Save distinct constrained routes, with explicit estimates and uncertainty."""
    _integer(seed, 'seed', 0, 2 ** 63 - 1)
    _integer(route_count, 'route_count', 1, 8)
    bag = load_record_bag(bag_handle)
    normalized, eligible_tracks = _brief(brief, bag['tracks'])
    parent = load_set_plan(parent_plan) if parent_plan is not None else None
    if parent and parent['bag']['sha256'] != bag_handle['sha256']:
        raise PocketError('Parent plan uses a different bag revision; feedback cannot silently cross identities')
    effects = _feedback_effects(parent, bag_handle, normalized)
    avoided, preferred, rejected, preferred_routes, applied = effects
    forbidden = {tuple(pair) for pair in normalized['avoid_pairs']} | avoided
    rank, ranking_version = _ranking_provider()
    lookup = {t['track_id']: t for t in eligible_tracks}
    eligible_bpms = [b for t in eligible_tracks if (b := _attributed_bpm(t)) is not None]
    routes, used, searches = [], set(rejected), []
    preferred_routes = [s for s in preferred_routes if _sequence_valid(s, lookup, normalized, forbidden) and s not in rejected]
    for index in range(route_count):
        intent = deepcopy(normalized['intent'])
        intent['avoid_pairs'] = [list(pair) for pair in sorted(forbidden)]
        if intent['direction'] == 'explore':
            intent['direction'] = ('hold', 'lift', 'left_turn')[index % 3]
        if preferred_routes:
            sequence = preferred_routes.pop(0)
            nodes, from_preference = 0, True
        else:
            rng = random.Random(f'{seed}:{index}:' + _digest_json(normalized)[1])
            sequence, nodes = _search(eligible_tracks, normalized, intent, rng, forbidden, preferred, used, rank,
                                      explore=index > 0)
            from_preference = False
        creativity = intent.get('creativity') if intent.get('creativity') is not None else .5
        searches.append({'variant_index': index, 'visited_nodes': nodes, 'limit': MAX_SEARCH_NODES,
                         'score_perturbation_scale': .004 + .035 * creativity ** 2
                         if index > 0 and creativity > 0 and not from_preference else 0})
        if sequence is None:
            continue
        if not _sequence_valid(sequence, lookup, normalized, forbidden) or sequence in used:
            raise PocketError('Internal route constraint failure; no plan published')
        routes.append(_route(sequence, lookup, bag_handle, normalized, intent, rank, index, seed, from_preference,
                             eligible_bpms=eligible_bpms))
        used.add(sequence)
    if not routes:
        raise PocketError('Bounded search found no route meeting all constraints; reduce count or revise anchors/pairs')
    manifest = {'schema': 'pocket.set-plan/v1', 'created_at': datetime.now(UTC).isoformat(),
                'bag': deepcopy(bag_handle), 'brief': normalized, 'seed': seed, 'routes': routes,
                'requested_route_count': route_count, 'returned_route_count': len(routes),
                'diversity': {'unique_orderings': len(routes), 'limited': len(routes) < route_count,
                              'reason': 'Bounded search could not find another distinct valid ordering' if len(routes) < route_count else None},
                'parent': deepcopy(parent_plan), 'feedback': deepcopy((parent or {}).get('feedback', [])),
                'feedback_applied_ids': [f['feedback_id'] for f in applied],
                'provenance': {'workshop_version': WORKSHOP_VERSION, 'ranking_provider': 'on_deck.rank_next_tracks',
                               'ranking_version': ranking_version, 'searches': searches},
                'status': 'exploratory_plans_only', 'audition': 'not_performed', 'audio_processing': 'none'}
    # Search may outlive a local file edit; never publish a freshly stale plan.
    load_record_bag(bag_handle)
    handle = _write_manifest(manifest, output_dir, 'set-plan.json', 'pocket.set-plan-handle/v1')
    return {'handle': handle, 'routes': routes, 'summary': {'requested': route_count, 'returned': len(routes),
            'diversity': manifest['diversity'], 'feedback_applied_count': len(applied), 'status': manifest['status']}}


def load_set_plan(handle: PlanHandle) -> dict:
    manifest = _load_manifest(handle, 'pocket.set-plan-handle/v1', 'pocket.set-plan/v1')
    load_record_bag(manifest['bag'])
    return manifest


def record_plan_feedback(plan_handle: PlanHandle, route_id: str,
                         disposition: Literal['prefer', 'avoid'], output_dir: str, *,
                         from_track_id: str | None = None, to_track_id: str | None = None,
                         note: str = '') -> dict:
    """Save feedback as a new plan revision, bound to the exact route or pair."""
    _text(route_id, 'route_id', 100)
    _text(note, 'feedback note', 4000, empty=True)
    if disposition not in ('prefer', 'avoid'):
        raise PocketError('disposition must be prefer or avoid')
    manifest = load_set_plan(plan_handle)
    route = next((r for r in manifest['routes'] if r['route_id'] == route_id), None)
    if route is None:
        raise PocketError('Feedback route does not occur in the referenced plan')
    paired = from_track_id is not None or to_track_id is not None
    pair = [from_track_id, to_track_id] if paired else None
    if paired and not any(t['from_track_id'] == from_track_id and t['to_track_id'] == to_track_id for t in route['transitions']):
        raise PocketError('Pair feedback must identify an exact adjacent directed transition in this route')
    bag = load_record_bag(manifest['bag'])
    tracks = {t['track_id']: t for t in bag['tracks']}
    binding_ids = pair if paired else route['track_ids']
    feedback = {'source_plan': deepcopy(plan_handle), 'route_id': route_id, 'route_sha256': route['route_sha256'],
                'bag_sha256': manifest['bag']['sha256'], 'brief_sha256': _digest_json(manifest['brief'])[1],
                'scope': 'pair' if paired else 'route', 'pair': pair, 'track_ids': route['track_ids'],
                'track_bindings': [_binding(tracks[key]) for key in binding_ids],
                'disposition': disposition, 'note': note, 'created_at': datetime.now(UTC).isoformat(),
                'applicability': 'descendant attempts with the same bag and brief; no global track preference'}
    feedback['feedback_id'] = 'feedback-' + _digest_json(feedback)[1][:20]
    revised = deepcopy(manifest)
    revised.update(parent=deepcopy(plan_handle), created_at=datetime.now(UTC).isoformat(),
                   feedback=[*manifest['feedback'], feedback])
    handle = _write_manifest(revised, output_dir, 'set-plan.json', 'pocket.set-plan-handle/v1')
    return {'handle': handle, 'feedback': feedback, 'feedback_count': len(revised['feedback'])}


def replan_set(plan_handle: PlanHandle, output_dir: str, *, seed: int,
               brief: SetBrief | None = None, route_count: int = 3) -> dict:
    parent = load_set_plan(plan_handle)
    return plan_set_routes(parent['bag'], brief if brief is not None else parent['brief'], output_dir,
                           seed=seed, route_count=route_count, parent_plan=plan_handle)
