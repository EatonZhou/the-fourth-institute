"""Build the digest-indexed dependency graph for shipped Portal modules.

The output is private build metadata; it never grants public asset access.
"""
import hashlib
import json
import re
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
    modules = {}
    documents = document_inputs(root, roots, generated, modules)
    _compiled_entries(root, documents, modules)
    data = json.dumps({'schema': 'portal.module-graph.v1', 'modules': modules,
                       'documents': documents}, sort_keys=True, separators=(',', ':')).encode()
    return root / 'web/module_graph.json', data


def _compiled_entries(root, documents, modules):
    """Apply an entry only when its sources still match and its leaves are private."""
    files, inline = documents['files'], documents['inline']
    importers = {}
    for name, version in files.items():
        if version not in modules:
            continue
        edges = modules[version]
        for path in edges['imports'] + edges['dynamic']:
            if path.startswith(('./', '/static/')):
                importers.setdefault('static/' + path.split('/')[-1], set()).add(name)
    for bundle in sorted((root / 'web').glob('*_bundle.mjs')):
        if bundle.is_symlink():
            raise ValueError(f'Bundle must be an installed file: {bundle}')
        head, _, source = bundle.read_bytes().partition(b'\n')
        metadata = json.loads(head.removeprefix(b'// Portal '))
        entry, inputs = metadata['entry'], metadata['inputs']
        if entry not in inputs or any(files.get(name) != digest for name, digest in inputs.items()):
            continue
        private = inputs.keys() - {entry}
        # A new external caller must not create a second instance of a shared module.
        if any(importers.get(name, set()) - inputs.keys() for name in private):
            continue
        digest = 'sha256-' + hashlib.sha256(source).hexdigest()
        files[entry] = digest
        inline[entry] = source.decode('utf-8')
        modules[digest] = metadata['edges']
        # Explicit requests still use the normal file route. The Release
        # snapshot does not retain a second copy of every bundled module.
        for name in private:
            inline.pop(name, None)


# Explicit, ordered CSS runs shared across templates. Keep the conversation
# sheet separate: the on-demand inbox loader looks for its own link.
_STYLE_GROUPS = {
    'portal_components': ('', '_markdown', '_chat_frame', '_messages', '_composer',
                          '_queue', '_resource_chips', '_agent_inbox', '_turn_cards'),
    'hatg_panel': ('', '_edges', '_nodes', '_navigation', '_library', '_inspector',
                   '_relations', '_dialogs', '_responsive', '_effect_scripts'),
}


def _group_styles(root, files, inline, templates):
    policy = root / 'web/public_static.json'
    if not policy.is_file():
        return
    public = set(json.loads(policy.read_bytes())['paths'])
    for group, suffixes in _STYLE_GROUPS.items():
        name = f'static/{group}.bundle.css'
        parts = [f'static/{group}{suffix}.css' for suffix in suffixes]
        if '/' + name not in public or not all(part in inline for part in parts):
            continue
        if name in files or any('/' + part not in public for part in parts):
            raise ValueError(f'Invalid public stylesheet group: {name}')
        if any(re.search(r'@(import|charset|namespace)\b', inline[part], re.I) for part in parts):
            continue
        # A different order, media query or intervening element must stay intact.
        pattern = re.compile(r'\s*(?:<!-- release-peer -->)?'.join(
            re.escape(f'<link rel="stylesheet" href="/{part}" />') for part in parts))
        link = f'<link rel="stylesheet" href="/{name}" />'
        for page, source in templates.items():
            templates[page] = pattern.sub(link, source)
        inline[name] = '\n'.join(inline[part] for part in parts)
        files[name] = 'sha256-' + hashlib.sha256(inline[name].encode()).hexdigest()


def document_inputs(root, roots, generated, modules):
    """Private inputs for assembling Web pages, never a list of public routes.

    Keep paths relative to the snapshot. Generated outputs may not yet exist
    and an earlier language bundle can still be waiting to be pruned.
    """
    files, inline, templates = {}, {}, {}
    translations = root / 'static/translations'
    scripts = {'static/portal_site.js', 'static/portal_page_boot.js',
               'static/portal_translation_manifest.json'}
    for folder in roots:
        owner = folder.resolve()
        paths = {p for p in folder.rglob('*') if p.is_file() and not p.is_relative_to(translations)}
        paths.update(p for p in generated if p.is_relative_to(folder))
        for path in paths:
            if path not in generated and not path.resolve().is_relative_to(owner):
                raise ValueError(f'Frontend file outside its asset directory: {path}')
            name = path.relative_to(root).as_posix()
            data = generated[path] if path in generated else path.read_bytes()
            digest = 'sha256-' + hashlib.sha256(data).hexdigest()
            files[name] = digest
            if path.suffix in {'.js', '.mjs'}:
                modules[digest] = module_edges(data)
            # Bind source bytes to the digest in this same atomic publication.
            # Keep large vendor assets on the existing bounded file cache.
            if (name in scripts or name.endswith('.entry.json')
                    or (path.suffix in {'.js', '.mjs', '.css'} and 'vendor' not in path.relative_to(root).parts
                        and len(data) <= 512 * 1024)):
                inline[name] = data.decode('utf-8')
    for folder in (root / 'web/templates', *root.glob('features/*/templates')):
        for path in folder.rglob('*.html'):
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError(f'Frontend template outside its directory: {path}')
            templates[path.relative_to(root).as_posix()] = path.read_bytes().decode('utf-8')
    _group_styles(root, files, inline, templates)
    return {'files': files, 'inline': inline, 'templates': templates}
