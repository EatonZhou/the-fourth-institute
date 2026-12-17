"""The shared TAU browser bootstrap opens one authenticated browser and leaves receipts (decision_c953eab654cd).

:module: platform.core
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from management_portal.features.test_framework.catalog import ROOT

BOOTSTRAP = ROOT / 'management_portal/features/test_framework/tau_browser.js'


class _Portal(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        if self.path == '/lifecycle':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.headers.get('X-Portal-Resource-Lifecycle', '').encode())
            return
        cookie = self.headers.get("Cookie", "")
        user = cookie.split("db_session=", 1)[1].split(";", 1)[0] if "db_session=" in cookie else ""
        if user == "identity-cookie-secret":
            self.close_connection = True
            return
        build = cookie.split("fixture_build=", 1)[1].split(";", 1)[0] if "fixture_build=" in cookie else "dev-fixture"
        body = json.dumps({"username": user, "build_id": build} if user else {}).encode()
        self.send_response(200 if user else 401)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802 - http.server API
        # GetInputState: the message runs for two reads, then completes.
        call = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        type(self).requests.append({
            'instruction': call['instruction'], 'key': call.get('idempotency_key'),
            'request_id': self.headers.get('X-Portal-Request-ID'),
        })
        failures = type(self).read_failures.get(call['instruction'], [])
        if failures:
            status = failures.pop(0)
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'status':'failed','error':{'code':'fixture.read_unavailable'}}).encode())
            return
        if call['instruction'] == 'Delayed':
            # Give the local server time to receive the request even on a
            # busy shard. Hold only the call exercising the explicit budget.
            if call.get('idempotency_key') == 'same-key':
                time.sleep(2)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            try:
                self.wfile.write(json.dumps({'status': 'committed', 'result': {'accepted': True}}).encode())
            except BrokenPipeError:
                pass  # The deliberately short explicit request budget expired.
            return
        if call['instruction'] == 'PendingOnce':
            attempt = sum(r['instruction'] == 'PendingOnce' for r in type(self).requests)
            body = {'instruction_id': 'inst_fixture_pending', 'replayed': attempt > 1,
                    'status': 'committed' if attempt > 1 else 'failed',
                    'result': {'accepted': True},
                    'error': {'code': 'instruction.projection_pending'}}
            self.send_response(200 if attempt > 1 else 503)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
            return
        if call["instruction"] == "Disconnect":
            self.close_connection = True
            return
        if call["instruction"] == "Rejected":
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "failed", "error": {
                "code": "authorization.denied", "message": "private-error-message",
                "details": {"secret": "private-error-details"}}}).encode())
            return
        if call['instruction'] == 'GetTriggerPath':
            args = call['arguments']
            type(self).trigger_requests.append(args)
            valid = args.get('lineage_id') == 'lineage_fixture' and args.get('trigger_path_id')
            body = {'status': 'failed', 'error': {'code': 'fixture.missing_identity'}}
            if valid:
                terminal = (args['trigger_path_id'] == 'path_delayed_terminal'
                            and sum(r['trigger_path_id'] == 'path_delayed_terminal'
                                    for r in type(self).trigger_requests) >= 3)
                body = {'status': 'committed', 'result': {
                    'path': {'trigger_path_id': 'unexpected' if args['trigger_path_id'] == 'path_mismatch'
                             else args['trigger_path_id'], 'status': 'completed' if terminal else 'running'},
                    'steps': {'items': [{'step_id': 'step_a'}], 'next_offset': 1},
                    'edges': {'items': [], 'next_offset': None},
                    'execution_links': {'items': [], 'next_offset': None},
                    'executions': {'items': [{'execution_id': 'exec_a', 'status': 'running'}], 'next_offset': None},
                }}
            self.send_response(200 if valid else 400)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
            return
        reads = type(self).input_reads = getattr(type(self), "input_reads", 0) + 1
        state = "running" if reads <= 2 else "completed"
        if call["arguments"]["message_id"] == "msg_failed":
            state = "failed"
        body = json.dumps({"status": "committed", "result": {"input_state": {
            "message_id": call["arguments"]["message_id"], "state": state}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return None


@pytest.fixture
def portal():
    _Portal.input_reads = 0
    _Portal.requests = []
    _Portal.trigger_requests = []
    _Portal.read_failures = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Portal)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _open(tmp_path: Path, origin: str, user: str, body: str = "") -> subprocess.CompletedProcess:
    evidence = tmp_path / "evidence"
    evidence.mkdir(exist_ok=True)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"cookies": [{
        "name": "db_session", "value": user, "domain": "127.0.0.1", "path": "/",
        "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax"}], "origins": []}))
    script = (
        f"const {{ openPortal }} = require({json.dumps(str(BOOTSTRAP))});"
        f"(async () => {{ const p = await openPortal({{ evidenceDir: {json.dumps(str(evidence))},"
        f" storageState: {json.dumps(str(state))}, origin: {json.dumps(origin)} }});"
        " try { console.log(JSON.stringify({ actor: p.actor, build: p.buildId, title: await p.page.title() }));"
        f" {body} }}"
        " finally { await p.close(); } })().catch(e => { console.error(e.message); process.exit(3); });"
    )
    return subprocess.run(["node", "-e", script], cwd=evidence, capture_output=True, text=True, timeout=120)


def test_prompt_first_refresh_waits_for_the_original_view_to_remount(tmp_path, portal):
    """Execute the published readiness example against an asynchronously refreshed view."""
    prompt = (ROOT / 'management_portal/features/test_framework/config/tau_runner_prompt.md').read_text()
    example = prompt.split('```javascript\n', 1)[1].split('```', 1)[0]
    result = _open(tmp_path, portal, 'test-actor',
        "const portal=p; const page=p.page;"
        "await page.setContent('<button>Refresh</button><section role=region aria-label=Fixture><span>Persisted</span></section>');"
        "await page.evaluate(()=>{window.clicks=0;document.querySelector('button').onclick=()=>{"
        " window.clicks++; const region=document.querySelector('section'); region.innerHTML='';"
        " setTimeout(()=>{region.innerHTML='<span>Persisted</span>';},200); };});"
        "const expectedRegion=page.getByRole('region',{name:'Fixture'}), expectedText='Persisted';"
        "const refreshButton=page.getByRole('button',{name:'Refresh'});"
        "const waitForOriginalResponse=()=>{throw Error('cached refresh must not require a response');};"
        + example +
        "if(await page.evaluate(()=>window.clicks)!==1)throw Error('repeated refresh');")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in (tmp_path / 'evidence/tau-browser-observations.jsonl').read_text().splitlines()]
    ends = [row for row in rows if row['kind'] == 'action_finished']
    assert len(ends) == 1 and ends[0]['status'] == 'completed'
    assert ends[0]['duration_ms'] >= 200


def test_navigation_uses_new_document_target_before_domcontentloaded(tmp_path, portal):
    result = _open(tmp_path, portal, 'test-actor',
        "const assert = require('node:assert/strict');"
        f"const {{ navigateToVisible }} = require({json.dumps(str(BOOTSTRAP.with_name('tau_evidence.js')))});"
        """
        const page = p.page;
        let revision = 0;
        await page.route('**/reader', route => route.fulfill({
          contentType: 'text/html',
          body: '<script defer src="/slow.js"></script><main>Revision ' + (++revision) + '</main>'
        }));
        await page.route('**/slow.js', () => {});
        const target = text => page.getByText(text, {exact:true});
        await navigateToVisible(target('Revision 1'), {url:'/reader'});
        await navigateToVisible(target('Revision 2'));
        assert.equal(revision, 2);
        assert.equal(await page.evaluate(() =>
          performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd), 0);
        await assert.rejects(navigateToVisible(target('Revision 2'), {timeoutMs:1000}));
        assert.equal(revision, 3);
        """)
    assert result.returncode == 0, result.stderr


def test_failed_input_ends_running_tool_wait_before_stop(tmp_path, portal):
    result = _open(tmp_path, portal, 'test-actor',
        "const assert = require('node:assert/strict');"
        "await assert.rejects(p.waitForRunningActivity({residentId:'resident_fixture',"
        "messageId:'msg_failed',timeoutMs:3000}), {code:'tau.input_ended',inputStatus:'failed'});")
    assert result.returncode == 0, result.stderr
    assert [r['instruction'] for r in _Portal.requests] == ['GetInputState']


def test_instruction_has_an_explicit_finite_budget_and_never_replays_transport_timeouts(tmp_path, portal):
    result = _open(tmp_path, portal, 'test-actor',
        "const post = p.context.request.post.bind(p.context.request);"
        "p.context.request.post = (url, options) => post(url, {timeout:1000, ...options});"
        "const value = await p.instruction('Delayed');"
        "if (!value.accepted) throw Error('missing original receipt');"
        "let failed=false; try { await p.instruction('Delayed', {}, {key:'same-key', timeoutMs:1000}); }"
        "catch (_) { failed=true; } if (!failed) throw Error('explicit timeout ignored');")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text().splitlines()]
    ends = [row for row in rows if row['kind'] == 'request_finished']
    assert [row['timeout_ms'] for row in ends] == [180_000, 1000]
    assert ends[0]['http_status'] == 200
    assert ends[1]['http_status'] is None
    assert ends[1]['error']['transport_error_name'] == 'TimeoutError'
    assert len(_Portal.requests) == 2


def test_the_bootstrap_opens_the_portal_test_identity_and_records_its_lifecycle(tmp_path, portal):
    """TAU 浏览器以 test-actor 身份启动，记录启动与关闭并删除临时配置目录

    :module: spec.design-governance"""
    close_path = tmp_path / 'evidence/tau-browser-close.json'
    result = _open(tmp_path, portal, "test-actor", body=(
        "const closeContext = p.context.close.bind(p.context);"
        "p.context.close = async () => {"
        f" const started = JSON.parse(require('fs').readFileSync({json.dumps(str(close_path))},'utf8'));"
        " if (started.status !== 'closing' || !started.started_at || started.ready) throw Error('missing original close start');"
        " await closeContext(); };"
    ))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1])["actor"] == "test-actor"
    launch = json.loads((tmp_path / "evidence/tau-browser-launch.json").read_text())
    closed = json.loads((tmp_path / "evidence/tau-browser-close.json").read_text())
    assert launch["ok"] is True and launch["build_id"] == "dev-fixture"
    assert closed["ok"] is True and not Path(launch["profile_root"]).exists()
    assert closed['status'] == 'completed' and closed['ready'] is True
    assert closed['started_at'] <= closed['finished_at']
    assert closed['duration_ms'] >= 0


def test_framework_browser_runtime_survives_a_helpers_different_home(tmp_path, portal, monkeypatch):
    """TAU 子进程使用框架登记的 Python 和浏览器目录，不依赖 Resident 的 HOME。"""
    if sys.platform == "win32":
        cache = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"
    elif sys.platform == "darwin":
        cache = Path.home() / "Library/Caches/ms-playwright"
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "ms-playwright"
    browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    context = {"resource_lifecycle_id": "e" * 64, "browser_runtime": {
        "python_executable": sys.executable, "browsers_path": browsers}}
    (evidence / "run-context.json").write_text(json.dumps(context))
    monkeypatch.setenv("HOME", str(tmp_path / "another-home"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "absent-browser-cache"))

    result = _open(tmp_path, portal, "test-actor")

    assert result.returncode == 0, result.stderr
    launch = json.loads((evidence / "tau-browser-launch.json").read_text())
    assert launch["ok"] and launch["actor"] == "test-actor"
    assert not (tmp_path / "absent-browser-cache").exists()
    assert json.loads((evidence / "run-context.json").read_text())["browser_runtime"] == context["browser_runtime"]


def test_the_bootstrap_refuses_a_browser_with_another_identity(tmp_path, portal):
    """浏览器身份不是 test-actor 时 TAU 启动失败并清理配置目录

    :module: spec.design-governance"""
    result = _open(tmp_path, portal, "someone-else")

    assert result.returncode == 3
    assert "expected test-actor" in result.stderr
    launch = json.loads((tmp_path / "evidence/tau-browser-launch.json").read_text())
    assert launch["ok"] is False and not Path(launch["profile_root"]).exists()


def test_the_bootstrap_records_build_change_before_exposing_the_first_page(tmp_path, portal):
    """TAU 浏览器在打开第一个页面之前记录构建版本的变化"""
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    context = {'resource_lifecycle_id': 'b' * 64, 'build_id': 'dev-original', 'case_id': 'test-original'}
    (evidence / 'run-context.json').write_text(json.dumps(context))
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const fs = require('fs');"
        " const before = JSON.parse(fs.readFileSync('run-context.json', 'utf8'));"
        " console.log(JSON.stringify({context:before, url:p.page.url()}));"
        " await p.page.goto('/lifecycle');"
    ))
    assert result.returncode == 0, result.stderr
    before = json.loads(result.stdout.strip().splitlines()[-1])
    assert before['url'] == 'about:blank'
    assert before['context']['build_id'] == 'dev-original'
    assert before['context']['case_id'] == 'test-original'
    observation, = before['context']['build_observations']
    assert observation['build_id'] == 'dev-fixture'
    assert observation['source'] == 'authenticated_browser_launch'
    launch = json.loads((evidence / 'tau-browser-launch.json').read_text())
    assert observation['observed_at'] == launch['observed_at']
    assert observation['recorded_at'] <= launch['written_at']
    assert launch['expected_build_id'] == 'dev-original'


def test_browser_and_api_requests_share_the_framework_resource_lifecycle(tmp_path, portal):
    """TAU 浏览器的页面请求和 API 请求带同一个资源生命周期 ID"""
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    lifecycle = 'a' * 64
    (evidence / 'run-context.json').write_text(json.dumps({'resource_lifecycle_id': lifecycle}))
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const api = await p.context.request.get('/lifecycle');"
        " const page = await p.page.goto('/lifecycle');"
        " console.log(JSON.stringify({api:await api.text(),page:await page.text()}));"
    ))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {'api': lifecycle, 'page': lifecycle}


@pytest.mark.parametrize("actor", ["test-actor", "someone-else"])
def test_identity_recheck_records_the_actual_reloaded_generation_and_rejects_another_actor(tmp_path, portal, actor):
    """页面重载后身份复查记录实际构建版本，登录身份换成他人时失败"""
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    (evidence / 'run-context.json').write_text(json.dumps({
        'resource_lifecycle_id': 'c' * 64, 'build_id': 'dev-fixture'}))
    result = _open(tmp_path, portal, 'test-actor', body=(
        "await p.page.goto('/before');"
        f" await p.context.addCookies([{{name:'fixture_build',value:'dev-reloaded',url:{json.dumps(portal)}}},"
        f"{{name:'db_session',value:{json.dumps(actor)},url:{json.dumps(portal)}}}]);"
        " await p.page.reload(); await p.verifyIdentity();"
    ))
    assert result.returncode == (0 if actor == 'test-actor' else 3), result.stderr
    records = [json.loads(line) for line in (evidence / 'tau-browser-identity.jsonl').read_text().splitlines()]
    initial, recheck = records
    assert initial['build_id'] == 'dev-fixture'
    assert initial['call_id'] != recheck['call_id']
    assert recheck['source'] == 'explicit_recovery'
    assert recheck['actor'] == actor and recheck['build_id'] == 'dev-reloaded'
    assert recheck['me_status'] == 200 and recheck['ok'] == (actor == 'test-actor')
    assert recheck['started_at'] <= recheck['observed_at'] <= recheck['finished_at']
    assert recheck['duration_ms'] > 0
    original = json.loads((evidence / 'run-context.json').read_text())
    assert original['build_id'] == 'dev-fixture'
    if actor == 'test-actor':
        assert original['build_observations'][-1]['build_id'] == 'dev-reloaded'
    else:
        assert 'build_observations' not in original


def test_identity_recheck_records_return_to_the_initial_build_without_duplicate_observations(tmp_path, portal):
    """身份复查时构建切回初始版本也被记录，同一构建不重复记录"""
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    (evidence / 'run-context.json').write_text(json.dumps({
        'resource_lifecycle_id': 'd' * 64, 'build_id': 'dev-fixture'}))
    result = _open(tmp_path, portal, 'test-actor', body=(
        f"await p.context.addCookies([{{name:'fixture_build',value:'dev-reloaded',url:{json.dumps(portal)}}}]);"
        " await p.verifyIdentity(); await p.verifyIdentity();"
        f" await p.context.addCookies([{{name:'fixture_build',value:'dev-fixture',url:{json.dumps(portal)}}}]);"
        " await p.verifyIdentity();"
    ))
    assert result.returncode == 0, result.stderr
    context = json.loads((evidence / 'run-context.json').read_text())
    assert context['build_id'] == 'dev-fixture'
    assert [r['build_id'] for r in context['build_observations']] == ['dev-reloaded', 'dev-fixture']
    assert len((evidence / 'tau-browser-identity.jsonl').read_text().splitlines()) == 4


def test_instruction_failure_receipt_preserves_status_and_code_without_private_details(tmp_path, portal):
    """TAU 指令失败记录保留 HTTP 状态和错误码，不含私密错误详情"""
    result = _open(tmp_path, portal, 'test-actor', body=(
        "try { await p.instruction('Rejected'); } catch (_) {}"
    ))
    assert result.returncode == 0, result.stderr
    text = (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text()
    records = [json.loads(line) for line in text.splitlines()]
    assert records[-1]['status'] == 'failed'
    assert records[-1]['error']['code'] == 'authorization.denied'
    assert records[-1]['error']['http_status'] == 403
    assert 'private-error' not in text and 'secret' not in text


def test_a_framework_case_cannot_silently_open_an_untracked_browser(tmp_path, portal):
    """运行上下文缺少 resource_lifecycle_id 时，TAU 浏览器拒绝启动"""
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    (evidence / 'run-context.json').write_text('{}')
    result = _open(tmp_path, portal, 'test-actor')
    assert result.returncode == 3
    assert 'missing resource_lifecycle_id' in result.stderr
    assert not (evidence / 'tau-browser-host.json').exists()


@pytest.mark.parametrize("stage", ["identity", "instruction"])
def test_api_transport_failure_never_exposes_authenticated_call_logs(tmp_path, portal, stage):
    """TAU API 传输异常不暴露认证调用日志

    身份读取和指令传输断开时只返回安全诊断；异常输出与启动回执不包含 Cookie 或库调用日志。

    :design: decision_c953eab654cd
    """
    body = (
        f"await p.context.addCookies([{{name:'fixture_secret',value:'instruction-cookie-secret',url:{json.dumps(portal)}}}]);"
        " try { await p.instruction('Disconnect'); } catch(error) {"
        " console.error(error); console.error(JSON.stringify(error)); throw error; }"
    ) if stage == "instruction" else ""
    result = _open(tmp_path, portal, "identity-cookie-secret" if stage == "identity" else "test-actor", body)

    assert result.returncode == 3
    assert f"TAU {stage} transport failed" in result.stderr
    receipts = "".join(p.read_text() for p in (tmp_path / "evidence").glob("tau-browser-*.json"))
    helper_log = tmp_path / 'evidence/tau-helper-calls.jsonl'
    if stage == 'instruction':
        rows = [json.loads(line) for line in helper_log.read_text().splitlines()]
        assert [r['kind'] for r in rows] == ['call_started', 'request_started', 'request_finished', 'call_finished']
        assert len({r['call_id'] for r in rows}) == 1
        assert rows[1]['request_id'] == rows[2]['request_id'] == _Portal.requests[0]['request_id']
        assert rows[2]['http_status'] is None
        assert rows[-1]['status'] == 'failed'
        assert rows[-1]['duration_ms'] > 0
        assert rows[-1]['error']['code'] == 'tau.transport_failed'
        assert rows[-1]['error']['http_status'] is None
        receipts += helper_log.read_text()
    for secret in ("identity-cookie-secret", "instruction-cookie-secret", "db_session", "Cookie:", "Call log:"):
        assert secret not in result.stdout + result.stderr + receipts


def test_instruction_attempts_keep_transport_identity_separate_from_idempotency(tmp_path, portal):
    """同一 ISA 调用重试保留业务幂等键，每次实际 HTTP 的 ID、状态、原始时延独立可对账。"""
    result = _open(tmp_path, portal, 'test-actor', body=(
        "await p.instruction('PendingOnce', {}, {key:'private-idempotency-key',attempts:2});"
        " await Promise.all(['msg_b','msg_c'].map(id => p.inputState('resident_111111111111',id)));"
    ))
    assert result.returncode == 0, result.stderr
    text = (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    starts = {r['request_id']: r for r in rows if r['kind'] == 'request_started'}
    ends = {r['request_id']: r for r in rows if r['kind'] == 'request_finished'}
    assert starts.keys() == ends.keys() == {r['request_id'] for r in _Portal.requests}
    assert len(starts) == 4
    pending = [r for r in ends.values() if r['tool'] == 'PendingOnce']
    assert [r['attempt'] for r in pending] == [1, 2]
    assert len({r['call_id'] for r in pending}) == 1
    assert [r['http_status'] for r in pending] == [503, 200]
    assert [r['replayed'] for r in pending] == [False, True]
    assert all(r['instruction_id'] == 'inst_fixture_pending' for r in pending)
    assert [r['key'] for r in _Portal.requests[:2]] == ['private-idempotency-key'] * 2
    assert all(r['duration_ms'] > 0 and starts[k]['at'] <= r['at'] for k, r in ends.items())
    assert 'private-idempotency-key' not in text and 'resident_111111111111' not in text


def test_instruction_helper_failures_keep_original_safe_target_scope(tmp_path, portal):
    """API helper每个原HTTP保留与页面观察相同的目标摘要，错误不丢失身份也不记录正文。"""
    from hashlib import sha256

    _Portal.read_failures = {'GetLineage': [404, 404], 'GetResident': [403],
                             'ReadResource': [404], 'Unknown': [404]}
    calls = [('GetLineage', {'lineage_id': 'lineage_111111111111'}),
             ('GetLineage', {'lineage_id': 'lineage_222222222222'}),
             ('GetResident', {'resident_id': 'resident_333333333333'}),
             ('ReadResource', {'address': 'private-original-address', 'preview': True}),
             ('Unknown', {'address': 'private-unknown-address', 'text': 'private-body'})]
    result = _open(tmp_path, portal, 'test-actor', body=(
        f'for(const [name,args] of {json.dumps(calls)})'
        '{try {await p.instruction(name,args);} catch {}}'
    ))
    assert result.returncode == 0, result.stderr
    text = (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    starts = [r for r in rows if r['kind'] == 'request_started']
    ends = [r for r in rows if r['kind'] == 'request_finished']
    assert len(starts) == len(ends) == len(calls)
    assert [r['http_status'] for r in ends] == [404, 404, 403, 404, 404]
    expected = [('lineage', 'lineage_111111111111'), ('lineage', 'lineage_222222222222'),
                ('resident', 'resident_333333333333'), ('resource', 'private-original-address')]
    for index, (kind, target) in enumerate(expected):
        scope = starts[index]['resource_scope']
        assert scope['kind'] == kind
        assert scope['target_sha256'] == sha256(target.encode()).hexdigest()
        assert all(r['resource_scope'] == scope for r in rows if r['call_id'] == starts[index]['call_id'])
        assert starts[index]['request_id'] == ends[index]['request_id']
        assert ends[index]['duration_ms'] > 0
        assert target not in text
    assert starts[3]['resource_scope']['read_mode'] == 'preview'
    assert 'resource_scope' not in starts[4]
    assert 'private-unknown-address' not in text and 'private-body' not in text


def test_the_bootstrap_waits_for_one_message_by_its_own_input_state(tmp_path, portal):
    """TAU 共享启动器按消息 ID 读取并等待这条消息自己的处理状态

    portal.inputState / waitForInput 以浏览器的 test-actor 会话调用 GetInputState，按消息 ID 判断执行中、完成或取消，不从页面事件推断。

    :module: spec.design-governance
    :design: decision_c953eab654cd
    """
    result = _open(tmp_path, portal, "test-actor", body=(
        "const first = await p.inputState('resident_111111111111', 'msg_a');"
        " const done = await p.waitForInput('resident_111111111111', 'msg_a', { intervalMs: 50 });"
        " await Promise.all(['msg_b', 'msg_c'].map(id => p.inputState('resident_111111111111', id)));"
        " console.log(JSON.stringify({ first: first.state, done: done.state }));"
    ))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"first": "running", "done": "completed"}
    text = (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    starts = {r['call_id']: r for r in rows if r['kind'] == 'call_started'}
    ends = {r['call_id']: r for r in rows if r['kind'] == 'call_finished'}
    assert len(starts) == len(ends) == 5
    assert starts.keys() == ends.keys()
    assert all(r['tool'] == 'GetInputState' for r in rows)
    assert all(r['status'] == 'completed' and r['duration_ms'] > 0 for r in ends.values())
    assert all(starts[key]['at'] <= ends[key]['at'] for key in starts)
    assert 'resident_111111111111' not in text and 'msg_a' not in text


def test_template_account_preflight_checks_steward_before_apply(tmp_path, portal):
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert=require('node:assert/strict');"
        "await p.page.setContent('<div role=dialog aria-label=Apply>' +"
        "['Router','Steward'].map((role,i)=>'<fieldset><legend>'+role+'</legend>'"
        "+'<label>Provider<select><option>'+ (i?'claude':'codex')+'</option></select></label>'"
        "+'<label>Account<select><option>'+ (i?'one':'two')+'</option></select></label></fieldset>').join('')"
        "+'<button>Apply</button></div>');"
        "const dialog=p.page.getByRole('dialog',{name:'Apply'});let applied=0;"
        "const preflight=async()=>{await p.preflightResidentRoleAccounts(dialog,{provider:'codex',account:'two'});return true;};"
        "await assert.rejects(p.action('apply-template',async()=>{applied++;},{preflight,ready:async()=>true}),"
        "{code:'tau.resident_role_account_mismatch'});assert.equal(applied,0);"
        "await dialog.getByRole('group',{name:'Steward'}).evaluate(e=>{"
        "e.querySelectorAll('option')[0].value='codex';e.querySelectorAll('option')[1].value='two';});"
        "await p.action('apply-template',async()=>{applied++;},{preflight,ready:async()=>true});"
        "assert.equal(applied,1);"
    ))
    assert result.returncode == 0, result.stderr


def test_region_wait_follows_replaced_dom_and_requires_settled_attribute(tmp_path, portal):
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert=require('node:assert/strict');"
        "await p.page.setContent('<section role=region aria-label=Settings aria-busy=true>Loading</section>');"
        "await p.page.evaluate(()=>{window.original=document.querySelector('section');"
        "setTimeout(()=>{const next=original.cloneNode(true);original.replaceWith(next);"
        "setTimeout(()=>{next.setAttribute('aria-busy','false');next.textContent='Loaded model';},100);},100);});"
        "const region=p.page.getByRole('region',{name:'Settings',exact:true});"
        "const state=await p.waitForRegionReady(region,{timeoutMs:2000,intervalMs:5});"
        "assert.equal(state.busy,'false');"
        "assert.equal(await region.innerText(),'Loaded model');"
        "assert.equal(await p.page.evaluate(()=>original.getAttribute('aria-busy')),'true');"
        "assert.equal(await p.page.evaluate(()=>original.isConnected),false);"
        "await region.evaluate(e=>e.removeAttribute('aria-busy'));"
        "await assert.rejects(p.waitForRegionReady(region,{timeoutMs:30,intervalMs:1}));"
    ))
    assert result.returncode == 0, result.stderr


def test_trigger_path_wait_observes_original_path_after_input_completion(tmp_path, portal):
    """输入完成不能代替之后才完成的 Trigger Path；轮询原 ID，不重新触发。"""
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert=require('node:assert/strict');"
        "const early=await p.triggerPath('lineage_fixture','path_delayed_terminal');"
        "assert.equal(early.path.status,'running');"
        "await p.waitForInput('resident_fixture','msg_fixture',{intervalMs:1});"
        "const terminal=await p.waitForTriggerPath('lineage_fixture','path_delayed_terminal',"
        "{intervalMs:1,timeoutMs:1000});"
        "assert.equal(terminal.path.status,'completed');"
        "assert.equal(early.path.status,'running','original early observation is unchanged');"
    ))
    assert result.returncode == 0, result.stderr
    assert len(_Portal.trigger_requests) == 3
    assert all(r == {'lineage_id': 'lineage_fixture', 'trigger_path_id': 'path_delayed_terminal'}
               for r in _Portal.trigger_requests)
    assert {r['instruction'] for r in _Portal.requests} == {'GetTriggerPath', 'GetInputState'}


def test_terminal_wait_retains_transient_reads_and_original_deadline(tmp_path, portal):
    _Portal.read_failures = {'GetInputState':[503], 'GetTriggerPath':[502]}
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert=require('node:assert/strict');"
        "const post=p.context.request.post.bind(p.context.request);let disconnected=false;"
        "p.context.request.post=(url,options)=>{if(!disconnected&&options.data.instruction==='GetInputState'){"
        "disconnected=true;return Promise.reject(new Error('connect ECONNREFUSED'));}return post(url,options);};"
        "const done=await p.waitForInput('resident_fixture','msg_fixture',{timeoutMs:2000,intervalMs:5});"
        "assert.equal(done.state,'completed');"
        "const path=await p.waitForTriggerPath('lineage_fixture','path_delayed_terminal',{timeoutMs:2000,intervalMs:5});"
        "assert.equal(path.path.status,'completed');"
        "await assert.rejects(p.waitForTriggerPath('lineage_fixture','path_mismatch',{timeoutMs:1000,intervalMs:1}),/different or missing/);"
        "let writes=0;p.context.request.post=()=>{writes++;return Promise.reject(new Error('connect ECONNREFUSED'));};"
        "await assert.rejects(p.instruction('DeliverMessage',{}, {key:'original'}));assert.equal(writes,1);"
        "const start=Date.now();await assert.rejects(p.waitForInput('resident_fixture','msg_timeout',"
        "{timeoutMs:80,intervalMs:5}),{code:'tau.terminal_timeout'});assert.ok(Date.now()-start<500);"
        "let forbidden=0;p.context.request.post=async()=>{forbidden++;return {ok:()=>false,status:()=>403,"
        "json:async()=>({error:{code:'authorization.denied'}})};};"
        "await assert.rejects(p.waitForInput('resident_fixture','msg_forbidden',{timeoutMs:1000,intervalMs:1}),"
        "{status:403});assert.equal(forbidden,1);"
    ))
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text().splitlines()]
    attempts = [row for row in rows if row['kind'] == 'request_finished']
    assert any(row.get('error', {}).get('network_code') == 'ECONNREFUSED' for row in attempts)
    assert {502, 503} <= {row['http_status'] for row in attempts if row['http_status']}
    waits = [row for row in rows if row['kind'] == 'terminal_wait_finished']
    assert [row['status'] for row in waits] == ['completed', 'completed', 'failed', 'failed', 'failed']
    assert waits[0]['transient_errors'] == 2
    assert waits[1]['transient_errors'] == 1
    assert waits[3]['duration_ms'] >= 80
    assert all(row['timeout_ms'] <= 2000 for row in rows
               if row['kind'] == 'request_started' and row['tool'] in {'GetInputState','GetTriggerPath'})


def test_trigger_path_read_keeps_both_identities_and_pagination_without_retriggering(tmp_path, portal):
    """触发记录辅助读取核对原身份、保留分页，并记录实际只读调用而不重新触发业务。"""
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert = require('node:assert/strict');"
        " await assert.rejects(() => p.triggerPath(undefined, 'path_fixture'), TypeError);"
        " await assert.rejects(() => p.triggerPath('lineage_fixture', ''), TypeError);"
        " const read = await p.triggerPath('lineage_fixture', 'path_fixture',"
        " {offset:0,limit:1,artifact_activation_key:'activation_fixture'});"
        " assert.equal(read.path.trigger_path_id, 'path_fixture');"
        " assert.equal(read.path.status, 'running');"
        " assert.deepEqual(read.steps, {items:[{step_id:'step_a'}],next_offset:1});"
        " assert.equal(read.executions.items[0].status, 'running');"
        " await assert.rejects(() => p.triggerPath('lineage_fixture', 'path_mismatch'),"
        " /different or missing path identity/);"
    ))
    assert result.returncode == 0, result.stderr
    assert _Portal.trigger_requests == [
        {'lineage_id': 'lineage_fixture', 'trigger_path_id': 'path_fixture', 'offset': 0,
         'limit': 1, 'artifact_activation_key': 'activation_fixture'},
        {'lineage_id': 'lineage_fixture', 'trigger_path_id': 'path_mismatch'},
    ]
    assert all(r['instruction'] == 'GetTriggerPath' for r in _Portal.requests)
    text = (tmp_path / 'evidence/tau-helper-calls.jsonl').read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    starts = {r['request_id'] for r in rows if r['kind'] == 'request_started'}
    ends = {r['request_id'] for r in rows if r['kind'] == 'request_finished'}
    assert starts == ends == {r['request_id'] for r in _Portal.requests}
    assert len(starts) == 2
    assert all(value not in text for value in ('lineage_fixture', 'path_fixture', 'activation_fixture'))


def test_action_callback_uses_the_observed_tab_and_retains_failed_action(tmp_path, portal):
    """跨标签页动作回调收到被观察的页面，原始请求归属与失败证据保持分离。"""
    result = _open(tmp_path, portal, 'test-actor', body=(
        "const assert = require('node:assert/strict');"
        " const other = await p.context.newPage();"
        " await p.action('tab-b', async target => {"
        " assert.strictEqual(target, other);"
        f" await target.goto({json.dumps(portal + '/page-b')});"
        " assert.match(await target.locator('body').innerText(), /test-actor/);"
        " }, {page:other});"
        " assert.equal(p.page.url(), 'about:blank');"
        " await p.action('tab-a', async target => {"
        " assert.strictEqual(target, p.page);"
        f" await target.goto({json.dumps(portal + '/page-a')});"
        " assert.match(await target.locator('body').innerText(), /test-actor/);"
        " });"
        " await assert.rejects(p.action('tab-b-failed', async target => {"
        " assert.strictEqual(target, other); throw new Error('private-helper-error');"
        " }, {page:other}), /private-helper-error/);"
    ))
    assert result.returncode == 0, result.stderr
    text = (tmp_path / 'evidence/tau-browser-observations.jsonl').read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    actions = {r['name']: r for r in rows if r['kind'] == 'action_finished'}
    a, b, failed = (actions[name] for name in ('tab-a', 'tab-b', 'tab-b-failed'))
    assert a['page_id'] != b['page_id'] == failed['page_id']
    assert a['status'] == b['status'] == 'completed'
    assert failed['status'] == 'failed' and failed['request_ids'] == []
    requests = {r['request_id']: r for r in rows if r['kind'] == 'request_started'}
    for action in (a, b):
        assert action['request_ids']
        assert all(requests[rid]['page_id'] == action['page_id'] for rid in action['request_ids'])
    assert not set(a['request_ids']).intersection(b['request_ids'])
    assert 'private-helper-error' not in text


@pytest.mark.parametrize("scenario", ["summary", "reloaded_detail", "completed_only", "other_page", "other_page_closed_default", "tool_summary", "tool_detail", "completed_tool"])
def test_the_bootstrap_waits_for_a_running_tool_in_the_live_chat_card(tmp_path, portal, scenario):
    """TAU 共享启动器等到 Chat 实时活动摘要出现正在运行的工具

    portal.waitForRunningActivity 在指定 Chat 观察工具运行摘要或展开后的 running 工具条目；覆盖文档重载后重新展开、同页其他 Chat 隔离与 completed 条目不触发 Stop。

    :module: operations.test-workbench
    :aspects: behavior
    :design: decision_c953eab654cd
    """
    body = (
        "await p.page.setContent('<article data-message-key=\"__runtime__\"><details><summary>Codex 活动</summary></details></article>');"
        " await p.page.evaluate(() => setTimeout(() => { document.querySelector('summary').textContent ="
        " 'Codex 活动 · Command started /bin/bash -lc sleep 180'; }, 300));"
        " const running = await p.waitForRunningActivity({ timeoutMs: 10000 });"
        " console.log(JSON.stringify({ text: running.text, seen: Boolean(running.seen_at) }));"
    )
    expected = {"text": "Codex 活动 · Command started /bin/bash -lc sleep 180", "seen": True}
    if scenario == "tool_summary":
        body = body.replace("Command started /bin/bash -lc sleep 180", "Tool: clock.sleep")
        expected["text"] = "Codex 活动 · Tool: clock.sleep"
    if scenario not in {"summary", "tool_summary"}:
        # The sidebar's other Chat must not satisfy this Chat's Stop prerequisite.
        other = '<aside><article data-message-key="__runtime__"><details><summary>Command started WRONG CHAT</summary></details></article></aside>'
        card = '<section id="target"><article data-message-key="__runtime__"><details><summary>Agent 活动 · Execution service started</summary>{}</details></article></section>'
        completed = '<div class="runtimeDetailItem"><div class="runtimeDetailKind">Command started</div><div class="runtimeDetailText">OLD TOOL<div class="runtimeDetailMeta">completed</div></div></div>'
        running = '<div class="runtimeDetailItem"><div class="runtimeDetailKind">Command started</div><div class="runtimeDetailText">TARGET TOOL<div class="runtimeDetailMeta">running · now</div></div></div>'
        if scenario in {"tool_detail", "completed_tool"}:
            completed = completed.replace("Command started", "Tool: clock.sleep")
            running = running.replace("Command started", "Tool: clock.sleep")
        body = f"await p.page.setContent({json.dumps(other + card.format(completed))});"
        if scenario in {"reloaded_detail", "tool_detail"}:
            body += (
                f"await p.page.route('**/reloaded-chat', route => route.fulfill({{contentType:'text/html',body:{json.dumps(other + card.format(completed + running))}}}));"
                " const reload = (async () => {"
                " await p.page.locator('#target details[open]').waitFor({timeout:5000});"
                f" await p.page.goto({json.dumps(portal + '/reloaded-chat')}); }})();"
                " const [result] = await Promise.all([p.waitForRunningActivity({scope:p.page.locator('#target'),timeoutMs:10000}),reload]);"
                " console.log(JSON.stringify({target:result.text.includes('TARGET TOOL'),wrong:result.text.includes('WRONG'),old:result.text.includes('OLD'),seen:result.seen_at_ms>0}));"
            )
            expected = {"target": True, "wrong": False, "old": False, "seen": True}
        elif scenario.startswith("other_page"):
            body += (
                " const targetPage = await p.context.newPage();"
                f" await targetPage.setContent({json.dumps(card.format(completed + running))});"
                + (" await p.page.close();" if scenario == "other_page_closed_default" else "") +
                " const result = await p.waitForRunningActivity({scope:targetPage.locator('#target'),timeoutMs:3000});"
                " console.log(JSON.stringify({target:result.text.includes('TARGET TOOL'),old:result.text.includes('OLD'),seen:result.seen_at_ms>0}));"
            )
            expected = {"target": True, "old": False, "seen": True}
        else:
            body += (
                " let rejected=false; try { await p.waitForRunningActivity({scope:p.page.locator('#target'),timeoutMs:800}); }"
                " catch(error) { rejected=error.message.includes('No visible running'); }"
                " console.log(JSON.stringify({rejected}));"
            )
            expected = {"rejected": True}
    result = _open(tmp_path, portal, "test-actor", body=body)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == expected

    activity_log = tmp_path / 'evidence' / 'tau-running-activity.jsonl'
    if scenario in {'summary', 'tool_summary', 'reloaded_detail', 'tool_detail', 'completed_only',
                    'completed_tool', 'other_page', 'other_page_closed_default'}:
        rows = [json.loads(line) for line in activity_log.read_text().splitlines()]
        assert rows[0]['phase'] == 'started'
        assert rows[-1]['phase'] == ('timeout' if scenario in {'completed_only', 'completed_tool'} else 'found')
        assert len({row['wait_id'] for row in rows}) == 1
        samples = [row for row in rows if row['phase'] == 'sample']
        assert samples and all('runtime_candidates' in row for row in samples)
        snapshots = [(row['scope_count'], row['runtime_candidates']) for row in samples]
        assert all(left != right for left, right in zip(snapshots, snapshots[1:]))
        assert all(row['elapsed_ms'] >= 0 for row in rows)


def test_closing_one_browser_client_preserves_the_other_clients_page(tmp_path, portal):
    options = json.dumps({'evidenceDir': str(tmp_path / 'evidence'),
                          'storageState': str(tmp_path / 'state.json'), 'origin': portal})
    result = _open(tmp_path, portal, 'test-actor', body=(
        "await p.page.setContent('<p>原回复</p>');"
        f"const other = await openPortal({options});"
        "await other.close();"
        "const target = p.page.getByText('原回复', {exact:true});"
        "if (!await target.isVisible()) throw Error('original reply unavailable');"
    ))
    assert result.returncode == 0, result.stderr
    evidence = tmp_path / 'evidence'
    assert json.loads((evidence / 'tau-browser-close.json').read_text())['host_stopped'] is True
    assert json.loads((evidence / 'tau-browser-lease.json').read_text())['state'] == 'closed'


def test_a_restarted_helper_reconnects_to_the_same_browser(tmp_path, portal):
    """TAU 辅助脚本重启后重新连接同一个浏览器，用例始终只有一个浏览器进程

    浏览器运行在启动器宿主进程中；未关闭就退出的辅助脚本再次 openPortal 时 reused=true 且宿主相同，close 后宿主退出、临时 profile 删除。

    :module: spec.design-governance
    :design: decision_c953eab654cd
    """
    # The first helper exits without closing (as a crashed helper would).
    crashed = _open(tmp_path, portal, "test-actor", body="process.exit(0);")
    assert crashed.returncode == 0, crashed.stderr
    first = json.loads((tmp_path / "evidence/tau-browser-launch.json").read_text())
    host = json.loads((tmp_path / "evidence/tau-browser-host.json").read_text())
    assert first["reused"] is False and host["state"] == "running" and host["host_pid"] == first["host_pid"]

    again = _open(tmp_path, portal, "test-actor")

    assert again.returncode == 0, again.stderr
    second = json.loads((tmp_path / "evidence/tau-browser-launch.json").read_text())
    closed = json.loads((tmp_path / "evidence/tau-browser-close.json").read_text())
    assert second["reused"] is True and second["host_pid"] == first["host_pid"]
    assert closed["ok"] is True and closed["host_pid"] == first["host_pid"]
    assert json.loads((tmp_path / "evidence/tau-browser-host.json").read_text())["state"] == "closed"
    assert not Path(host["profile_root"]).exists()
