"""Shared test fixtures for script runs."""

import json
from management_portal.society_service.script_runs import runner


def execute(work, runtime, code, *, timeout=None, arguments=None):
    suffix = {'python': '.py', 'javascript': '.mjs', 'bash': '.sh'}[runtime]
    script = work / ('script' + suffix)
    script.write_text(code)
    root = work / 'run'
    (root / 'io/artifacts').mkdir(parents=True)
    (root / 'io/input.json').write_text(json.dumps({'caller_id':'resident_aaaaaaaaaaaa', 'arguments': arguments or {}}))
    config = {'runtime':runtime,'path':str(script),'cwd':str(work),
              'timeout_seconds':timeout,'argv':['hello world']}
    calls = []
    def forward(request):
        calls.append(request)
        return {'status':'committed','result':{'caller_id':'resident_aaaaaaaaaaaa'}}
    result = runner.run(config, root, forward=forward)
    return result, root, calls
