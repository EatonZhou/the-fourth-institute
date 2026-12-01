import { copyFile, mkdir } from 'node:fs/promises';

await mkdir('dist', { recursive: true });
for (const asset of ['index.html', 'viewer.js']) {
  await copyFile(asset, 'dist/' + asset);
}
