#!/usr/bin/env python3
"""Deterministic architecture audit; resource reads use the calling actor's ISA.

RunScript writes complete evidence to artifacts and only small routing fields to
its output. A completed audit with deviations exits 0; an incomplete audit exits 2.
No model is called. A publication commit selects immutable Git inputs; Design
versions are recorded individually because knowledge reads are not transactional.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit

import yaml
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from management_common.product_environment import read_product_env
from scripts.portal_architecture_callbacks import observe_callbacks, observe_reconciliation
from scripts.portal_architecture_database import observe_database
from scripts.portal_architecture_dependencies import dependency_report
from scripts.portal_git import registered_worktrees

SCHEMA = 'tfi.portal-architecture'
AUDIT_SCHEMA = 'tfi.portal-architecture-audit'
ID = re.compile(r'\b(?:decision|plan)_[0-9a-f]{12}\b')
RESOURCE_ADDRESS = re.compile(r'^[a-z][a-z0-9_]*_[0-9a-f]{12}(?:/.*)?$')


def indexed_ids(text, kind):
    """Read catalog tables and resource links in lists, not prose or examples."""
    result = []
    in_row = False
    list_depth = 0
    for token in MarkdownIt('commonmark').enable('table').parse(text):
        if token.type == 'tr_open':
            in_row = True
        elif token.type == 'tr_close':
            in_row = False
        elif token.type == 'list_item_open':
            list_depth += 1
        elif token.type == 'list_item_close':
            list_depth -= 1
        elif in_row and token.type == 'inline':
            result.extend(x for x in ID.findall(token.content) if x.startswith(kind + '_'))
        elif list_depth and token.type == 'inline':
            for child in token.children or []:
                if child.type == 'link_open':
                    address = (child.attrGet('href') or '').removeprefix('/r/')
                    if ID.fullmatch(address) and address.startswith(kind + '_'):
                        result.append(address)
    return result


FEATURE_ROOT = 'management_portal/features/'
FEATURE_DECLARATIONS = FEATURE_ROOT + 'registry.py'
# The packages Portal services import; scripts and test cases are entry points, not core.
CORE_PACKAGES = ('management_portal/', 'management_common/', 'knowledge_board_lan/', 'skill_board_lan/')
# Code, scripts and documents that ship with the product. Fixtures, vendored
# libraries and translation catalogs are outside this scan.
SITE_SCAN_PREFIXES = CORE_PACKAGES + ('scripts/', 'docs/', 'systemd/', 'core_skills/', 'config/', 'distribution/', 'architecture/', 'examples/')
SITE_SCAN_SUFFIXES = ('.py', '.js', '.mjs', '.cjs', '.json', '.md', '.html', '.yaml', '.yml', '.sh', '.toml', '.service')
SITE_SCAN_SKIPPED_PARTS = {'tests', 'vendor', 'node_modules', 'projection_libraries', 'upstream', '__pycache__', 'translations'}
SITE_SCAN_SKIPPED_NAMES = ('package-lock.json', 'THIRD_PARTY_NOTICES.md', 'portal_translations.json')
# The Portal System Lineage ships with every release; installers bind to it.
SYSTEM_LINEAGE = 'lineage_ed619225d417'
# Example IDs in guides and fixtures: a repeated digit pattern or a well-known sample.
SAMPLE_IDS = {'0123456789ab', '1a2b3c4d5e6f', 'aabbccddeeff', 'abcdef012345'}


def is_sample_id(value):
    body = value.rpartition('_')[2]
    return body in SAMPLE_IDS or len(set(body)) <= 2


SITE_PATTERNS = {
    'resident_or_lineage_id': re.compile(r'\b(?:resident|lineage)_[0-9a-f]{12}\b'),
    'account_or_site_name': re.compile(r'\b(?:dirtybase|(?:claude|codex|kimi|deepseek|gemini|antigravity|opencode|qwen)_(?:primary|zero|one|two|three|four|five|six|seven))\b'),
    'absolute_path': re.compile(
        r'(?<![\w.:/-])/(?:share|srv|data|Users|opt/tfi|var/lib/tfi|home/(?!builder\b)[A-Za-z0-9_.-]+)/[A-Za-z0-9_.@%+-]'),
}


def feature_owner(module, patterns):
    return next((key for key, globs in patterns.items()
                 if any(fnmatchcase(module, glob) for glob in globs)), None)


def legacy_feature_modules(repo, registry, mapping):
    """Inspect the old declaration format for historical audit commits."""
    if not registry:
        return {}
    configured = {item["id"]: tuple(item.get("python_modules", ()))
                  for item in mapping.get("features", ())}
    features = {}
    for statement in ast.parse(repo.read(registry)).body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else (statement.target,)
        if not any(isinstance(target, ast.Name) and target.id == "FEATURES" for target in targets):
            continue
        for node in ast.walk(statement.value):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "PortalFeature":
                continue
            arguments = {arg.arg: arg.value for arg in node.keywords}
            key = ast.literal_eval(node.args[0] if node.args else arguments["key"])
            modules = arguments.get("modules")
            if isinstance(modules, (ast.Tuple, ast.List)):
                features[key] = tuple(ast.literal_eval(modules))
            else:
                features[key] = configured.get(key, ())
    return features


def literal_feature(source, directory):
    """Read the package-owned contract without running its source."""
    body = ast.parse(source).body
    if (len(body) != 1 or not isinstance(body[0], ast.Assign) or len(body[0].targets) != 1
            or not isinstance(body[0].targets[0], ast.Name) or body[0].targets[0].id != "FEATURE"):
        raise ValueError("expected one literal FEATURE assignment")
    node = body[0].value
    if not isinstance(node, ast.Dict):
        raise ValueError("FEATURE must be a dictionary")
    data = ast.literal_eval(node)
    if len(data) != len(node.keys):
        raise ValueError("duplicate FEATURE field")
    if data.get("key") != directory:
        raise ValueError("feature key differs from directory")
    if not isinstance(data.get("title"), str) or not data["title"].strip() or type(data.get("order")) is not int:
        raise ValueError("feature title and order must be explicit")
    if not isinstance(data.get("contributions"), dict):
        raise ValueError("contributions must be a dictionary")
    for key_node, value in zip(node.keys, node.values):
        if ast.literal_eval(key_node) == "contributions" and (
            not isinstance(value, ast.Dict) or len(data["contributions"]) != len(value.keys)
        ):
            raise ValueError("duplicate hook declaration")
    requires = data.get("requires", ())
    if not isinstance(requires, (list, tuple)) or any(not isinstance(key, str) or not key for key in requires):
        raise ValueError("requires must list feature keys")
    if len(requires) != len(set(requires)):
        raise ValueError("duplicate required feature")
    return data


def feature_inventory(repo, mapping, files):
    """Read package contracts and their ownership even when declarations are invalid."""
    registry = next((path for path in (FEATURE_DECLARATIONS, 'management_portal/portal_features.py')
                     if path in files), '')
    directories = {parts[2] for path in files if path.startswith(FEATURE_ROOT)
                   and len(parts := path.split('/')) >= 4}
    packaged = (FEATURE_ROOT + 'manifest.py' in files
                or (directories and registry != 'management_portal/portal_features.py'
                    and (not registry or 'installed_features' in repo.read(registry))))
    if not packaged:
        try:
            patterns = legacy_feature_modules(repo, registry, mapping)
        except (SyntaxError, ValueError, TypeError, KeyError):
            return {}, None, [('feature.inventory_invalid', registry, {})]
        if not patterns and (registry or mapping.get('features')):
            return {}, None, [('feature.inventory_missing', registry or FEATURE_ROOT, {})]
        return patterns, None, []

    patterns, requires, findings = {}, {}, []
    modules = {module_name(path) for path in files if path.endswith('.py')}
    for key in sorted(directories):
        module = f'management_portal.features.{key}'
        patterns[key] = (module, module + '.*')
        path = f'{FEATURE_ROOT}{key}/feature.py'
        if path not in files:
            findings.append(('feature.manifest_missing', key, {'path': path}))
            continue
        try:
            declaration = literal_feature(repo.read(path), key)
        except (SyntaxError, ValueError, TypeError) as error:
            findings.append(('feature.manifest_invalid', key, {'path': path, 'error': str(error)}))
            continue
        requires[key] = set(declaration.get('requires', ()))
        for hook, reference in declaration['contributions'].items():
            details = {'path': path, 'hook': str(hook), 'reference': str(reference)}
            if (not isinstance(hook, str) or not hook or not isinstance(reference, str)
                    or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?::[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)?', reference)):
                findings.append(('feature.hook_invalid', key, details))
                continue
            target = reference.split(':', 1)[0]
            if not target.startswith(module + '.'):
                findings.append(('feature.hook_outside_package', key, details))
            elif target not in modules:
                findings.append(('feature.hook_target_missing', key, details))

    for key, dependencies in sorted(requires.items()):
        for target in sorted(dependencies - patterns.keys()):
            findings.append(('feature.dependency_missing', key, {'target': target}))
        if key in dependencies:
            findings.append(('feature.dependency_cycle', key, {'features': [key]}))
    graph = {key: requires.get(key, set()) & patterns.keys() for key in patterns}
    for group in import_cycles(graph):
        findings.append(('feature.dependency_cycle', group[0], {'features': group}))
    if not patterns and any(row.get('python_modules') for row in mapping.get('features', ())):
        findings.append(('feature.inventory_missing', FEATURE_ROOT, {}))
    findings.extend(feature_asset_collisions(files, patterns))
    return patterns, requires, findings


def core_registry(repo, files, features):
    """Inspect core contributions separately from optional feature packages."""
    areas, findings = set(), []
    if FEATURE_DECLARATIONS not in files:
        return areas, findings
    modules = {module_name(path) for path in files if path.endswith('.py')}
    try:
        statements = ast.parse(repo.read(FEATURE_DECLARATIONS)).body
    except SyntaxError as error:
        return areas, [('feature.registry_invalid', FEATURE_DECLARATIONS, {'error': error.msg})]
    for statement in statements:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        if not isinstance(target, ast.Name) or target.id not in {'CORE_AREAS', '_CORE_CONTRIBUTORS'}:
            continue
        if not isinstance(statement.value, (ast.Tuple, ast.List)):
            findings.append(('feature.registry_invalid', target.id, {'path': FEATURE_DECLARATIONS}))
            continue
        for item in statement.value.elts:
            if isinstance(item, ast.Starred):
                continue  # CORE_AREAS are checked at their declaration.
            if not isinstance(item, ast.Call):
                findings.append(('feature.registry_invalid', target.id, {'path': FEATURE_DECLARATIONS}))
                continue
            args = {arg.arg: arg.value for arg in item.keywords}
            try:
                key = ast.literal_eval(args['key'])
                hooks = ast.literal_eval(args['contributions'])
                if not isinstance(key, str) or not isinstance(hooks, dict):
                    raise ValueError("core key and contributions must be literal")
            except (KeyError, TypeError, ValueError) as error:
                findings.append(('feature.registry_invalid', target.id, {
                    'path': FEATURE_DECLARATIONS, 'error': str(error),
                }))
                continue
            if target.id == 'CORE_AREAS':
                areas.add(key)
            if key in features:
                findings.append(('feature.core_key_collision', key, {'path': FEATURE_DECLARATIONS}))
            for hook, reference in hooks.items():
                details = {'path': FEATURE_DECLARATIONS, 'hook': str(hook), 'reference': str(reference)}
                if not isinstance(reference, str) or not isinstance(hook, str) or not hook:
                    findings.append(('feature.hook_invalid', key, details))
                    continue
                module = reference.split(':', 1)[0]
                if feature_owner(module, features):
                    findings.append(('feature.core_hook_import', key, details))
                elif module not in modules:
                    findings.append(('feature.hook_target_missing', key, details))
    return areas, findings


def feature_asset_collisions(files, features):
    """Check the URL and template namespaces used by the Web catalog."""
    static = ['management_portal/static/'] + [f'{FEATURE_ROOT}{key}/static/' for key in features]
    templates = ['management_portal/web/templates/'] + [f'{FEATURE_ROOT}{key}/templates/' for key in features]
    findings = []
    for kind, roots in (('static', static), ('template', templates)):
        names = defaultdict(set)
        for path in files:
            if kind == 'template' and path.startswith('management_portal/') and path.count('/') == 1 and path.endswith('.html'):
                names[PurePosixPath(path).name.casefold()].add(path)
            for root in roots:
                if path.startswith(root):
                    names[path.removeprefix(root).casefold()].add(path)
        for name, paths in sorted(names.items()):
            if len(paths) > 1:
                findings.append((f'feature.{kind}_duplicate', name, {'paths': sorted(paths)}))
    return findings


def feature_modules(repo):
    mapping = yaml.safe_load(repo.read('architecture/modules.yaml')) if repo.exists('architecture/modules.yaml') else {}
    return feature_inventory(repo, mapping or {}, repo.product_files())[0]


def module_name(path):
    return path.removesuffix('.py').replace('/', '.').removesuffix('.__init__')


def top_level_imports(source, path, *, include_deferred=False):
    """Yield import line numbers and candidate module names.

    Include function bodies when requested. ``from a import b`` yields both
    ``a`` and ``a.b`` so consumers can resolve them against the source tree.
    """
    name = module_name(path)
    package = name if path.endswith('__init__.py') else name.rpartition('.')[0]
    found = []

    def visit(nodes):
        for node in nodes:
            if not include_deferred and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Import):
                found.extend((node.lineno, alias.name) for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ''
                if node.level:
                    parts = package.split('.')[:len(package.split('.')) - node.level + 1]
                    base = '.'.join(filter(None, [*parts, base]))
                found.append((node.lineno, base))
                found.extend((node.lineno, f'{base}.{alias.name}') for alias in node.names)
            else:
                visit(ast.iter_child_nodes(node))

    visit(ast.parse(source).body)
    return found


def directory_import_layers(paths, layers):
    """Assign Python modules and namespace packages to their on-disk layers."""
    owned = {}
    for path in paths:
        parts = path.split('/')
        if parts[0] == 'management_common':
            layer = parts[0]
        elif parts[0] == 'management_portal' and len(parts) >= 3:
            layer = parts[1]
        else:
            continue
        if layer not in layers:
            continue
        owned[module_name(path)] = layer
        first_package = 1 if layer == 'management_common' else 2
        for depth in range(first_package, len(parts)):
            owned['.'.join(parts[:depth])] = layer
    return owned


def upward_imports(module, sites, owners, ranks):
    source_layer = owners.get(module)
    if source_layer is None:
        return
    imports_by_line = defaultdict(set)
    for line, target in sites:
        target_layer = owners.get(target)
        if target_layer is not None and ranks[source_layer] > ranks[target_layer]:
            imports_by_line[line].add(target)
    for line, targets in sorted(imports_by_line.items()):
        for target in sorted(targets):
            if not any(other.startswith(target + '.') for other in targets):
                yield line, target


def import_cycles(graph):
    """Return strongly connected groups of modules, in stable order."""
    indices, low = {}, {}
    stack, active, cycles = [], set(), []

    def visit(module):
        indices[module] = low[module] = len(indices)
        stack.append(module)
        active.add(module)
        for target in graph[module]:
            if target not in indices:
                visit(target)
                low[module] = min(low[module], low[target])
            elif target in active:
                low[module] = min(low[module], indices[target])
        if low[module] == indices[module]:
            group = []
            while True:
                member = stack.pop()
                active.remove(member)
                group.append(member)
                if member == module:
                    break
            if len(group) > 1:
                cycles.append(sorted(group))

    for module in sorted(graph):
        if module not in indices:
            visit(module)
    return sorted(cycles)


def layering_report(repo, mapping):
    """Report import edges, cycles and the scanned source inventory."""
    features, declared_requires, _ = feature_inventory(repo, mapping, repo.product_files())
    requires = declared_requires if declared_requires is not None else {
        item["id"]: set(item.get("requires", ())) for item in mapping.get("features", ())
    }
    directory_layers = (mapping.get('reorganization') or {}).get('layers', ())
    ranks = {name: index for index, name in enumerate(directory_layers)}
    layers = {name: index for index, name in enumerate(mapping.get("view", {}).get("layers", ()))}
    owners = [(pattern, layers[item["layer"]]) for item in mapping.get("modules", ())
              if item.get("layer") in layers for pattern in item.get("code_paths", ())]
    source_mode, paths = repo.layering_sources()
    sources = {module_name(path): path for path in paths}
    directory_owners = directory_import_layers(paths, ranks)
    scanned = []
    feature_by_module = {module: next((key for key, patterns in features.items()
                                       if any(fnmatchcase(module, pattern) for pattern in patterns)), None)
                         for module in sources}
    layer_by_module = {module: min((rank for pattern, rank in owners if repo.matches(path, pattern)), default=None)
                       for module, path in sources.items()}
    graph = {module: set() for module in sources}
    report = {"upward": [], "core_to_feature": [], "undeclared_feature_dependency": []}
    for module, path in sources.items():
        data = repo.read_source_bytes(path)
        scanned.append({"path": path, "sha256": hashlib.sha256(data).hexdigest()})
        sites = top_level_imports(data, path, include_deferred=True)
        if directory_layers:
            report["upward"].extend(
                {"source": path, "line": line, "target": target}
                for line, target in upward_imports(module, sites, directory_owners, ranks)
            )
        for line, target in sorted(set(sites)):
            if target not in sources or target == module:
                continue
            graph[module].add(target)
            edge = {"source": path, "line": line, "target": target}
            origin, destination = layer_by_module[module], layer_by_module[target]
            if not directory_layers and origin is not None and destination is not None and origin > destination:
                report["upward"].append(edge)
            origin_feature, target_feature = feature_by_module[module], feature_by_module[target]
            if not origin_feature and target_feature:
                report["core_to_feature"].append(edge)
            elif target_feature and origin_feature != target_feature and target_feature not in requires.get(origin_feature, ()):
                report["undeclared_feature_dependency"].append(edge)
    report["cycles"] = import_cycles(graph)
    report["counts"] = {key: len(value) for key, value in report.items()}
    report["source_inventory"] = {"mode": source_mode, "files": scanned}
    return report


def product_import_findings(repo, features, requires, files, *, directory_layers=()):
    """Check directory layer order and optional feature dependency contracts."""
    known_modules = {module_name(path) for path in files if path.endswith('.py')}
    known_modules.update(f'management_portal.features.{key}' for key in features)
    ranks = {name: index for index, name in enumerate(directory_layers)}
    paths = sorted(path for path in files if path.endswith('.py') and path.startswith(CORE_PACKAGES))
    owners = directory_import_layers(paths, ranks)
    for path in paths:
        module = module_name(path)
        origin = feature_owner(module, features)
        check_features = features and (not origin or requires is not None)
        if not check_features and module not in owners:
            continue
        try:
            sites = top_level_imports(repo.read(path), path,
                                      include_deferred=bool(directory_layers) or requires is not None)
        except SyntaxError as error:
            code = 'feature.source_invalid' if check_features else 'import.source_invalid'
            yield code, path, {'line': error.lineno, 'error': error.msg}
            continue
        for line, target in upward_imports(module, sites, owners, ranks):
            yield 'import.upward', path, {
                'line': line, 'target': target, 'source_layer': owners[module], 'target_layer': owners[target],
            }
        if not check_features:
            continue
        found = {}
        for line, name in sites:
            target = feature_owner(name, features)
            if not target or origin == target or (origin and target in requires.get(origin, ())):
                continue
            found.setdefault((line, target), set()).add(name)
        for (line, target), seen in sorted(found.items()):
            modules = seen & known_modules or seen
            for name in sorted(modules):
                if any(other.startswith(name + '.') for other in modules):
                    continue
                if origin:
                    yield 'feature.dependency_undeclared', origin, {
                        'path': path, 'line': line, 'target': target, 'module': name,
                    }
                else:
                    yield 'feature.core_import', path, {'line': line, 'feature': target, 'module': name}


def feature_imports(repo):
    """Core imports of optional features, as (path, line, feature, module)."""
    mapping = yaml.safe_load(repo.read('architecture/modules.yaml')) if repo.exists('architecture/modules.yaml') else {}
    files = repo.product_files()
    features, requires, _ = feature_inventory(repo, mapping or {}, files)
    return [(path, item['line'], item['feature'], item['module'])
            for code, path, item in product_import_findings(repo, features, requires, files)
            if code == 'feature.core_import']


def feature_mapping(repo, mapping, by_id, *, inventory=None, files=None, core_areas=None):
    """Check the architecture map against the package inventory."""
    files = repo.product_files() if files is None else files
    declared, requires, _ = feature_inventory(repo, mapping, files) if inventory is None else inventory
    found, listed = [], {}
    for entry in mapping.get('features') or []:
        if entry.get('id') in listed:
            found.append(('feature.duplicate', entry.get('id'), {}))
        listed[entry.get('id')] = entry
    if core_areas is None:
        core_areas = core_registry(repo, files, declared)[0] if requires is not None else set()
    for key in sorted(set(declared) | set(listed), key=str):
        # Core registry areas participate in feature selection but ship in all distributions.
        if key in core_areas and key not in declared:
            continue
        if key not in listed or key not in declared:
            found.append(('feature.unmapped' if key in declared else 'feature.unknown', key, {}))
            continue
        modules = listed[key].get('modules') or []
        found.extend(('feature.unknown_module', key, {'module': mid}) for mid in modules if mid not in by_id)
        paths = [pattern for mid in modules if mid in by_id for pattern in by_id[mid].get('code_paths', [])]
        if requires is not None and 'python_modules' in listed[key]:
            mapped_patterns = sorted(listed[key]['python_modules'])
            if mapped_patterns != sorted(declared[key]):
                found.append(('feature.module_map_drift', key, {
                    'actual': sorted(declared[key]), 'mapped': mapped_patterns,
                }))
        if requires is not None and key in requires:
            mapped_requires = set(listed[key].get('requires', ()))
            if mapped_requires != requires[key]:
                found.append(('feature.dependency_map_drift', key, {
                    'declared': sorted(requires[key]), 'mapped': sorted(mapped_requires),
                }))
        for path in sorted(files):
            is_code = path.endswith('.py') and feature_owner(module_name(path), declared) == key
            is_declaration = requires is not None and path.startswith(f'{FEATURE_ROOT}{key}/resource_types/')
            if (is_code or is_declaration) and not any(repo.matches(path, pattern) for pattern in paths):
                found.append(('feature.code_outside_modules', key, {'path': path}))
    return found


def metadata(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        raise ValueError('missing YAML frontmatter')
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
    value = yaml.safe_load('\n'.join(lines[1:end]))
    if not isinstance(value, dict):
        raise ValueError('frontmatter must be a mapping')
    return value


class Repository:
    def __init__(self, root, commit=''):
        self.root = Path(root)
        self.commit = commit
        if commit and not re.fullmatch(r'[0-9a-f]{40}', commit):
            raise ValueError('commit must be a full SHA-1')
        self.source_roots = (self.root,)
        self.has_worktree = False
        try:
            self.prefix = self.git('rev-parse', '--show-prefix').strip()
            # Linked worktrees name the same repository files. Check their
            # sources against this audit's commit, never the peer's live bytes.
            self.source_roots += tuple(path / self.prefix for path in registered_worktrees(self.root))
            self.has_worktree = True
        except subprocess.CalledProcessError:
            if commit:
                raise
            self.prefix = ''  # Standalone source exports have no Git worktrees.
        self.files = set(self.git('ls-tree', '-r', '--name-only', commit).splitlines()) if commit else set()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True, stderr=subprocess.PIPE)

    def read(self, path):
        return self.git('show', self.object_name(path)) if self.commit else (self.root / path).read_text()

    def product_files(self):
        if self.commit:
            return {path for path in self.files if path.startswith(CORE_PACKAGES)}
        if self.has_worktree:
            paths = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
            return {path for path in paths if path.startswith(CORE_PACKAGES) and (self.root / path).is_file()}
        return {path.relative_to(self.root).as_posix()
                for package in CORE_PACKAGES for path in (self.root / package).rglob('*')
                if path.is_file() and not path.is_symlink()
                and not {'__pycache__', 'node_modules'}.intersection(path.parts)}

    def layering_sources(self):
        if self.commit:
            return "git-commit", self._core_python_paths(self.files)
        if self.has_worktree:
            listed = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
            return "git-worktree", self._core_python_paths(listed)
        # Source exports intentionally omit Git metadata. Walk only the shipped
        # source packages, without following links into the live checkout.
        files = []
        for package in CORE_PACKAGES:
            start = self.root / package
            if start.is_symlink():
                continue
            for directory, children, names in os.walk(start):
                base = Path(directory)
                children[:] = [name for name in children
                               if not name.startswith(".") and name not in {"__pycache__", "node_modules"}
                               and not (base / name).is_symlink()]
                files.extend((base / name).relative_to(self.root).as_posix()
                             for name in names if name.endswith(".py") and not name.startswith(".")
                             and not (base / name).is_symlink())
        return "source-export", self._core_python_paths(files)

    def scan_paths(self, *, extra_suffixes=(), root_files=()):
        """Product files whose text is checked for content that belongs to one site."""
        if self.commit:
            files = self.files
        elif self.has_worktree:
            listed = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
            files = {path for path in listed if path and not (self.root / path).is_symlink()
                     and (self.root / path).is_file()}
        else:
            files = []
            for directory, children, names in os.walk(self.root):
                base = Path(directory)
                children[:] = [
                    name for name in children
                    if not name.startswith('.') and name not in SITE_SCAN_SKIPPED_PARTS
                    and (base != self.root or name + '/' in SITE_SCAN_PREFIXES)
                    and not (base / name).is_symlink()
                ]
                files.extend((base / name).relative_to(self.root).as_posix() for name in names
                             if not (base / name).is_symlink() and (base / name).is_file())
        def wanted(path):
            parts = PurePosixPath(path).parts
            return ((path.startswith(SITE_SCAN_PREFIXES) or path in root_files or (len(parts) == 1 and path.endswith('.md')))
                    and path.endswith(SITE_SCAN_SUFFIXES + extra_suffixes) and '.min.' not in parts[-1]
                    and parts[-1] not in SITE_SCAN_SKIPPED_NAMES
                    and not SITE_SCAN_SKIPPED_PARTS.intersection(parts[:-1])
                    and not path.endswith('translations.json'))
        return sorted(path for path in files if wanted(path))

    def _core_python_paths(self, files):
        return sorted({path for path in files if path.endswith(".py") and path.startswith(CORE_PACKAGES)
                       and (self.commit or (self.root / path).is_file())})

    def read_source_bytes(self, path):
        if self.commit:
            return subprocess.check_output(["git", "-C", str(self.root), "show", self.object_name(path)],
                                           stderr=subprocess.PIPE)
        return (self.root / path).read_bytes()

    def object_name(self, path):
        """Git object paths are repository-relative, unlike ls-tree output."""
        return f'{self.commit}:{self.prefix}{path}'

    def matches(self, path, pattern):
        return path == pattern or path.startswith(pattern.rstrip('/') + '/') or fnmatchcase(path, pattern)

    def exists(self, pattern):
        if PurePosixPath(pattern).is_absolute() or '..' in PurePosixPath(pattern).parts:
            return False
        if self.commit:
            return any(self.matches(p, pattern) for p in self.files)
        return (self.root / pattern).exists() or any(self.root.glob(pattern))


def source_path(value, root, source_roots=()):
    value = str(value).split('#', 1)[0]
    value = re.sub(r':\d+(?:-\d+)?$', '', value)
    value = os.path.normpath(value)
    for source_root in (root, *source_roots):
        prefix = os.path.normpath(str(source_root)).rstrip('/') + '/'
        if value.startswith(prefix):
            return value[len(prefix):]
    return value


def source_reference(value, root, source_roots=()):
    """Classify before stripping path anchors: addresses and URLs are not code."""
    if not isinstance(value, str) or not value.strip():
        return 'invalid', str(value)
    value = value.strip()
    if RESOURCE_ADDRESS.fullmatch(value):
        return 'resource', value
    if '://' in value or re.match(r'^(?:https?|ftps?|mailto|file):', value, re.I):
        return 'url', value
    path = source_path(value, root, source_roots)
    if Path(path).is_absolute():
        return 'external_path', path
    if path == '..' or path.startswith('../'):
        return 'external_path', os.path.normpath(str(root / path))
    if Path(path).suffix.lower() in {'.md', '.rst'} or Path(path).name in {'README', 'LICENSE', 'COPYING', 'NOTICE'}:
        return 'repository_document', path
    return 'implementation', path


def readable_path(path):
    """Check access without collecting contents or following special devices."""
    mode = path.stat().st_mode
    if stat.S_ISDIR(mode):
        with os.scandir(path) as entries:
            next(entries, None)
    elif stat.S_ISREG(mode):
        with path.open('rb'):
            pass
    else:
        raise ValueError('unsupported reference file type')


def check_reference(repo, kind, target, resolve_resource):
    check = {'url': 'url_format', 'resource': 'resource_resolution',
             'repository_document': 'repository_readability'}.get(kind, 'path_readability')
    try:
        if kind == 'url':
            parsed = urlsplit(target)
            if (not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9+.-]*', parsed.scheme)
                    or re.search(r'\s|[\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})', target)
                    or (parsed.scheme.lower() in {'http', 'https', 'ftp', 'ftps'} and not parsed.hostname)
                    or (not parsed.netloc and not parsed.path)):
                raise ValueError('invalid URL format')
            # urllib validates bracketed hosts and ports without making requests.
            parsed.port
        elif kind == 'resource':
            if resolve_resource is None:
                raise RuntimeError('resource resolver unavailable')
            result = resolve_resource(target)
            if (result.get('target', {}).get('exists') is False
                    or result.get('resource', {}).get('capabilities', {}).get('read') is False
                    or 'read' not in result.get('operations', [])):
                raise PermissionError('reference is unavailable or unreadable')
        elif kind == 'repository_document':
            if repo.commit:
                if not repo.exists(target):
                    raise FileNotFoundError(target)
                repo.git('cat-file', '-e', repo.object_name(target))
            else:
                readable_path(repo.root / target)
        elif kind == 'external_path':
            readable_path(Path(target))
        else:
            raise ValueError('invalid reference')
        return {'check': check, 'status': 'valid_format' if kind == 'url' else 'readable'}
    except Exception as exc:
        code = error_code(exc)
        # Missing/unreadable references are audit findings; unavailable checking
        # infrastructure makes the audit incomplete as well.
        expected = code in {'ValueError', 'FileNotFoundError', 'PermissionError', 'NotADirectoryError',
                            'instruction.not_found', 'instruction.forbidden', 'instruction.invalid_argument',
                            'resource.not_found', 'resource.forbidden'}
        return {'check': check, 'status': 'invalid' if expected else 'check_failed', 'error': code}


def error_code(error):
    """ISA clients may wrap an error object; preserve its code, never its body."""
    code = getattr(error, 'code', '')
    if isinstance(code, str) and re.fullmatch(r'[a-z][a-z0-9_.]{1,100}', code):
        return code
    try:
        value = json.loads(str(error))
        code = value.get('code', '') if isinstance(value, dict) else ''
        if re.fullmatch(r'[a-z][a-z0-9_.]{1,100}', code):
            return code
    except (ValueError, TypeError):
        pass
    return type(error).__name__


def audit(repo, mapping, spec, improve, evolution, documents, instructions, read_errors=None,
          resolve_resource=None):
    findings = []
    external_references, reference_cache = [], {}

    def note(code, subject, **details):
        findings.append(dict(code=code, subject=subject, **details))

    modules = mapping['modules']
    protocols = mapping.get('protocols', [])
    ids = [m['id'] for m in modules]
    by_id = {m['id']: m for m in modules}
    for mid, count in Counter(ids).items():
        if count != 1:
            note('module.duplicate', mid, count=count)
    owners, designs = defaultdict(list), defaultdict(list)
    protocol_by_id = {p['id']: p for p in protocols}
    # Resolve complete chains without a depth limit. Invalid chains never grant
    # composition or protocol scope; a module still owns its own files.
    ancestors, reported_cycles = {}, set()
    for mid in sorted(by_id):
        chain, positions = [], {}
        current = mid
        while current in by_id and current not in positions:
            positions[current] = len(chain)
            chain.append(current)
            current = by_id[current].get('parent')
        if current in positions:
            cycle = chain[positions[current]:]
            first = cycle.index(min(cycle))
            cycle = tuple(cycle[first:] + cycle[:first])
            if cycle not in reported_cycles:
                note('module.invalid_parent', cycle[0], parent=by_id[cycle[0]]['parent'],
                     reason='cycle', cycle=list(cycle) + [cycle[0]])
                reported_cycles.add(cycle)
        ancestors[mid] = set(chain[1:]) if not current else set()

    def contains(endpoint, module):
        return module in by_id and (endpoint == module or endpoint in ancestors[module])

    def evidence(edge):
        return edge.get('designs', []) + edge.get('related_designs', [])

    def has_protocol(design, owner, other):
        return any(design in evidence(edge)
                   and any(contains(endpoint, owner) for endpoint in edge.get('modules', []))
                   and any(contains(endpoint, other) for endpoint in edge.get('modules', []))
                   for edge in protocols)
    for m in modules:
        mid = m['id']
        if m.get('parent') and m['parent'] not in by_id:
            note('module.invalid_parent', mid, parent=m['parent'], reason='missing')
        for owner in m.get('instruction_owners', []):
            owners[owner].append(mid)
        for design in m.get('designs', []):
            designs[design].append(('module', mid))
        if m.get('layer') not in {'frontend', 'entry', 'service', 'storage', 'external'}:
            note('module.invalid_layer', mid, layer=m.get('layer'))
        if m.get('level') not in {'runtime', 'component', 'external'}:
            note('module.invalid_level', mid, level=m.get('level'))
        elif ((m['level'] == 'component') != bool(m.get('parent'))
              or (m.get('parent') in by_id
                  and by_id[m['parent']].get('level') not in {'runtime', 'component'})):
            note('module.invalid_level', mid, level=m['level'])
        if not m.get('title'):
            note('module.title_missing', mid)
        external = m.get('level') == 'external' and m.get('implementation') == 'external'
        if not m.get('code_paths') and not external:
            note('module.paths_empty', mid)
        for entry in m.get('entrypoints', []):
            valid_entry = (entry in repo.files if repo.commit else (repo.root / entry).is_file())
            if not repo.exists(entry) or not valid_entry:
                note('module.entrypoint_missing', mid, path=entry)
        for pattern in m.get('code_paths', []):
            if not repo.exists(pattern):
                note('module.path_missing', mid, path=pattern)
    # The historical singular system.design was descriptive, not a primary
    # assignment. Only the explicit plural list participates in ownership.
    system = mapping.get('system') or {}
    for design in system.get('designs', []):
        designs[design].append(('system', system.get('id', '')))
    if system.get('designs') and not system.get('id'):
        note('system.id_missing', 'system')
    for pid, count in Counter(p['id'] for p in protocols).items():
        if count != 1:
            note('protocol.duplicate', pid, count=count)
    for edge in protocols:
        for design in edge.get('designs', []):
            designs[design].append(('protocol', edge['id']))
    for design in sorted(set(spec) | set(designs)):
        if design not in spec:
            note('design.not_indexed', design, owners=designs[design])
        elif len(designs[design]) != 1:
            note('design.ownership', design, owners=designs[design])
    for design in sorted(set(spec)):
        if design not in documents or len(designs[design]) != 1:
            continue
        owner_kind, owner_id = designs[design][0]
        owner_modules = ([owner_id] if owner_kind == 'module' else
                         protocol_by_id[owner_id].get('modules', []) if owner_kind == 'protocol' else [])
        links = documents[design].get('links') or {}
        sources = links.get('source') or []
        if not isinstance(sources, list):
            note('design.invalid_sources', design)
            continue
        for source in sources:
            kind, path = source_reference(source, repo.root, repo.source_roots)
            if kind != 'implementation':
                key = (kind, path)
                if key not in reference_cache:
                    reference_cache[key] = check_reference(repo, kind, path, resolve_resource)
                result = reference_cache[key]
                external_references.append({'design': design, 'reference': source, 'target': path,
                                            'kind': kind, **result})
                if result['status'] in {'invalid', 'check_failed'}:
                    note('design.source_invalid_reference', design, reference=source, kind=kind,
                         error=result['error'])
                continue
            if path.startswith('tests/'):
                continue
            candidates = [other['id'] for other in modules
                          if any(repo.matches(path, p) for p in other.get('code_paths', []))]
            # A parent directory may contain several registered components.
            # A file assigned to a descendant is not the ancestor's own
            # assembly code and cannot grant access to sibling components.
            candidates = [mid for mid in candidates
                          if not any(mid in ancestors[other] for other in candidates)]
            if owner_kind == 'system':
                covered = bool(candidates)
            elif owner_kind == 'module':
                covered = any(contains(owner_id, other) or contains(other, owner_id) for other in candidates)
            else:
                covered = any(contains(endpoint, other) for endpoint in owner_modules for other in candidates)
            if not covered:
                if not candidates:
                    note('design.source_unmapped', design, **{owner_kind: owner_id}, path=path)
                elif not any(has_protocol(design, owner, other) for owner in owner_modules for other in candidates):
                    note('design.source_without_protocol', design, **{owner_kind: owner_id}, path=path,
                         candidate_modules=candidates)
            if not repo.exists(path):
                note('design.source_missing', design, **{owner_kind: owner_id}, path=path)
    used_owners = sorted({i['owner'] for i in instructions})
    for owner in sorted(set(used_owners) | set(owners)):
        if owner not in used_owners or len(owners[owner]) != 1:
            note('instruction.owner_mapping', owner, modules=owners[owner])
    for edge in protocols:
        if len(edge.get('modules', [])) < 2 or not edge.get('description') or not edge.get('example'):
            note('protocol.incomplete', edge['id'])
        if (not edge.get('title') or len(set(edge.get('modules', []))) < 2):
            note('protocol.invalid_contract', edge['id'])
        for mid in edge.get('modules', []):
            if mid not in by_id:
                note('protocol.unknown_module', edge['id'], module=mid)
        for design in evidence(edge):
            if design not in spec:
                note('protocol.unknown_design', edge['id'], design=design)
    if evolution is None:
        note('evolution.missing', 'architecture/evolution.yaml')
        plans = []
    else:
        plans = evolution['plans']
    plan_ids = [p['id'] for p in plans]
    for pid, count in Counter(plan_ids).items():
        if count != 1:
            note('plan.duplicate', pid, count=count)
    graph = {p['id']: p.get('depends_on', []) for p in plans}
    for plan in plans:
        pid = plan['id']
        if improve is not None and pid not in improve:
            note('plan.not_indexed', pid)
        if pid not in documents:
            note('plan.unreadable', pid)
        for mid in plan.get('modules', []):
            if mid not in by_id:
                note('plan.unknown_module', pid, module=mid)
        for dep in graph[pid]:
            if dep not in graph:
                note('plan.dependency_missing', pid, dependency=dep)
    active, done = [], set()

    def visit(pid):
        if pid in active:
            note('plan.cycle', pid, cycle=active[active.index(pid):] + [pid])
            return
        if pid in done:
            return
        active.append(pid)
        for dep in sorted(graph.get(pid, [])):
            visit(dep)
        active.pop()
        done.add(pid)

    for pid in sorted(graph):
        visit(pid)
    feature_files = repo.product_files()
    inventory = feature_inventory(repo, mapping, feature_files)
    features, requires, feature_findings = inventory
    core_areas, core_findings = core_registry(repo, feature_files, features) if requires is not None else (set(), [])
    for code, subject, details in (*feature_findings, *core_findings):
        note(code, subject, **details)
    directory_layers = (mapping.get('reorganization') or {}).get('layers', ())
    if features or directory_layers:
        for code, subject, details in product_import_findings(
                repo, features, requires, feature_files, directory_layers=directory_layers):
            note(code, subject, **details)
    for code, feature, details in feature_mapping(
            repo, mapping, by_id, inventory=inventory, files=feature_files, core_areas=core_areas):
        note(code, feature, **details)
    for address, error in sorted((read_errors or {}).items()):
        note('resource.read_failed', address, error=error)
    findings.sort(key=lambda f: json.dumps(f, sort_keys=True, ensure_ascii=False))
    return {'schema': AUDIT_SCHEMA, 'commit': repo.commit,
            'model_version': mapping.get('model_version'),
            'design_owners': {d: {'kind': items[0][0], 'id': items[0][1]}
                              for d, items in sorted(designs.items()) if len(items) == 1},
            'system_designs': sorted(d for d, items in designs.items()
                                     if len(items) == 1 and items[0][0] == 'system'),
            'counts': {'modules': len(modules), 'designs': len(set(spec)), 'instructions': len(instructions),
                       'owners': len(used_owners), 'plans': len(plans), 'deviations': len(findings),
                       'external_references': len(external_references)},
            'by_code': dict(sorted(Counter(f['code'] for f in findings).items())),
            'audit_failed': bool(read_errors) or any(r['status'] == 'check_failed' for r in external_references),
            'feature_inventory': {'packages': sorted(features), 'core_areas': sorted(core_areas),
                                  'requires': {key: sorted(targets) for key, targets in sorted((requires or {}).items())}},
            'findings': findings, 'external_references': external_references}


def checkout_paths(root):
    """Read paths relative to the checkout root. Keep staged deletions visible."""
    try:
        status = subprocess.check_output(
            ['git', '-C', str(root), 'status', '--porcelain=v1', '--no-renames',
             '-z', '--untracked-files=all'], stderr=subprocess.PIPE)
    except (OSError, subprocess.CalledProcessError):
        return {'available': False}
    untracked, changes = [], []
    for entry in os.fsdecode(status).split('\0'):
        if not entry:
            continue
        path = entry[3:]
        if entry.startswith('?? '):
            untracked.append(path)
        else:
            file = root / path
            row = {'path': path, 'status': entry[:2], 'mtime_ns': None}
            try:
                stat = file.lstat()
                row['mtime_ns'] = stat.st_mtime_ns
                import pwd
                owner = pwd.getpwuid(stat.st_uid).pw_name
                if re.fullmatch(r'resident_[0-9a-f]{12}', owner):
                    row['resident_id'] = owner
            except (ImportError, KeyError, OSError):
                pass
            changes.append(row)
    return {'available': True, 'untracked_paths': sorted(untracked), 'untracked_count': len(untracked),
            'modified_paths': changes, 'modified_count': len(changes)}


def working_state(repo):
    """Observe both deployment checkouts independently of audit findings."""
    try:
        entries = registered_worktrees(repo.root).values()
        status = repo.git('status', '--porcelain', '-z', '--untracked-files=normal')
    except subprocess.CalledProcessError:
        return {}
    expected = {'refs/heads/dev', 'refs/heads/main'}
    extra = [e for e in entries if e.get('branch') not in expected]
    checkouts = {}
    roots = []
    for e in entries:
        if e.get('branch') in expected:
            dev = e['branch'] == 'refs/heads/dev'
            root = Path(e['worktree']).resolve()
            roots.append(root)
            checkouts['dev' if dev else 'release'] = checkout_paths(root)
    untracked = sorted(field[3:] for field in status.split('\0') if field.startswith('?? '))
    return {
        **checkouts,
        'worktrees': {
            'total': len(entries), 'extra': len(extra),
            'prunable': sum('prunable' in e for e in entries),
            'inside_checkout': sum(any(root in Path(e['worktree']).resolve().parents for root in roots)
                                   for e in extra),
            'extra_paths': sorted(e['worktree'] for e in extra),
        },
        'untracked': {'count': len(untracked), 'paths': untracked},
    }


def site_content(repo):
    """List Resident and Lineage IDs, account and site names, and host paths in shipped files.

    This only reports. The audit never blocks a release on it; the list shows what
    would not exist on another installation.
    """
    kinds = {kind: {'count': 0, 'files': {}} for kind in SITE_PATTERNS}
    scanned = 0
    this_script = Path(__file__).resolve().relative_to(ROOT).as_posix()
    for path in repo.scan_paths():
        if path == this_script or path == 'scripts/' + Path(__file__).name:
            continue
        try:
            text = repo.read(path)
        except (OSError, UnicodeDecodeError, subprocess.CalledProcessError):
            continue
        scanned += 1
        for kind, pattern in SITE_PATTERNS.items():
            found = [match for match in pattern.findall(text)
                     if match != SYSTEM_LINEAGE and not (kind == 'resident_or_lineage_id' and is_sample_id(match))]
            if found:
                kinds[kind]['count'] += len(found)
                kinds[kind]['files'][path] = len(found)
    return {'scanned_files': scanned, 'kinds': kinds}


def isa_client(resident_id):
    if os.environ.get('PORTAL_ISA_SOCKET'):
        from portal_script import isa
        return lambda name, arguments: isa(name, **arguments)
    if not resident_id:
        raise ValueError('--resident-id is required outside RunScript')
    from scripts.resident_hatg_instruction import execute, SCHEMA as ISA_SCHEMA
    return lambda name, arguments: execute(resident_id, {
        'schema': ISA_SCHEMA, 'instruction': name, 'arguments': arguments})['result']


def observe_followup_source(repo):
    report = {"deferred_callbacks": observe_callbacks(repo)}
    try:
        report["instruction_reconciliation"] = observe_reconciliation()
    except Exception as exc:
        report["instruction_reconciliation"] = {"unavailable": type(exc).__name__}
    return report


def run(repo, call):
    inputs = {name: repo.read(name) for name in ('SPEC.md', 'architecture/modules.yaml')}
    if repo.exists('IMPROVE.md'):
        inputs['IMPROVE.md'] = repo.read('IMPROVE.md')
    mapping = yaml.safe_load(inputs['architecture/modules.yaml'])
    evolution = None
    if repo.exists('architecture/evolution.yaml'):
        inputs['architecture/evolution.yaml'] = repo.read('architecture/evolution.yaml')
        evolution = yaml.safe_load(inputs['architecture/evolution.yaml'])
    spec = indexed_ids(inputs['SPEC.md'], 'decision')
    improve = indexed_ids(inputs['IMPROVE.md'], 'plan') if 'IMPROVE.md' in inputs else None
    addresses = sorted(set(spec) | {p['id'] for p in (evolution or {}).get('plans', [])})
    docs, versions, errors = {}, {}, {}

    def read(address):
        try:
            result = call('ReadResource', {'address': address})
            text = result['text']
            meta = metadata(text)
            if meta.get('kb_id') != address:
                raise ValueError('resource identity mismatch')
            if address in spec:
                meta = dict(meta, audit_body=text.split('\n---\n', 1)[1])
            content_version = (meta.get('version') or {}).get('number')
            return address, meta, {'version': str(content_version if content_version is not None else result['version']),
                                   'response_version': result['version'],
                                   'sha256': hashlib.sha256(text.encode()).hexdigest()}, ''
        except Exception as exc:
            # Do not echo response bodies or credentials into operational artifacts.
            return address, None, None, error_code(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for address, meta, version, error in pool.map(read, addresses):
            if error:
                errors[address] = error
            else:
                docs[address], versions[address] = meta, version
    instructions = call('ListInstructions', {'group': 'all', 'detail': True})['instructions']
    report = audit(repo, mapping, spec, improve, evolution, docs, instructions, errors,
                   resolve_resource=lambda address: call('ResolveResource', {'address': address}))
    if improve is None:
        report['audit_failed'] = True
        report['findings'].append({'code': 'input.missing', 'subject': 'IMPROVE.md'})
        report['counts']['deviations'] += 1
        report['by_code']['input.missing'] = 1
    if not repo.commit:
        report['segment_ownership'] = observe_segment_ownership()
    from scripts.portal_architecture_content import inspect_sources
    report['content_observations'] = inspect_sources(repo,
        (docs[key]['audit_body'] for key in spec if key in docs),
        {i.get('instruction') or i.get('name') for i in instructions})
    report['database_observations'] = observe_database(repo)
    observations = report['content_observations']
    for group, counts in observations['counts'].items():
        for rule, count in counts.items():
            if count:
                report['findings'].append({'code':'prose.'+rule, 'subject':group, 'count':count})
    for rule, count in {**observations['source_counts'],
                        'new_versioned_types':len(observations['added_versioned_types'])}.items():
        if count:
            report['findings'].append({'code':'source.'+rule, 'subject':'architecture', 'count':count})
    for rule in ('society.queued_outside_mailbox', 'society.residents_missing_route',
                 'society.closed_stewards_with_duty', 'society.missing_event_source',
                 'society.delivery_without_input', 'workbenches.generation_target_unknown',
                 'wall.read_state_without_project', 'wall.jobs_on_deleted_objects'):
        count = report['database_observations'].get('counts', {}).get(rule)
        if count:
            report['findings'].append({'code':'runtime.'+rule, 'subject':'database', 'count':count})
    invalid = report['database_observations'].get('followup_work', {}).get('business_tasks.deadline_before_creation')
    if invalid:
        report['findings'].append({'code':'runtime.deadline_before_creation','subject':'database','count':invalid})
    report['counts']['deviations'] = len(report['findings'])
    report['by_code'] = dict(Counter(item['code'] for item in report['findings']))
    report.update(observe_followup_source(repo))
    report['working_state'] = working_state(repo)
    report['site_content'] = site_content(repo)
    # A historical commit must use its own catalog. A current checkout can
    # verify ordinary instructions against the live catalog read above.
    names = None if repo.commit else {i.get('name') or i.get('instruction') for i in instructions}
    report['dependencies'] = observe_dependencies(repo, names)
    report['sources'] = {'files': {name: hashlib.sha256(text.encode()).hexdigest() for name, text in inputs.items()},
                         'resources': versions, 'instruction_catalog_sha256': hashlib.sha256(
                             json.dumps(instructions, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}
    if not repo.commit and any(repo.read(name) != text for name, text in inputs.items()):
        report['audit_failed'] = True
        report['findings'].append({'code': 'input.changed_during_audit', 'subject': 'working_tree'})
        report['counts']['deviations'] += 1
        report['by_code']['input.changed_during_audit'] = 1
    return report


def observe_segment_ownership():
    """Count live AgentData facts from one snapshot without changing the release gate."""
    from management_common.portal.database import portal_database

    try:
        with portal_database(schema="agent").readonly_snapshot() as connection:
            rows = connection.execute("""
                WITH candidates AS MATERIALIZED (
                SELECT s.segment_key, s.segment_type, s.execution_id FROM segments s
                WHERE NOT EXISTS (
                    SELECT FROM sequence_members m
                    WHERE m.segment_key=s.segment_key AND (
                        EXISTS (SELECT FROM sequences q JOIN agents a ON a.trace_sequence_key=q.sequence_key
                                WHERE q.tail_key=m.block_key)
                        OR EXISTS (SELECT FROM sequence_prefixes p JOIN agents a ON a.trace_sequence_key=p.sequence_key
                                   WHERE p.block_key=m.block_key AND m.ordinal >= p.block_first
                                   AND m.ordinal < p.block_first+p.member_count)))
                  AND NOT EXISTS (SELECT FROM segment_relations r WHERE r.source_segment_key=s.segment_key)
                  AND NOT EXISTS (SELECT FROM segment_relations r WHERE r.target_segment_key=s.segment_key)
                  AND coalesce(cardinality(s.compressed_source_keys), 0) = 0
                )
                SELECT s.segment_type, COALESCE(e.status, 'no_execution') AS execution_status,
                       count(*) AS count
                FROM candidates s LEFT JOIN executions e USING (execution_id)
                WHERE (SELECT true FROM segments compact WHERE compact.compressed_source_keys IS NOT NULL
                       AND compact.compressed_source_keys @> ARRAY[s.segment_key] LIMIT 1) IS NULL
                GROUP BY 1, 2 ORDER BY 1, 2
            """).fetchall()
            payloads = connection.execute("""
                SELECT count(*) AS count FROM payloads p WHERE NOT EXISTS
                  (SELECT 1 FROM segments s WHERE s.payload_key = p.payload_key)
            """).fetchone()
        return {'unowned_segments': sum(row['count'] for row in rows),
                'groups': [dict(row) for row in rows], 'unreferenced_payloads': payloads['count']}
    except Exception as exc:
        return {'error': type(exc).__name__}


def observe_dependencies(repo, instructions=None):
    try:
        return dependency_report(repo, module_name=module_name, import_cycles=import_cycles,
                                 instructions=instructions)
    except Exception as exc:
        # Diagnostic observations are independent of conformance and release.
        return {'source': {'commit': repo.commit, 'errors': [{'error': type(exc).__name__}]}, 'counts': {}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', type=Path, default=ROOT,
                        help='Source directory containing management_portal (code/ in a Portal checkout)')
    parser.add_argument('--commit', default='')
    parser.add_argument('--resident-id', default=read_product_env('PORTAL_RESIDENT_ID', ''))
    parser.add_argument('--output-dir', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--followup-source-only', action='store_true',
                       help='Report callback call sites and installed instruction reconciliation coverage')
    modes.add_argument('--database-only', action='store_true',
                       help='Write read-only database observations and source comparisons')
    modes.add_argument('--dependencies-only', action='store_true',
                        help='Write dependency observations using source declarations, without a live service')
    args = parser.parse_args(argv)
    input_fields = {}
    if os.environ.get('PORTAL_SCRIPT_INPUT'):
        from portal_script import inputs
        input_fields = inputs().get('arguments', {})
    commit = args.commit or input_fields.get('commit', '')
    artifacts = os.environ.get('PORTAL_SCRIPT_ARTIFACTS')
    destination = args.output_dir or (
        Path(artifacts) if artifacts else args.repo_root / 'test-results' / 'architecture-audit'
    )
    destination.mkdir(parents=True, exist_ok=True)
    if args.followup_source_only:
        report = observe_followup_source(Repository(args.repo_root, commit))
        filename = 'architecture-followup-source.json'
        (destination / filename).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'report': filename}))
        return 0
    if args.database_only:
        result = observe_database(Repository(args.repo_root, commit))
        filename = 'architecture-database.json'
        (destination / filename).write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({'report': filename, 'counts': result.get('counts', {}),
                          'unavailable': result['unavailable']}))
        return 0
    if args.dependencies_only:
        result = observe_dependencies(Repository(args.repo_root, commit))
        (destination / 'architecture-dependencies.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({'report': 'architecture-dependencies.json', 'source': result['source'],
                          'counts': result['counts']}))
        return 0 if result['counts'] else 2
    try:
        report = run(Repository(args.repo_root, commit), isa_client(args.resident_id))
    except Exception as exc:
        report = {'schema': AUDIT_SCHEMA, 'commit': commit,
                  'audit_failed': True, 'counts': {'deviations': 1},
                  'by_code': {'audit.failed': 1},
                  'findings': [{'code': 'audit.failed', 'subject': type(exc).__name__}]}
    (destination / 'architecture-audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    output = {'has_deviations': bool(report['counts']['deviations']), 'audit_failed': report['audit_failed'],
              'commit': commit, 'counts': report['counts'], 'by_code': report['by_code'],
              'dependencies': report.get('dependencies', {}).get('counts', {}),
              'site_content': {kind: {'count': value['count'], 'files': len(value['files'])}
                               for kind, value in report.get('site_content', {}).get('kinds', {}).items()},
              'working_state': {key: {name: value for name, value in section.items() if not name.endswith('paths')}
                                for key, section in report.get('working_state', {}).items()},
              'report': 'architecture-audit.json'}
    if os.environ.get('PORTAL_SCRIPT_OUTPUT'):
        from portal_script import set_output
        set_output(output)
    print(json.dumps(output, ensure_ascii=False))
    return 2 if report['audit_failed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
