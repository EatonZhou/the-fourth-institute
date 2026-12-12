"""Build the digest-indexed dependency graph for shipped Portal modules.

The output is private build metadata; it never grants public asset access.
"""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Keep EDGE available to the release-unit collector.
from management_common.frontend_module_edges import EDGE as EDGE, module_edges


def output(root: Path, generated: dict[Path, bytes]) -> tuple[Path, bytes]:
    # Only these roots provide browser URLs. A Test Lab native view also serves
    # assets from its feature's page directory. Exclude obsolete generated
    # dictionaries: the builder prunes them after producing this metadata.
    roots = [root / 'static', *root.glob('features/*/static'), *root.glob('features/*/page')]
    translations = root / 'static/translations'
    sources = {path for folder in roots for path in folder.rglob('*')
               if path.suffix in {'.js', '.mjs'} and not path.is_relative_to(translations)}
    sources.update(path for path in generated if path.suffix in {'.js', '.mjs'}
                   and any(path.is_relative_to(folder) for folder in roots))
    modules = {}
    digests = {}
    for path in sorted(sources):
        data = generated[path] if path in generated else path.read_bytes()
        digest = 'sha256-' + hashlib.sha256(data).hexdigest()
        digests[path] = digest
        modules[digest] = module_edges(data)
    documents = document_inputs(root, roots, generated, digests)
    data = json.dumps({'schema': 'portal.module-graph.v1', 'modules': modules,
                       'documents': documents}, sort_keys=True, separators=(',', ':')).encode()
    return root / 'web/module_graph.json', data


def document_inputs(root, roots, generated, digests):
    """Private inputs for assembling Web pages, never a list of public routes.

    Keep paths relative to the snapshot. Generated outputs may not yet exist
    and an earlier language bundle can still be waiting to be pruned.
    """
    files, inline, templates = {}, {}, {}
    translations = root / 'static/translations'
    scripts = {'static/portal_site.js', 'static/portal_page_boot.js',
               'static/portal_translation_manifest.json'}
    for folder in roots:
        paths = {p for p in folder.rglob('*') if p.is_file() and not p.is_relative_to(translations)}
        paths.update(p for p in generated if p.is_relative_to(folder))
        for path in paths:
            if path not in generated and not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError(f'Frontend file outside its asset directory: {path}')
            name = path.relative_to(root).as_posix()
            if path not in digests or name in scripts or name.endswith('.entry.json'):
                data = generated[path] if path in generated else path.read_bytes()
                if name in scripts or name.endswith('.entry.json'):
                    inline[name] = data.decode('utf-8')
                if path not in digests:
                    digests[path] = 'sha256-' + hashlib.sha256(data).hexdigest()
            files[name] = digests[path]
    for folder in (root / 'web/templates', *root.glob('features/*/templates')):
        for path in folder.rglob('*.html'):
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError(f'Frontend template outside its directory: {path}')
            templates[path.relative_to(root).as_posix()] = path.read_bytes().decode('utf-8')
    return {'files': files, 'inline': inline, 'templates': templates}
