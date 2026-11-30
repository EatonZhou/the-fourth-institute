"""Build a tiny replay application from source, never from an instance export."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from management_portal.workbench_projections import application_build


def build_replay(root, monkeypatch):
    repo = root / 'repo'
    public = repo / 'projection/public'
    public.mkdir(parents=True)
    source = public.parent
    # Exercise the code-owned implementation used on HTTP origins. Do not
    # preserve a second copy of the old example's identical hash algorithm.
    code = Path(__file__).resolve().parents[3]
    shutil.copyfile(code / 'management_portal/static/portal_sha256.js', public / 'sha256.js')
    # Projection artifacts require self-contained modules. This two-source
    # fixture has no npm dependencies; join the actual hash implementation
    # with its replay entry, preserving exactly these bytes through packing.
    (public / 'viewer.js').write_text(
        (public / 'sha256.js').read_text(encoding='utf-8') + '\n' +
        Path(__file__).with_name('lenia_viewer.js').read_text(encoding='utf-8'), encoding='utf-8')
    (public / 'index.html').write_text(
        '<!doctype html><title>Minimal replay</title><canvas id="replay"></canvas>'
        '<p id="status"></p><script type="module" src="viewer.js"></script>', encoding='utf-8')
    catalogue = []
    for index, (width, height, count) in enumerate(((3, 5, 4), (8, 8, 2))):
        name = f'clip-{index}'
        # Nonempty, nonuniform bytes on both sides of a SHA block boundary.
        frames = bytes((i * 17 + index * 31) % 256 for i in range(width * height * count))
        record = {'width': width, 'height': height, 'steps': list(range(count)),
                  'framesFile': name + '-frames.json', 'sha256': hashlib.sha256(frames).hexdigest()}
        (public / record['framesFile']).write_text(json.dumps({
            'data': base64.b64encode(frames).decode('ascii')}), encoding='utf-8')
        (public / (name + '.json')).write_text(json.dumps(record), encoding='utf-8')
        catalogue.append({'id': name, 'offlineClip': name + '.json'})
    (public / 'catalog.json').write_text(json.dumps(catalogue), encoding='utf-8')
    (source / 'package.json').write_text(json.dumps({
        'name': 'minimal-lenia-replay', 'version': '1.0.0', 'private': True,
        'type': 'module', 'license': 'UNLICENSED', 'scripts': {'build': 'node build.mjs'},
    }), encoding='utf-8')
    # Retain the replay application's Worker transport: opaque projection
    # frames receive data through workers instead of fetching JSON directly.
    (source / 'build.mjs').write_text('''
import {cp, readdir, readFile, writeFile, rm} from 'node:fs/promises';
await cp('public', 'dist', {recursive:true});
for (const name of await readdir('dist')) {
  if (!name.endsWith('.json')) continue;
  const data = JSON.parse(await readFile('dist/' + name, 'utf8'));
  await writeFile('dist/' + name.replace(/\\.json$/, '.js'),
    'self.onmessage=()=>{self.postMessage(' + JSON.stringify(data) + ');self.close();};\\n');
  await rm('dist/' + name);
}
''', encoding='utf-8')

    def git(*args):
        return subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Replay fixture', '-c', 'user.email=fixture@example.invalid',
        '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'Minimal generated replay')
    application = {'repo_id': 'repo_0123456789ab', 'directory': 'projection',
                   'commit': git('rev-parse', 'HEAD'), 'entries': {'replay': 'index.html'}}
    actor = 'resident_0123456789ab'

    def resolve(address, *, actor):
        assert address == application['repo_id'] and actor == 'resident_0123456789ab'
        return {'root_id': address, 'resource_type': 'repo', 'exists': True, 'checkout_path': str(repo)}

    # Only the resource lookup and artifact location are fixture boundaries.
    # Git snapshot, npm, sandbox, output validation and artifact storage run
    # through the real builder; hashing is never patched.
    artifacts = root / 'artifacts'
    monkeypatch.setattr(application_build, 'get_resource_service', lambda: SimpleNamespace(resolve=resolve))
    monkeypatch.setattr(application_build, '_artifact_root', lambda: artifacts)
    receipt = application_build.build_application(application, actor)
    receipt_path = root / 'build.json'
    receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
    return public, artifacts, receipt_path
