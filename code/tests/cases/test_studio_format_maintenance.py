from copy import deepcopy
import hashlib

import pytest

from scripts.migrate_studio_format_labels import migrate


@pytest.mark.parametrize('obstacle', ['revision', 'script', 'running', None])
def test_reviewed_studio_update_preserves_graph_and_refuses_new_work(obstacle):
    original = {'revision': 52, 'program': {'components': [
        {'id': 'effect', 'config': {'script': 'old', 'endpoints': ['target']}}],
        'wires': [{'id': 'bound', 'target': 'designer'}]},
        'program_effect_runtime': {'effect': {'status': 'executed',
            'outputs': {'resident_id': 'designer', 'message_id': 'request'}}}}
    state = deepcopy(original)
    spec = {'expected_version': 52, 'before_sha256': {
        'effect': hashlib.sha256(b'old').hexdigest()}, 'arguments': {
        'lineage_id': 'lineage', 'operations': [{'op': 'update', 'kind': 'component',
            'id': 'effect', 'changes': {'config.script': 'current'}}]}}
    writes = []
    if obstacle == 'revision':
        state['revision'] += 1
    if obstacle == 'script':
        state['program']['components'][0]['config']['script'] = 'user edit'
    def call(name, arguments, **options):
        if name == 'GetLineage':
            return {'lineage': deepcopy(state)}
        if name == 'GetInputState':
            return {'input_state': {'state': 'running' if obstacle == 'running' else 'completed'}}
        assert name == 'ApplyLineageChanges' and options['expected_version'] == state['revision']
        writes.append(deepcopy(arguments))
        state['program']['components'][0]['config']['script'] = 'current'
        state['revision'] += 1
        return {}
    if obstacle:
        with pytest.raises(ValueError):
            migrate(call, spec)
        assert not writes
    else:
        report = migrate(call, spec)
        assert len(writes) == 1 and report['revision'] == 53
        assert report['results'][0]['status'] == 'updated'
        assert state['program']['wires'] == original['program']['wires']
        assert state['program']['components'][0]['config']['endpoints'] == ['target']
