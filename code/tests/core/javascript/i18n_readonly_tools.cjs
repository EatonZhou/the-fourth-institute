const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const test = require("node:test");

test("localization tools report findings without editing authored inputs", t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "portal-i18n-tools-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const code = path.resolve(__dirname, "../../..");
  const scripts = path.join(root, "scripts");
  const dir = path.join(root, "management_portal/static");
  fs.mkdirSync(scripts);
  fs.mkdirSync(dir, { recursive: true });
  fs.mkdirSync(path.join(root, "management_portal/features"));
  for (const name of ["input_files", "audit", "sources"]) {
    const file = "portal_i18n_" + name + ".cjs";
    fs.copyFileSync(path.join(code, "scripts", file), path.join(scripts, file));
  }
  const html = '<main>Paper</main><script>button.id = window.PortalI18n.t("resource-id");</script>';
  const js = 'button.textContent = "Save draft";';
  fs.writeFileSync(path.join(dir, "page.html"), html);
  fs.writeFileSync(path.join(dir, "view.js"), js);
  // Generated dictionaries are not authored UI. Broken disposable outputs
  // must neither contribute source records nor become audit parse failures.
  fs.mkdirSync(path.join(dir, "translations"));
  fs.writeFileSync(path.join(dir, "translations", "core.en.fixture.js"), "const =");
  fs.writeFileSync(path.join(dir, "portal_translation_manifest.js"), "const =");
  function run(name, ...args) {
    return spawnSync(process.execPath, [path.join(scripts, "portal_i18n_" + name + ".cjs"), ...args], {
      cwd: root, encoding: "utf8", env: { ...process.env, NODE_PATH: path.join(code, "node_modules") }
    });
  }
  for (const args of [[], ["--check"]]) {
    const result = run("audit", ...args);
    assert.equal(result.status, 1, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout).findings, [{file: "management_portal/static/page.html", count: 1}]);
  }
  const inventory = run("sources");
  assert.equal(inventory.status, 0, inventory.stderr);
  assert.ok(JSON.parse(inventory.stdout).records.includes("Save draft"));
  const existing = path.join(dir, "translations.json");
  fs.writeFileSync(existing, '{"user":"existing"}');
  assert.notEqual(run("sources", "--output=" + existing).status, 0);
  assert.equal(fs.readFileSync(existing, "utf8"), '{"user":"existing"}');
  const report = path.join(root, "report.json");
  assert.equal(run("sources", "--output=" + report).status, 0);
  assert.deepEqual(JSON.parse(fs.readFileSync(report)), JSON.parse(inventory.stdout));
  assert.equal(run("sources", "--apply").status, 2);
  assert.equal(run("audit", "--annotate").status, 2);
  assert.equal(fs.readFileSync(path.join(dir, "page.html"), "utf8"), html);
  assert.equal(fs.readFileSync(path.join(dir, "view.js"), "utf8"), js);
  fs.writeFileSync(path.join(dir, "bad.js"), "const =");
  const invalid = run("audit");
  assert.equal(invalid.status, 1, invalid.stderr);
  assert.equal(JSON.parse(invalid.stdout).parseErrors[0].file, "management_portal/static/bad.js");
});
