"""权限方案页读取当前方案。

:module: security.identity-access
:design: decision_b820faf42218
:importance: P2
"""
import json
from pathlib import Path
import subprocess

STATIC = Path(__file__).resolve().parents[2] / "management_portal" / "static"


def test_scheme_page_loads_without_a_system_change_callback():
    """读取与刷新均使用服务端返回的当前方案。"""
    script = f"const PART = {json.dumps(str(STATIC / 'portal_permission_schemes_loading.mjs'))};" + r'''
const assert = require('node:assert/strict');
const {pathToFileURL} = require('node:url');
globalThis.window = globalThis;
const calls = [];
const state = {schemes: []};
const answers = {
  GetPermissionSystem: {enabled: false, scheme: {scheme_id: 'first'}},
  GetPermissionScheme: {scheme_id:'first', active: true, rules:{}},
  ListPermissionSchemes: {schemes: [{scheme_id: 'first', active: true}, {scheme_id: 'second', active: false}]},
};
const creating = import(pathToFileURL(PART).href).then(({default: part}) => part.createLoading({
  clone: value => structuredClone(value), dirty: () => false, freshInstanceState: () => ({}),
  mountState: {compileSerial: 0}, nodeTitles: {},
  render: () => calls.push('render'), run: async name => { calls.push(name); return answers[name]; },
  scheduleCompile: () => {}, setNotice: (...args) => calls.push(['notice', ...args]), state, t: text => text,
  tx: (strings, ...values) => strings.reduce((text, part, index) => text + part + (values[index] ?? ''), ''),
}));
(async () => {
  const loading = await creating;
  await loading.load();
  assert.equal(state.system.enabled, false);
  assert.equal(state.current.active, true);
  state.draft.title = 'unsaved';
  answers.GetPermissionSystem = {enabled: true, scheme: {scheme_id: 'second'}};
  await loading.refreshSystem();
  assert.equal(state.system.scheme.scheme_id, 'second');
  assert.equal(state.system.enabled, true);
  assert.deepEqual(state.schemes.map(item => item.active), [false, true]);
  assert.equal(state.current.active, false);
  assert.equal(state.draft.title, 'unsaved');
  assert.deepEqual(calls.filter(call => Array.isArray(call)), []);
  assert.deepEqual(calls.filter(call => call !== 'render'), ['GetPermissionSystem', 'ListPermissionSchemes', 'GetPermissionScheme', 'GetPermissionSystem']);
})().catch(error => { console.error(error); process.exit(1); });
'''
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
