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
    script = f"const PART = {json.dumps(str(STATIC / 'portal_permission_schemes_loading.js'))};" + r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const context = vm.createContext({clearTimeout});
context.window = context;
vm.runInContext(fs.readFileSync(PART, 'utf8'), context);
const calls = [];
const state = {schemes: []};
const answers = {GetPermissionSystem: {scheme: {scheme_id: 'first'}}, GetPermissionScheme: {scheme_id:'first', rules:{}}, ListPermissionSchemes: {schemes: []}};
const loading = context.PortalPermissionSchemesLoading.createLoading({
  clone: value => structuredClone(value), dirty: () => false, freshInstanceState: () => ({}),
  mountState: {compileSerial: 0}, nodeTitles: {},
  render: () => calls.push('render'), run: async name => { calls.push(name); return answers[name]; },
  scheduleCompile: () => {}, setNotice: (...args) => calls.push(['notice', ...args]), state, t: text => text,
  tx: (strings, ...values) => strings.reduce((text, part, index) => text + part + (values[index] ?? ''), ''),
});
(async () => {
  await loading.load();
  answers.GetPermissionSystem = {scheme: {scheme_id: 'second'}};
  await loading.refreshSystem();
  assert.equal(state.system.scheme.scheme_id, 'second');
  assert.deepEqual(calls.filter(call => Array.isArray(call)), []);
  assert.deepEqual(calls.filter(call => call !== 'render'), ['GetPermissionSystem', 'ListPermissionSchemes', 'GetPermissionScheme', 'GetPermissionSystem']);
})().catch(error => { console.error(error); process.exit(1); });
'''
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
