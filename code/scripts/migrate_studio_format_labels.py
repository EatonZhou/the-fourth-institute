"""One-time, authenticated update of the three reviewed Studio scripts.

Run with the frozen operation manifest during the category-four release. Remove
this script after verified success; keep its per-item receipt and Git history.
"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def migrate(call, specification):
    arguments = specification['arguments']
    lineage_id = arguments['lineage_id']
    before = call('GetLineage', {'lineage_id': lineage_id})['lineage']
    if before['revision'] != specification['expected_version']:
        raise ValueError('Studio graph changed since review')
    components = {item['id']: item for item in before['program']['components']}
    expected = deepcopy(before['program'])
    expected_components = {item['id']: item for item in expected['components']}
    for operation in arguments['operations']:
        identifier = operation['id']
        source = components[identifier]['config']['script']
        if hashlib.sha256(source.encode()).hexdigest() != specification['before_sha256'][identifier]:
            raise ValueError('Studio script changed since review')
        runtime = before.get('program_effect_runtime', {}).get(identifier, {})
        if runtime.get('status') not in (None, 'executed'):
            raise ValueError('Studio Effect has unfinished work')
        output = runtime.get('outputs') or {}
        if output.get('message_id'):
            state = call('GetInputState', {'resident_id': output['resident_id'],
                                          'message_id': output['message_id']})['input_state']
            if state['state'] not in ('completed', 'cancelled', 'failed', 'rejected'):
                raise ValueError('Studio input has unfinished work')
        expected_components[identifier]['config']['script'] = operation['changes']['config.script']
    call('ApplyLineageChanges', arguments, expected_version=before['revision'])
    after = call('GetLineage', {'lineage_id': lineage_id})['lineage']
    if after['program'] != expected:
        raise ValueError('Studio readback differs from the reviewed scripts and preserved graph')
    return {'lineage_id': lineage_id, 'revision': after['revision'], 'results': [
        {'effect_id': op['id'], 'status': 'updated', 'sha256': hashlib.sha256(
            op['changes']['config.script'].encode()).hexdigest()} for op in arguments['operations']]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resident-id', required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    evidence = {'calls': []}
    def call(instruction, arguments, *, expected_version=None):
        argv = [sys.executable, str(Path(__file__).with_name('resident_hatg_instruction.py')),
                '--resident-id', args.resident_id, 'call', instruction,
                '--arguments-json', json.dumps(arguments), '--max-attempts', '1']
        if expected_version is not None:
            argv.extend(['--expected-version', json.dumps(expected_version),
                         '--idempotency-key', 'b841-studio-format-labels-' + str(expected_version)])
        result = subprocess.run(argv, capture_output=True, text=True, check=False)
        reply = json.loads(result.stdout)
        evidence['calls'].append(reply)
        if result.returncode or reply.get('status') != 'committed':
            raise RuntimeError('Formal Studio operation did not commit: ' + instruction)
        return reply['result']
    try:
        evidence['result'] = migrate(call, json.loads(args.manifest.read_text()))
        evidence['ok'] = True
    finally:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
        args.receipt.chmod(0o600)
    print(json.dumps(evidence['result']))


if __name__ == '__main__':
    main()
