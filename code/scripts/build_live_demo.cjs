// The opaque Live frame has no network. Bundle the registered page module for inlining.
const fs = require('node:fs');
const {createHash} = require('node:crypto');
const path = require('node:path');
const esbuild = require('esbuild');

const root = path.resolve(__dirname, '..');
const feature = 'management_portal/features/test_framework';
const entry = feature + '/static/test_demo_components_page.mjs';
const output = path.join(root, feature, 'live_demo_bundle.js');

// The web entry shares its source with Live, but keeps shared singletons and
// dynamic features external. Ship the result for installations without Node.
async function buildChat(liveInputs) {
  const portal = 'management_portal/';
  const entry = portal + 'static/portal_chat_workspace.mjs';
  const result = await esbuild.build({
    absWorkingDir: root, entryPoints: [entry], bundle: true, write: false, metafile: true,
    format: 'esm', minify: true, target: 'es2022', legalComments: 'inline',
    plugins: [{
      name: 'chat-private-modules',
      setup(build) {
        build.onResolve({filter: /.*/}, args => {
          if (args.kind === 'entry-point') return;
          if (args.kind === 'import-statement' && /^\.\/chat_workspace_\w+\.mjs$/.test(args.path)) return;
          return {path: args.path, external: true};
        });
      },
    }],
  });
  const inputs = {};
  for (const name of Object.keys(result.metafile.inputs).sort()) {
    if (!name.startsWith(portal) || !liveInputs[name]) throw new Error('Unknown Chat input: ' + name);
    inputs[name.slice(portal.length)] = 'sha256-' + liveInputs[name];
  }
  const deps = Object.values(result.metafile.outputs)[0].imports;
  const paths = kind => [...new Set(deps.filter(dep => dep.kind === kind).map(dep => dep.path))];
  const header = {inputs, edges: {imports: paths('import-statement'), dynamic: paths('dynamic-import')}};
  const bytes = Buffer.concat([Buffer.from('// Chat ' + JSON.stringify(header) + '\n'), result.outputFiles[0].contents]);
  const target = path.join(root, portal, 'web/chat_workspace_bundle.mjs');
  if (process.argv.includes('--check')) {
    if (!fs.readFileSync(target).equals(bytes)) throw new Error('Rebuild the Chat bundle');
  } else fs.writeFileSync(target, bytes);
}

async function build() {
  const result = await esbuild.build({
    absWorkingDir: root, entryPoints: [entry], bundle: true, write: false, metafile: true,
    format: 'iife', minify: true, target: 'es2022', legalComments: 'inline',
    plugins: [{
      name: 'portal-static',
      setup(build) {
        build.onResolve({filter: /^(?:\.\/|\/static\/)/}, args => {
          const name = args.path.replace(/^(?:\.\/|\/static\/)/, '');
          // The guard installs state and the per-instance resource routes before the entry.
          if (['portal_state.js', 'portal_resource_routes.js'].includes(name)) {
            return {path: name, namespace: 'frame-bootstrap'};
          }
          const file = [args.resolveDir, path.join(root, 'management_portal/static')]
            .map(dir => path.join(dir, name)).find(file => fs.existsSync(file));
          if (file) return {path: file};
        });
        build.onLoad({filter: /.*/, namespace: 'frame-bootstrap'}, () => ({contents: ''}));
      },
    }],
  });
  const sources = Object.keys(result.metafile.inputs).filter(name => !name.startsWith('frame-bootstrap:'));
  sources.push('scripts/build_live_demo.cjs', 'package.json');
  const inputs = Object.fromEntries(sources.sort().map(name => [
    name, createHash('sha256').update(fs.readFileSync(path.join(root, name))).digest('hex'),
  ]));
  const bytes = Buffer.concat([Buffer.from('// Live inputs ' + JSON.stringify(inputs) + '\n'), result.outputFiles[0].contents]);
  await buildChat(inputs);
  if (process.argv.includes('--check')) {
    if (!fs.readFileSync(output).equals(bytes)) throw new Error('Rebuild the Live demo bundle');
  } else fs.writeFileSync(output, bytes);
}
build().catch(error => { console.error(error); process.exitCode = 1; });
