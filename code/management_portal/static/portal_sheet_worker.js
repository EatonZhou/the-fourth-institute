"use strict";

// Bound the input, materialized cells and text transferred back to the UI separately.
const MAX_BYTES = 24 * 1024 * 1024;
const MAX_ROWS = 20000, MAX_COLS = 256, MAX_CELLS = 400000, MAX_CHARS = 8000000;
let book, sheets;

async function readBytes(url, range) {
  if (!url || new URL(url, self.location.href).origin !== self.location.origin) throw Error("read");
  const response = await fetch(url, { credentials: "same-origin", cache: "no-store", redirect: "error", headers: range ? { Range: range } : {} });
  if (!response.ok) throw Error("read");
  if (Number(response.headers.get("content-length")) > MAX_BYTES) throw Error("size");
  const reader = response.body.getReader();
  const parts = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BYTES) {
      await reader.cancel();
      throw Error("size");
    }
    parts.push(value);
  }
  return new Uint8Array(await new Blob(parts).arrayBuffer());
}

function decode(bytes) {
  if (bytes[0] === 255 && bytes[1] === 254) return new TextDecoder("utf-16le").decode(bytes);
  if (bytes[0] === 254 && bytes[1] === 255) return new TextDecoder("utf-16be").decode(bytes);
  try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
  catch { return new TextDecoder("gb18030").decode(bytes); }
}

// Count separators outside quoted fields in the first record.
function delimiter(text) {
  const counts = new Map([[",", 0], ["\t", 0], [";", 0], ["|", 0]]);
  let quoted = false;
  for (const char of text) {
    if (char === '"') quoted = !quoted;
    if (quoted) continue;
    if (char === "\r" || char === "\n") break;
    if (counts.has(char)) counts.set(char, counts.get(char) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1])[0][0];
}

function delimited(input, format) {
  let text = input.replace(/^\uFEFF/, "");
  const hint = /^sep=(.)\r?\n/i.exec(text);
  if (hint) text = text.slice(hint[0].length);
  const sep = hint?.[1] || (format === "tsv" ? "\t" : delimiter(text));
  let row = [], start = 0, quoted = false, cols = 0, limited = false;
  const rows = [];
  // Slice the original values so long identifiers and leading zeros survive.
  for (let i = 0; i <= text.length; i++) {
    const char = text[i];
    if (char === '"' && i === start) { quoted = true; continue; }
    if (quoted && char === '"') {
      if (text[i + 1] === '"') { i++; continue; }
      quoted = false;
    }
    if (i < text.length && (quoted || (char !== sep && char !== "\r" && char !== "\n"))) continue;
    if (i === text.length && start === i && !row.length) break;
    if (row.length < MAX_COLS) {
      const value = text.slice(start, i);
      row.push(value.startsWith('"') && value.endsWith('"') && value.length >= 2
        ? value.slice(1, -1).replaceAll('""', '"') : value);
    } else limited = true;
    if (char === "\r" && text[i + 1] === "\n") i++;
    start = i + 1;
    if (char === sep) continue;
    cols = Math.max(cols, row.length);
    if ((rows.length + 1) * cols > MAX_CELLS || rows.length >= MAX_ROWS || i > MAX_CHARS) {
      limited = true;
      break;
    }
    rows.push(row);
    row = [];
  }
  return { rows, cols, limited };
}

function worksheet(index) {
  const sheet = book.Sheets[sheets[index]];
  const rows = [];
  if (!sheet?.["!ref"]) return { rows, cols: 0 };
  const range = XLSX.utils.decode_range(sheet["!ref"]);
  const cols = Math.min(MAX_COLS, range.e.c + 1);
  const count = Math.min(MAX_ROWS, range.e.r + 1, Math.floor(MAX_CELLS / cols));
  let chars = 0;
  for (let r = 0; r < count; r++) {
    const row = [];
    for (let c = 0; c < cols; c++) {
      const cell = sheet["!data"]?.[r]?.[c] || sheet[XLSX.utils.encode_cell({r,c})];
      const value = !cell ? "" : cell.v == null && cell.f ? "=" + cell.f : XLSX.utils.format_cell(cell);
      chars += value.length;
      if (chars > MAX_CHARS) return { rows, cols, limited: true };
      row.push(value);
    }
    rows.push(row);
  }
  return { rows, cols, limited: !!sheet["!fullref"] || count <= range.e.r || cols <= range.e.c };
}

self.onmessage = async ({data}) => {
  const { format, content, url, index = 0 } = data;
  try {
    if (format === "zip" || format === "jsonl") importScripts("/static/portal_record_worker.js");
    if (format === "zip") {
      self.postMessage(await archive(url));
      return;
    }
    if (["csv", "tsv", "jsonl", "patch", "notebook", "mermaid"].includes(format)) {
      const text = content ?? decode(await readBytes(url));
      if (text.includes("\0")) throw Error("invalid");
      if (format === "notebook") {
        const notebook = JSON.parse(text.replace(/^\uFEFF/, ""));
        if (!Array.isArray(notebook?.cells)) throw Error("invalid");
        self.postMessage({cells: notebook.cells.slice(0, 1000), limited: notebook.cells.length > 1000,
          language: String(notebook.metadata?.language_info?.name || notebook.metadata?.kernelspec?.display_name || "")});
      } else if (format === "mermaid") {
        self.postMessage({diagram: text});
      } else if (format === "patch") {
        self.postMessage({patch: text.slice(0, MAX_CHARS), limited: text.length > MAX_CHARS});
      } else if (format === "jsonl") {
        self.postMessage(records(text));
      } else self.postMessage({ ...delimited(text, format), sheets: [], index });
      return;
    }
    if (format) {
      const bytes = await readBytes(url);
      // ZIP-based Office / OpenDocument or legacy compound BIFF workbook.
      if (!((bytes[0] === 80 && bytes[1] === 75) || (bytes[0] === 208 && bytes[1] === 207)
        || (bytes[0] === 9 && [0,2,4,8].includes(bytes[1])))) throw Error("invalid");
      importScripts("/static/vendor/sheetjs/xlsx.full.min.js");
      book = XLSX.read(bytes, {type:"array", dense:true, sheetRows:MAX_ROWS, cellHTML:false, bookVBA:false});
      sheets = book.SheetNames.filter((name, i) => !book.Workbook?.Sheets?.[i]?.Hidden);
      if (!sheets.length) throw Error("invalid");
    }
    self.postMessage({ ...worksheet(index), sheets, index });
  } catch (error) {
    self.postMessage({error: error.message === "size" ? "size" : "invalid"});
  }
};
