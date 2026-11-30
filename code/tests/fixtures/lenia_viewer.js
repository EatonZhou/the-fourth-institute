// Minimal replay source for the portable application contract. Generated test
// clips use the same dimensions, steps, base64 bytes and digest as Lenia clips.
// The generator prepends the code-owned SHA-256 module to this entry.

export async function verifyClip(record, payload) {
  const frames = Uint8Array.from(atob(payload.data), byte => byte.charCodeAt(0));
  if (await sha256(frames) !== record.sha256 ||
      frames.length !== record.width * record.height * record.steps.length) {
    throw Error('Replay verification failed');
  }
  return frames;
}

async function readData(path) {
  const asset = path.replace(/\.json$/, '.js');
  const worker = globalThis.Projection?.createWorker
    ? await Projection.createWorker(asset)
    : new Worker(new URL(asset, document.baseURI));
  return new Promise((resolve, reject) => {
    worker.onmessage = event => {worker.terminate(); resolve(event.data);};
    worker.onerror = event => {worker.terminate(); reject(Error(event.message));};
    worker.postMessage('read');
  });
}

async function start() {
  const catalogue = await readData('catalog.json');
  const record = await readData(catalogue[0].offlineClip);
  const frames = await verifyClip(record, await readData(record.framesFile));
  const canvas = document.getElementById('replay');
  canvas.width = record.width;
  canvas.height = record.height;
  const context = canvas.getContext('2d'), frame = context.createImageData(record.width, record.height);
  let step = 0;
  const timer = setInterval(() => {
    for (let i = 0; i < record.width * record.height; i++) {
      const value = frames[step * record.width * record.height + i];
      frame.data.set([value, value, value, 255], i * 4);
    }
    context.putImageData(frame, 0, 0);
    step = (step + 1) % record.steps.length;
  }, 100);
  window.addEventListener('pagehide', () => clearInterval(timer), {once: true});
  document.getElementById('status').textContent = 'Verified replay';
}

if (globalThis.document) start().catch(error => {
  document.getElementById('status').textContent = error.message;
});
