"use strict";

// Treat JSON lines as a table only when each record is an object. Keep original
// line numbers and the source so a mixed or malformed stream is still readable.
function records(text) {
  // Keep the optional syntax-highlighted source within the normal text budget.
  const raw = text.slice(0, 2 * 1024 * 1024).split("\n", MAX_ROWS).join("\n");
  const rawLimited = raw.length < text.length;
  const plain = {raw, rawLimited, plain:true};
  const columns = new Set(), objects = [], lineNumbers = [];
  let limited = false;
  let chars = 0;
  const lines = text.replace(/^\uFEFF/, "").split("\n", MAX_ROWS * 2 + 1);
  for (const [i, line] of lines.entries()) {
    chars += line.length;
    if (i === MAX_ROWS * 2 || chars > MAX_CHARS) { limited = true; break; }
    if (!line.trim()) continue;
    let value;
    try {
      value = JSON.parse(line, (_key, item, context) =>
        typeof item === "number" && Number.isInteger(item) && !Number.isSafeInteger(item)
          ? (context?.source ?? String(item)) : item);
    } catch { return plain; }
    if (!value || typeof value !== "object" || Array.isArray(value)) return plain;
    const keys = Object.keys(value);
    for (const key of keys) {
      if (columns.has(key)) continue;
      if (columns.size >= MAX_COLS || (columns.size + 1) * (objects.length + 1) > MAX_CELLS) {
        limited = true;
        break;
      }
      columns.add(key);
    }
    if (objects.length >= MAX_ROWS || columns.size * (objects.length + 1) > MAX_CELLS) {
      limited = true;
      break;
    }
    objects.push(value);
    lineNumbers.push(i + 1);
  }
  if (!columns.size) return plain;
  const names = [...columns];
  const rows = objects.map(obj => names.map(key => {
    if (!Object.hasOwn(obj, key)) return "";
    const value = obj[key];
    return typeof value === "string" ? value : JSON.stringify(value);
  }));
  return {rows, cols: names.length, columns: names, lineNumbers, limited, raw, rawLimited};
}

// Read just the central directory. File entries are never extracted or opened.
async function archive(url) {
  const tail = await readBytes(url, "bytes=-65557");
  const view = new DataView(tail.buffer);
  let end = tail.length - 22;
  while (end >= 0 && (view.getUint32(end, true) !== 0x06054b50
    || end + 22 + view.getUint16(end + 20, true) !== tail.length)) end--;
  if (end < 0 || view.getUint32(end + 4, true)) throw Error("invalid");
  const count = view.getUint16(end + 10, true);
  const length = view.getUint32(end + 12, true), offset = view.getUint32(end + 16, true);
  if (length > MAX_BYTES || offset === 0xffffffff || count === 65535) throw Error("size");
  let directory;
  if (end >= length) directory = tail.subarray(end - length, end);
  else {
    directory = await readBytes(url, "bytes=" + offset + "-" + (offset + length - 1));
    if (directory.length !== length) directory = directory.subarray(offset, offset + length);
  }
  const index = new DataView(directory.buffer, directory.byteOffset, directory.byteLength);
  const rows = [];
  let pos = 0, chars = 0;
  for (let i = 0; i < count; i++) {
    if (index.getUint32(pos, true) !== 0x02014b50) throw Error("invalid");
    const packed = index.getUint32(pos + 20, true), size = index.getUint32(pos + 24, true);
    const n = index.getUint16(pos + 28, true), start = pos + 46;
    pos = start + n + index.getUint16(pos + 30, true) + index.getUint16(pos + 32, true);
    if (pos > directory.length || size === 0xffffffff || packed === 0xffffffff) throw Error("invalid");
    const name = decode(directory.subarray(start, start + n));
    chars += name.length;
    if (chars > MAX_CHARS || rows.length >= MAX_ROWS) return {rows, limited:true, archive:true};
    rows.push([name, String(size), String(packed)]);
  }
  return {rows, archive:true};
}
