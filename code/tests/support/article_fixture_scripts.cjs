// The Article fixtures exercise editor behavior across reloads. Keep each
// classic script and its execution order, without a routed HTTP request per file.
const fs = require('node:fs');
const { staticPath } = require('./frontend_fixture_paths.cjs');

function articleFixtureScripts(files) {
  return files.map(file => {
    if (file.endsWith(".mjs")) return `<script type="module" src="/static/${file}"></script>`;
    const source = fs.readFileSync(staticPath(file), 'utf8').replace(/<\/script/gi, '<\\/script');
    return `<script>\n${source}\n//# sourceURL=/static/${file}\n</script>`;
  }).join('\n');
}

module.exports = { articleFixtureScripts };
