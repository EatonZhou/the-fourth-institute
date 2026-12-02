export function sourceAnchors(text) {
  const result = { modules: {}, protocols: {}, directions: {} };
  let section, listIndent;
  String(text).split('\n').forEach((line, index) => {
    const key = line.match(/^([\w.-]+):(?:\s|$)/);
    if (key) {
      section = Object.hasOwn(result, key[1]) ? result[key[1]] : null;
      listIndent = undefined;
      return;
    }
    if (!section) return;
    const row = line.match(/^( *)-\s+(.*)$/);
    if (!row) return;
    listIndent ??= row[1].length;
    if (row[1].length !== listIndent) return;
    const id = row[2].match(/^id:\s*["']?([\w.-]+)["']?\s*(?:#.*)?$/);
    if (id) section[id[1]] = index + 1;
  });
  return result;
}
