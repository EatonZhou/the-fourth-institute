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
    for path in sorted(sources):
        data = generated[path] if path in generated else path.read_bytes()
        modules['sha256-' + hashlib.sha256(data).hexdigest()] = module_edges(data)
    data = json.dumps({'schema': 'portal.module-graph.v1', 'modules': modules}, sort_keys=True).encode()
    return root / 'web/module_graph.json', data
