"use strict";

const occtRoot = "/static/vendor/online3dviewer/occt-0.0.23/";
const byteLimit = 256 * 1024 * 1024;

async function readModel(url) {
  const target = new URL(url, self.location.origin);
  if (target.origin !== self.location.origin || !["http:", "https:"].includes(target.protocol)) {
    throw new Error("STEP 预览只读取本站已授权的文件。");
  }
  const response = await fetch(target, { credentials: "same-origin", redirect: "error" });
  if (response.status === 401 || response.status === 403) throw new Error("当前没有读取 STEP 文件的权限。");
  if (!response.ok || !response.body) throw new Error("无法读取 STEP 文件（HTTP " + response.status + "）。");
  const declared = Number(response.headers.get("content-length"));
  if (declared > byteLimit) throw new Error("STEP 文件超过 256 MiB 预览上限。");
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > byteLimit) {
      await reader.cancel();
      throw new Error("STEP 文件超过 256 MiB 预览上限。");
    }
    chunks.push(value);
  }
  const input = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    input.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return input;
}

function mergeMeshes(meshes, name) {
  const position = new Float32Array(meshes.reduce((size, mesh) => size + mesh.attributes.position.array.length, 0));
  const normals = meshes.every(mesh => mesh.attributes.normal?.array?.length === mesh.attributes.position.array.length)
    ? new Float32Array(position.length) : null;
  const indices = new Uint32Array(meshes.reduce((size, mesh) => size + mesh.index.array.length, 0));
  const color = meshes[0].color ?? null;
  const baseColor = color?.join(",");
  const faces = [];
  let coordinateOffset = 0;
  let indexOffset = 0;
  for (const mesh of meshes) {
    const positions = mesh.attributes.position.array;
    const meshIndices = mesh.index.array;
    position.set(positions, coordinateOffset);
    if (normals) normals.set(mesh.attributes.normal.array, coordinateOffset);
    for (const index of meshIndices) indices[indexOffset++] = index + coordinateOffset / 3;
    const first = (indexOffset - meshIndices.length) / 3;
    const last = indexOffset / 3 - 1;
    const meshColor = mesh.color ?? null;
    const faceColor = meshColor?.join(",") === baseColor ? null : meshColor ?? [0.64, 0.69, 0.75];
    let cursor = first;
    for (const face of mesh.brep_faces) {
      if (!face.color) continue;
      if (faceColor && cursor < first + face.first) faces.push({ first: cursor, last: first + face.first - 1, color: faceColor });
      faces.push({ first: first + face.first, last: first + face.last, color: face.color });
      cursor = first + face.last + 1;
    }
    if (faceColor && cursor <= last) faces.push({ first: cursor, last, color: faceColor });
    coordinateOffset += positions.length;
  }
  const attributes = { position: { array: position } };
  if (normals) attributes.normal = { array: normals };
  return { name, color, attributes, index: { array: indices }, brep_faces: faces };
}

function compactAssembly(parsed) {
  const meshes = [];
  const transfers = [];
  function visit(node) {
    const source = node.meshes.map(index => parsed.meshes[index]).filter(mesh => mesh.index.array.length);
    const indices = [];
    if (source.length) {
      const mesh = mergeMeshes(source, node.name || source[0].name);
      for (const { array } of Object.values(mesh.attributes)) transfers.push(array.buffer);
      transfers.push(mesh.index.array.buffer);
      indices.push(meshes.push(mesh) - 1);
    }
    return { name: node.name, meshes: indices, children: node.children.map(visit) };
  }
  const root = visit(parsed.root);
  return { root, meshes, transfers };
}

self.onmessage = async ({ data }) => {
  try {
    const input = await readModel(data.url);
    self.postMessage({ phase: "importing" });
    importScripts(occtRoot + "occt-import-js.js");
    const occt = await occtimportjs({ locateFile: name => occtRoot + name });
    const parsed = occt.ReadStepFile(input, {
      linearUnit: "millimeter", linearDeflectionType: "bounding_box_ratio",
      linearDeflection: 0.001, angularDeflection: 0.5,
    });
    if (!parsed.success) throw new Error("无法解析此 STEP 文件。");
    const { root, meshes, transfers } = compactAssembly(parsed);
    self.postMessage({ model: { success: true, root, meshes } }, transfers);
  } catch (error) {
    self.postMessage({ error: error.message || String(error) });
  }
};
