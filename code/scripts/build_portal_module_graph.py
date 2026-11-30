"""Compile static JS edges once, outside the HTTP serving path.

This preserves the native import subset used by Portal's document versioner.
The output is private build metadata; it never grants public asset access.
"""
import hashlib
import json
from pathlib import Path
import re

EDGE = re.compile(
    rb"""^(?:import|export)\s+(?:[^;'"\n]+?\s+from\s+)?["']((?:/static/|\./|\.\./)[^"']+)["']""",
    re.MULTILINE,
)
DYNAMIC = re.compile(rb"""\bimport\(\s*["'](/static/[^"']+)["']\s*\)""")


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
        modules['sha256-' + hashlib.sha256(data).hexdigest()] = {
            'imports': [edge.decode() for edge in EDGE.findall(data)],
            'dynamic': [edge.decode() for edge in DYNAMIC.findall(data)],
        }
    data = json.dumps({'schema': 'portal.module-graph.v1', 'modules': modules}, sort_keys=True).encode()
    return root / 'web/module_graph.json', data
