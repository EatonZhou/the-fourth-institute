"""Cycle the Society unit of a disposable Linux Release, recording systemd receipts."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from linux_release_deployment import environment, run


def cycle(base, label='society-cycle'):
    base = base.resolve()
    if not re.fullmatch('[a-z0-9-]+', label):
        raise ValueError('Invalid evidence label')
    fixture = json.loads((base / 'fixture.json').read_text())
    root = base / 'instance'
    name = fixture['name']
    code = base / 'release/code'
    manifest = json.loads((root / 'instance.json').read_text())
    if not (re.fullmatch(r'tau-linux-[0-9a-f]{10}', name)
            and str(base) == fixture['base'] and str(root.resolve()) == fixture['root']
            and manifest['name'] == name):
        raise ValueError('Disposable instance identity mismatch')
    unit = f'tfi-{name}-society.service'
    # Verify the official instance registration independently of the test journal.
    subprocess.run(['/usr/bin/python3.12', '-c',
        'from management_common.host_instances import read_registry; import sys; '
        'assert read_registry().get(sys.argv[1]) == sys.argv[2]', name, str(root)],
        cwd=code, env=environment(base), check=True)

    def observe():
        properties = 'Id,ActiveState,MainPID,InvocationID,WorkingDirectory,RequiredBy,BoundBy,ConsistsOf'
        output = subprocess.check_output(['systemctl', '--user', 'show', unit, '--property=' + properties],
                                         env=environment(base), text=True)
        values = dict(line.split('=', 1) for line in output.splitlines())
        if values['Id'] != unit or values['WorkingDirectory'] != str(code):
            raise ValueError('Society service does not belong to the exported installation')
        if any(values[k] for k in ('RequiredBy', 'BoundBy', 'ConsistsOf')):
            raise ValueError('Stopping this unit could stop dependent units')
        return values

    path = base / 'evidence' / (label + '.json')
    with path.open('x') as stream:
        record = {'instance': name, 'before': observe()}
        try:
            before = record['before']
            if before['ActiveState'] != 'active' or int(before['MainPID']) <= 0:
                raise RuntimeError('Expected a running fixture Society service')
            if run(base, label + '-stop', ['systemctl', '--user', 'stop', unit]):
                raise RuntimeError('Society stop failed')
            try:
                record['stopped'] = observe()
                if record['stopped']['ActiveState'] != 'inactive' or record['stopped']['MainPID'] != '0':
                    raise RuntimeError('Society did not stop')
            finally:
                if run(base, label + '-start', ['systemctl', '--user', 'start', unit]):
                    raise RuntimeError('Society start failed')
            after = record['after'] = observe()
            if (after['ActiveState'] != 'active' or int(after['MainPID']) <= 0
                    or not after['InvocationID'] or after['InvocationID'] == before['InvocationID']):
                raise RuntimeError('Missing new active Society invocation')
        finally:
            json.dump(record, stream, indent=2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--label', default='society-cycle')
    args = parser.parse_args()
    cycle(args.base, args.label)
