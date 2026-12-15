# SPDX-License-Identifier: AGPL-3.0-only
"""Real CLI and MCP parity for source-bound sample/performance composition."""
# Imported pytest fixture intentionally recurs as a function argument.
# ruff: noqa: F811
import asyncio
import copy
import hashlib
import importlib.util
import json
import sys

import pytest
from test_capability_families_qa import catalog, direct_artifact_families
from test_midi_interfaces import cli_call, environment
from test_performance import supplied
from test_sample_material import kit  # noqa: F401

import pocket_music
from pocket_music.errors import PocketError
from pocket_music.material import material_query
from pocket_music.performance import performance_extract, performance_import
from pocket_music.sample_material import (
    load_sample_material, playable_export, sample_material_create, sample_material_query,
    sample_material_replace_pattern, sample_material_transform,
)

NAMES = ('sample_material_create', 'sample_material_query', 'sample_material_transform',
         'playable_export', 'performance_import', 'performance_extract')
PROVIDERS = {function.__name__: function for function in (
    sample_material_create, sample_material_query, sample_material_transform,
    playable_export, performance_import, performance_extract)}


@pytest.fixture
def composed(kit):
    """Prepare real synthetic WAV/MIDI files; never label their playback performed."""
    create_args, _, tmp_path = kit
    calls = []

    def call(name, args):
        result = PROVIDERS[name](**args)
        calls.append((name, args, result))
        return result

    original = call('sample_material_create', create_args)['artifacts']['material']
    queried = call('sample_material_query', {'material': original, 'store_root': create_args['store_root']})
    transformed = call('sample_material_transform', {
        'material': original, 'store_root': create_args['store_root'], 'request_id': 'shift-trigger',
        'expected_revision': queried['sample_material']['revision_sha256'],
        'operations': [{'kind': 'shift', 'trigger_ids': ['t0'], 'amount_qn': {'n': 1, 'd': 16}}],
        'attribution': {'actor': 'fixture', 'statement': 'Literal authored trigger offset.'}})['artifacts']['material']
    exported = call('playable_export', {'material': transformed, 'store_root': create_args['store_root'],
        'request_id': 'package', 'output_dir': str(tmp_path / 'playable-package'),
        'receiver_profile': {'kind': 'ableton_drum_rack_manual', 'host_version': '12.4.7'}})
    midi_path = tmp_path / 'playable-package' / 'triggers.mid'
    attribution = {'actor': 'fixture', 'statement': 'Synthetic MIDI interoperability fixture, never a performed take.'}
    take = call('performance_import', {'store_root': create_args['store_root'], 'request_id': 'trigger-file',
        'source': {'kind': 'smf', 'path': str(midi_path),
            'expected_sha256': hashlib.sha256(midi_path.read_bytes()).hexdigest(),
            'evidence_kind': 'supplied_midi_phrase', 'gaps_qn': []},
        'clock_mapping': {'kind': 'clip_local_only'}, 'attribution': attribution})
    selection = material_query(take['material'], create_args['store_root'])['selection']
    selected = call('performance_extract', {'take': take['take'], 'selection': selection,
        'interpretation': {'kind': 'sample_triggers', 'sample_material': transformed,
                           'approved_losses': ['non_note_events_not_realized']},
        'attribution': attribution, 'store_root': create_args['store_root'], 'request_id': 'trigger-phrase'})
    # Independently supplied pitched MIDI follows the same evidence boundary.
    pitched_take = call('performance_import', {'source': supplied(tmp_path, evidence='supplied_midi_phrase'),
        'clock_mapping': {'kind': 'clip_local_only'}, 'attribution': attribution,
        'store_root': create_args['store_root'], 'request_id': 'pitched-file'})
    pitched_selection = material_query(pitched_take['material'], create_args['store_root'])['selection']
    call('performance_extract', {'take': pitched_take['take'], 'selection': pitched_selection,
        'interpretation': {'kind': 'pitched_notes'}, 'attribution': attribution,
        'store_root': create_args['store_root'], 'request_id': 'pitched-phrase'})
    return {'calls': calls, 'create_args': create_args, 'original': original,
            'transformed': transformed, 'exported': exported, 'selected': selected, 'tmp_path': tmp_path}


def test_all_six_package_exports_actual_cli_and_discovery(composed):
    rows = catalog()
    for name, arguments, direct in composed['calls']:
        assert name in pocket_music.__all__
        assert callable(getattr(pocket_music, name))
        assert getattr(pocket_music, name)(**arguments) == direct
        assert cli_call(composed['tmp_path'], name, arguments) == direct
        descriptor = rows[name]
        assert descriptor['output_schema'] == direct['schema']
        assert descriptor['native_verified'] is False
        assert direct_artifact_families(direct) <= set(descriptor['returned_artifact_schemas'])
        assert descriptor['required_profile'] is not None
    assert set(rows['performance_extract']['accepted_artifact_schemas']) >= {
        'pocket.performance-take/v1', 'pocket.sample-material/v1'}
    assert set(rows['performance_extract']['returned_artifact_schemas']) >= {
        'pocket.material/v1', 'pocket.sample-material/v1', 'pocket.performance-extraction/v1'}
    before = load_sample_material(composed['original'], composed['create_args']['store_root'])
    after = load_sample_material(composed['selected']['material'], composed['create_args']['store_root'])
    assert before['sources'] == after['sources']
    assert after['pattern']['triggers'][0]['onset_qn'] == {'n': 3, 'd': 16}
    assert composed['exported']['coverage']['native_playability'] == 'unverified'


def invalid_nested(calls):
    """Booleans may not impersonate frame offsets, MIDI channels or beat values."""
    originals = {name: args for name, args, _ in calls}
    cases = []
    create = copy.deepcopy(originals['sample_material_create'])
    create['request_id'] = 'bad-frame'
    create['zones'][0]['start_frame'] = False
    cases.append(('sample_material_create', create))
    create = copy.deepcopy(originals['sample_material_create'])
    create['request_id'] = 'bad-channel'
    create['bindings'][0]['channel'] = True
    cases.append(('sample_material_create', create))
    query = copy.deepcopy(originals['sample_material_query'])
    query['material']['sha256'] = True
    cases.append(('sample_material_query', query))
    transform = copy.deepcopy(originals['sample_material_transform'])
    transform['request_id'] = 'bad-shift'
    transform['operations'][0]['amount_qn'] = True
    cases.append(('sample_material_transform', transform))
    export = copy.deepcopy(originals['playable_export'])
    export['request_id'] = 'bad-host'
    export['receiver_profile']['host_version'] = True
    cases.append(('playable_export', export))
    imported = copy.deepcopy(originals['performance_import'])
    imported['request_id'] = 'bad-origin'
    imported['clock_mapping'] = {'kind': 'declared_arrangement_origin', 'origin_qn': True, 'evidence': 'fixture'}
    cases.append(('performance_import', imported))
    extracted = copy.deepcopy(originals['performance_extract'])
    extracted['request_id'] = 'bad-selection'
    extracted['selection']['material_revision'] = True
    cases.append(('performance_extract', extracted))
    return cases


def test_actual_cli_strict_boolean_and_unknown_arguments(composed):
    for name, arguments in invalid_nested(composed['calls']):
        with pytest.raises(PocketError):
            PROVIDERS[name](**arguments)
        error = cli_call(composed['tmp_path'], name, arguments, success=False)
        assert error['error'] == 'PocketError'
    for name, arguments, _ in composed['calls'][:6]:
        with pytest.raises(TypeError, match='unexpected'):
            PROVIDERS[name](**(arguments | {'unexpected': True}))
        assert cli_call(composed['tmp_path'], name, arguments | {'unexpected': True},
                        success=False)['error'] == 'TypeError'


@pytest.mark.skipif(importlib.util.find_spec('mcp') is None, reason='Optional MCP transport')
def test_all_six_actual_stdio_parity_schema_and_strict_inputs(composed):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def exchange():
        params = StdioServerParameters(command=sys.executable,
            args=['-m', 'pocket_music.mcp_server'], env=environment())
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            listed = {tool.name: tool for tool in (await session.list_tools()).tools}
            for name in NAMES:
                assert name in listed
                assert listed[name].inputSchema['additionalProperties'] is False
                assert listed[name].annotations.readOnlyHint is (name == 'sample_material_query')
            for name, arguments, direct in composed['calls']:
                result = await session.call_tool(name, arguments)
                assert not result.isError, result.content
                assert result.structuredContent is None
                assert len(result.content) == 1
                assert json.loads(result.content[0].text) == direct
            for name, arguments in invalid_nested(composed['calls']):
                assert (await session.call_tool(name, arguments)).isError
            for name, arguments, _ in composed['calls'][:6]:
                assert (await session.call_tool(name, arguments | {'unexpected': True})).isError

    asyncio.run(asyncio.wait_for(exchange(), timeout=90))


def test_sample_material_replace_pattern_python_cli_mcp_and_discovery(composed):
    store = composed['create_args']['store_root']
    before = load_sample_material(composed['original'], store)
    pattern = copy.deepcopy(before['pattern'])
    pattern['triggers'][0]['onset_qn'] = {'n': 1, 'd': 8}
    args = {
        'material': composed['original'],
        'store_root': store,
        'request_id': 'replace-pattern-parity',
        'pattern': pattern,
        'attribution': {'actor': 'fixture', 'statement': 'Direct replace_pattern parity fixture.'},
    }
    assert 'sample_material_replace_pattern' in pocket_music.__all__
    assert callable(pocket_music.sample_material_replace_pattern)
    direct = sample_material_replace_pattern(**args)
    assert pocket_music.sample_material_replace_pattern(**args) == direct
    assert cli_call(composed['tmp_path'], 'sample_material_replace_pattern', args) == direct

    descriptor = catalog()['sample_material_replace_pattern']
    assert descriptor['output_schema'] == 'pocket.operation-receipt/v1'
    assert descriptor['required_profile'] == 'source-bound-sample-triggers/v1'
    assert descriptor['accepted_handles'] == ['pocket.artifact-handle/v1']
    assert descriptor['accepted_artifact_schemas'] == ['pocket.sample-material/v1']
    assert descriptor['returned_artifact_schemas'] == ['pocket.sample-material/v1']
    assert descriptor['native_verified'] is False
    assert descriptor['prerequisites']

    bad_material = copy.deepcopy(args)
    bad_material['request_id'] = 'replace-pattern-bad-sha'
    bad_material['material']['sha256'] = True
    with pytest.raises(PocketError):
        sample_material_replace_pattern(**bad_material)
    assert cli_call(composed['tmp_path'], 'sample_material_replace_pattern', bad_material, success=False)['error'] == 'PocketError'

    with pytest.raises(TypeError, match='unexpected'):
        sample_material_replace_pattern(**(args | {'unexpected': True}))
    assert cli_call(composed['tmp_path'], 'sample_material_replace_pattern', args | {'unexpected': True}, success=False)['error'] == 'TypeError'

    if importlib.util.find_spec('mcp') is not None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def exchange():
            params = StdioServerParameters(command=sys.executable,
                args=['-m', 'pocket_music.mcp_server'], env=environment())
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                listed = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert 'sample_material_replace_pattern' in listed
                tool = listed['sample_material_replace_pattern']
                assert tool.inputSchema['additionalProperties'] is False
                assert tool.annotations.readOnlyHint is False
                assert tool.annotations.idempotentHint is True
                result = await session.call_tool('sample_material_replace_pattern', args)
                assert not result.isError, result.content
                assert result.structuredContent is None
                assert len(result.content) == 1
                assert json.loads(result.content[0].text) == direct
                assert (await session.call_tool('sample_material_replace_pattern', bad_material)).isError
                assert (await session.call_tool('sample_material_replace_pattern', args | {'unexpected': True})).isError

        asyncio.run(asyncio.wait_for(exchange(), timeout=90))
