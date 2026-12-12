// Compile only private static imports. Shared services and lazy entries must
// retain their original URL, module identity and first-use behaviour.
const fs = require('node:fs');
const {createHash} = require('node:crypto');
const path = require('node:path');
const esbuild = require('esbuild');

const root = path.resolve(__dirname, '../management_portal');
const entries = {
  chat_workspace: 'portal_chat_workspace',
  portal_workbench: 'portal_workbench',
  portal_workspace_surface: 'portal_workspace_surface',
  lineage_workbench: 'lineage_workbench',
};

async function compile(group, name) {
  const entry = 'static/' + name + '.mjs';
  const inputs = new Map();
  const internal = new RegExp('^\\./' + group + '_\\w+\\.mjs$');
  const result = await esbuild.build({
    absWorkingDir: root, entryPoints: [entry], bundle: true, write: false, metafile: true,
    format: 'esm', minify: true, target: 'es2022', legalComments: 'inline',
    plugins: [{
      name: 'portal-private-modules',
      setup(build) {
        build.onResolve({filter: /.*/}, args => {
          if (args.kind === 'entry-point') return;
          // The HATG panel also imports this controller.
          if (args.kind === 'import-statement' && internal.test(args.path)
              && args.path !== './lineage_workbench_controller.mjs') return;
          return {path: args.path, external: true};
        });
        build.onLoad({filter: /\.mjs$/}, args => {
          const key = path.relative(root, args.path).split(path.sep).join('/');
          if (!/^static\/\w+\.mjs$/.test(key)) throw new Error('Unexpected input ' + key);
          const contents = fs.readFileSync(args.path);
          inputs.set(key, 'sha256-' + createHash('sha256').update(contents).digest('hex'));
          return {contents, loader: 'js', resolveDir: path.dirname(args.path)};
        });
      },
    }],
  });
  const deps = Object.values(result.metafile.outputs)[0].imports;
  const paths = kind => [...new Set(deps.filter(dep => dep.kind === kind).map(dep => dep.path))];
  const header = {entry, inputs: Object.fromEntries([...inputs].sort()),
                  edges: {imports: paths('import-statement'), dynamic: paths('dynamic-import')}};
  const bytes = Buffer.concat([Buffer.from('// Portal ' + JSON.stringify(header) + '\n'), result.outputFiles[0].contents]);
  const target = path.join(root, 'web', group + '_bundle.mjs');
  if (process.argv.includes('--check')) {
    if (!fs.readFileSync(target).equals(bytes)) throw new Error('Rebuild ' + name + ' with node scripts/build_web_bundles.cjs');
  } else fs.writeFileSync(target, bytes);
}

async function build() {
  for (const [group, name] of Object.entries(entries)) await compile(group, name);
}
build().catch(error => { console.error(error); process.exitCode = 1; });
