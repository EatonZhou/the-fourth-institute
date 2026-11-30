const fs = require("fs");
const path = require("path");
const babelParser = require("@babel/parser");
const traverse = require("@babel/traverse").default;
const babelParse = (source, filename) => babelParser.parse(source, {
  sourceType: "unambiguous", sourceFilename: filename, allowReturnOutsideFunction: true,
  plugins: ["jsx", "typescript", "decorators-legacy"],
});
const root = path.resolve(__dirname, "..");
const uiWords = new Set("Resource Project Future Paper Workbenches Save Cancel Close Copy Delete Edit Refresh Menu Settings Appearance System Full Reduced Continue Password Username Login Name Status Search Title Type Loading Content Description Send Stop Resume Pause Tools Queue Back Default Device Repo Article Experiment Skill Knowledge Backup Create Open Apply Reset Terminal Select Clear Upload Download Done Enabled Disabled Off On User Users None All Run Draft Publish Help Test Home Preview Auto Light Dark Fire Forest Sci-Fi Decision Idea Information Insight Issue Review Thinking Workspace Untitled Summary Actions Details Unread Read Yes No".split(" "));
if (process.argv.slice(2).some(option => option !== "--check")) {
  console.error("Usage: node portal_i18n_audit.cjs [--check]");
  process.exit(2);
}
const files = require("./portal_i18n_input_files.cjs")(root);
const findings = [];
const parseErrors = [];

function machineDestination(p) {
  const parent = p.parentPath.node;
  const target = parent.type === "AssignmentExpression" ? parent.left : parent.type === "ObjectProperty" ? parent.key : null;
  const name = target?.type === "MemberExpression" ? target.property.name : target?.name || target?.value;
  if (/^(className|class|id|href|src|role)$/.test(name || "")) return true;
  if (target?.object?.property?.name === "style") return true;
  if (target?.object?.property?.name === "dataset" && !/label|title|tooltip/i.test(name || "")) return true;
  if (parent.type === "CallExpression" && parent.callee.property?.name === "setAttribute") {
    const attr = parent.arguments[0]?.value || "";
    return /^(class|id|href|src|role|name|type)$/.test(attr) || /^data-/.test(attr) && attr !== "data-portal-tooltip";
  }
  return false;
}
function audit(source, filename) {
  const ast = babelParse(source, filename + ".js", true);
  let count = 0;
  traverse(ast, { CallExpression(p) {
    const callee = p.node.callee;
    if (callee.type !== "MemberExpression" || callee.property.name !== "t" || callee.object.type !== "MemberExpression" || callee.object.property.name !== "PortalI18n") return;
    const arg = p.node.arguments[0];
    if (arg?.type !== "StringLiteral") return;
    const value = arg.value.trim();
    const machine = /^[A-Za-z][A-Za-z0-9_.:/-]*$/.test(value) && !uiWords.has(value);
    const call = p.parentPath.isCallExpression() && /^(includes|has|get|set|delete|startsWith|endsWith|match|replace|querySelector|querySelectorAll|closest|getAttribute|createElement|addEventListener|removeEventListener)$/.test(p.parentPath.node.callee.property?.name || "");
    if (machine || call || machineDestination(p)) count++;
  }, TaggedTemplateExpression(p) {
    if (p.node.tag?.property?.name !== "text" || p.node.tag.object?.property?.name !== "PortalI18n" || !machineDestination(p)) return;
    count++;
  }});
  return count;
}
for (const file of files) {
  const source = fs.readFileSync(file, "utf8");
  let count = 0;
  try {
    if (/\.m?js$/.test(file)) count = audit(source, file);
    else for (const [, open, js] of source.matchAll(/(<script\b[^>]*>)([\s\S]*?)<\/script>/gi)) {
      if (!/\bsrc=|application\/(?:json|ld\+json)/i.test(open) && js.trim()) count += audit(js, file);
    }
  } catch (error) {
    if (error.code !== "BABEL_PARSER_SYNTAX_ERROR") throw error;
    parseErrors.push({ file: path.relative(root, file), message: error.message });
    continue;
  }
  if (count) findings.push({ file: path.relative(root, file), count });
}
console.log(JSON.stringify({files: files.length, findings, parseErrors}));
if (findings.length || parseErrors.length) process.exitCode = 1;
