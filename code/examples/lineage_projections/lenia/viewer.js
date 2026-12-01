const size = 24;
const offsets = [];
let weightSum = 0;
for (let y = -3; y <= 3; y++) {
  for (let x = -3; x <= 3; x++) {
    const radius = Math.hypot(x, y);
    if (radius === 0 || radius > 3) continue;
    const weight = Math.exp(-0.5 * ((radius / 3 - 0.5) / 0.15) ** 2);
    offsets.push({ x, y, weight });
    weightSum += weight;
  }
}

const initial = Float64Array.from({ length: size * size }, (_, i) => {
  const x = i % size - size / 2;
  const y = Math.floor(i / size) - size / 2;
  return 0.6 * Math.exp(-(x * x + y * y) / 12);
});

function advance(cells) {
  return cells.map((value, i) => {
    const x = i % size;
    const y = Math.floor(i / size);
    let density = 0;
    for (const offset of offsets) {
      const row = (y + offset.y + size) % size;
      const col = (x + offset.x + size) % size;
      density += cells[row * size + col] * offset.weight / weightSum;
    }
    const growth = 2 * Math.exp(-0.5 * ((density - 0.15) / 0.035) ** 2) - 1;
    return Math.max(0, Math.min(1, value + 0.1 * growth));
  });
}

const frames = [initial];
const step = document.getElementById('step');
const canvas = document.getElementById('grid');
const ctx = canvas.getContext('2d');
const cellSize = canvas.width / size;

function draw() {
  const index = Number(step.value);
  while (frames.length <= index) frames.push(advance(frames[frames.length - 1]));
  const cells = frames[index];
  for (const [i, value] of cells.entries()) {
    const ink = Math.round(255 * (1 - value));
    ctx.fillStyle = `rgb(${ink},${ink},${ink})`;
    ctx.fillRect(i % size * cellSize, Math.floor(i / size) * cellSize, cellSize, cellSize);
  }
  document.getElementById('step-value').value = step.value;
  document.getElementById('mass').value = cells.reduce((sum, value) => sum + value, 0).toFixed(4);
}

step.addEventListener('input', draw);
draw();
