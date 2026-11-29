import { workspaceSource } from './exploration-resources.js';

/** Source links support reading; their revisions never certify a lesson. */
export async function readLessonSources({ read, instructions, pin }) {
  const entry = await read.json(pin);
  const body = await read.json(entry.artifact);
  if (!Array.isArray(body.lessons)) throw new Error('指令说明缺少教学内容');
  const sources = new Map();
  for (const source of body.sources || []) {
    if (!source.address) continue;
    const current = { address: workspaceSource(source.address) };
    sources.set(source.address, current);
    if (source.frozen?.address) sources.set(source.frozen.address, current);
  }
  const names = new Set(instructions.map(value => value.instruction));
  const lessons = Object.fromEntries(body.lessons.filter(value => names.has(value.instruction))
    .map(value => [value.instruction, value]));
  return { sources, lessons, pinned: { manifest: pin, artifact: entry.artifact } };
}
