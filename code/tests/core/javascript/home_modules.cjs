// Home is home.js and the part scripts index.html loads before it (home_*.js);
// each part declares its code inside its factory, and home.js creates the
// parts. Node-only cases that run a few of Home's declarations by themselves
// take them from whichever file declares them.
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const { babelParse } = require('./babel_parse.cjs');

const PORTAL = path.resolve(__dirname, '../../../management_portal');

// home.js and its part scripts, in the order index.html loads them.
function homeFiles(portal = PORTAL) {
  const template = portal === PORTAL ? 'web/templates/index.html' : 'index.html';
  const document = JSDOM.fragment(fs.readFileSync(path.join(portal, template), 'utf8'));
  return Array.from(document.querySelectorAll('script[src]'), script => script.getAttribute('src'))
    .filter(src => /^\/static\/home(?:_[a-z_]+)?\.js$/.test(src))
    .map(src => path.basename(src));
}

// The statements of a part's factory: the part's own declarations.
function factoryStatements(ast, file) {
  const iife = ast.program.body[0]?.expression?.callee;
  if (file === 'home.js') return iife.body.body;
  const factory = iife?.body?.body?.find(node => node.type === 'FunctionDeclaration' && node.id.name.startsWith('create'));
  if (!factory) throw new Error(`${file} declares no part factory`);
  return factory.body.body;
}

// Home's top-level statements: home.js's own and each part factory's, as
// { file, node, source } with `source` the statement's text. `portal` is the
// directory holding index.html and static/.
function homeStatements(portal = PORTAL) {
  return homeFiles(portal).flatMap(file => {
    const text = fs.readFileSync(path.join(portal, 'static', file), 'utf8');
    const ast = babelParse(text, file);
    const body = factoryStatements(ast, file);
    return body.map(node => ({ file, node, source: text.slice(node.start, node.end) }));
  });
}

module.exports = { homeFiles, homeStatements };
