"""Report-only analysis of Portal's runtime imports, storage calls and entry points."""
from __future__ import annotations

import ast
from collections import Counter, defaultdict, deque
import hashlib
from fnmatch import fnmatchcase
from importlib.util import resolve_name
from pathlib import PurePosixPath
import re

from scripts.portal_architecture_http import HttpInventory, function_name, string


RESOURCE_INTERNALS = {
    'semantic_search_jobs', 'google_cloud_devices', 'principal_favorites',
    'creation', 'project_registry', 'collaboration_registry', 'workspace_seed',
}
# Owner APIs that intentionally participate in the caller's database snapshot.
# An unlisted method on the same module still needs review.
TRANSACTION_INTERFACES = {
    'management_portal.execution.transaction_facts': {
        'execution_facts', 'input_facts', 'handoff_facts', 'lock_execution_status',
        'has_chat_occurrence', 'admitted_inputs', 'appended_input_sources',
        'execution_input_work_states', 'has_input_execution', 'input_work_states',
        'chat_final_replies_many', 'chat_delivery', 'pending_tool_slots', 'RetryInputs',
    },
    'management_portal.resources.workspace.dependencies': {
        'require_active_workspaces',
    },
}


def storage_site(source, target, line, kind, name):
    contract = TRANSACTION_INTERFACES.get(target)
    access = 'review'
    if owner(source) == 'society_service' and contract:
        if kind == 'import':
            access = 'owner_interface_import'
        elif name in contract:
            access = 'owner_transaction_interface'
    return dict(module=source, line=line, kind=kind, name=name, access=access)


WRITE_VERBS = set('add adopt append apply archive begin cancel claim clear commit create delete drop enqueue '
                  'ensure finish grant insert install mark merge migrate move patch persist project prune publish '
                  'put record register release remove rename replace reset revoke save set submit sync touch '
                  'unregister update upsert write writer'.split())
READ_VERBS = set('all count describe discover exists fetch find get has inspect is list load lookup query read '
                 'resolve search select snapshot'.split())
REFERENCE = re.compile(r'(?<![\w.])(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*')
CONFIG = {'.toml', '.cfg', '.ini', '.json', '.service', '.yaml', '.yml', '.sh'}
CONFIG_NAMES = {'package.json', 'pyproject.toml', 'setup.cfg', 'entry_points.txt', 'setup.py'}


def owner(module):
    parts = module.split('.')
    if parts[0] != 'management_portal' or len(parts) < 2:
        return parts[0]
    if len(parts) >= 3 and (parts[1] == 'features' or parts[1:3] == ['execution', 'agent_data']):
        return '.'.join(parts[1:3])
    return parts[1]


def storage_module(module):
    leaf = module.rsplit('.', 1)[-1]
    return (module in TRANSACTION_INTERFACES or leaf in {'store', 'storage', 'database'} or leaf.endswith(('_store', '_storage', '_database'))
            or (module.startswith('management_portal.resources.') and leaf in RESOURCE_INTERNALS))


def runtime_gate(node, guards, typing):
    """Return True for a TYPE_CHECKING condition and False for its negation."""
    if isinstance(node, ast.Name) and node.id in guards:
        return True
    if isinstance(node, ast.Attribute) and node.attr == 'TYPE_CHECKING' and function_name(node.value) in typing:
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = runtime_gate(node.operand, guards, typing)
        return None if inner is None else not inner
    if isinstance(node, ast.BoolOp):
        values = [runtime_gate(item, guards, typing) for item in node.values]
        if isinstance(node.op, ast.And) and True in values:
            return True  # A conjunct is false at runtime.
        if isinstance(node.op, ast.Or) and False in values:
            return False  # A disjunct is true at runtime.
    return None


def spelling(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = spelling(node.value)
        return base + '.' + node.attr if base else ''
    return ''


def verb(method):
    name = method.lstrip('_').split('_', 1)[0]
    if name in WRITE_VERBS:
        return 'write'
    if name in READ_VERBS:
        return 'read'
    return 'other'


# These are review sites, not proof of a remote hop. The selected service
# can be local. Keep this independent of import graph and ownership metrics.
DATABASE_SCOPES = {'transaction', 'atomic_transaction', 'writer', 'read_current', 'read_transaction', 'read'}
STATE_SCOPES = {
    'state_lock', 'resident_lock', 'resident_locks', 'resident_deletion_locks',
    'resident_conversation_lock', 'protocol_scope', 'catalog_lock', 'advisory_lock',
}
GUARDED_SCOPES = DATABASE_SCOPES | STATE_SCOPES
SERVICE_PORTS = (
    'management_portal.society_service.domain_ports.execution_port.',
    'management_portal.society_service.execution_client.',
    'management_portal.society_service.resource_client.',
)
RPC_CLIENTS = {
    'management_common.service_rpc.exchange',
    'management_portal.hatg.isa_client.call',
    'management_portal.hatg.socket_rpc.call_remote',
    'management_portal.hatg.socket_rpc.stream_remote',
    'management_portal.hatg.socket_rpc.release_recovery_remote',
}
SERVICE_FACTORIES = {
    'management_portal.execution.service_client.get_execution_service',
    'management_portal.resources.runtime.get_resource_service',
    'management_portal.society_service.service_access.get_society_service',
}


class SourceVisitor(ast.NodeVisitor):
    """Visit each runtime import in its lexical scope. No product modules are loaded."""

    def __init__(self, index, module, path):
        self.index = index
        self.path = path
        self.module = module
        self.package = module if path.endswith('/__init__.py') else module.rpartition('.')[0]
        self.deferred = 0
        self.database_scope = None
        self.bindings = {}
        self.guards = set()
        self.typing = set()

    def reference(self, target):
        if target != self.module and target in self.index.modules:
            self.index.referenced.add(target)

    def imported(self, target, line):
        self.reference(target)
        if target == self.module:
            return
        if self.module in self.index.all_edges and target in self.index.all_edges:
            self.index.all_edges[self.module].add(target)
            self.index.import_lines.setdefault((self.module, target, bool(self.deferred)), line)
            if not self.deferred:
                self.index.top_edges[self.module].add(target)
        if self.module in self.index.modules and target in self.index.stores and owner(target) != owner(self.module):
            self.index.access(self.module, target, line, 'import', '')

    def visit_Import(self, node):
        for alias in node.names:
            first = alias.name.split('.')[0]
            self.bindings[alias.asname or first] = alias.name if alias.asname else first
            self.imported(alias.name, node.lineno)
            if alias.name in {'typing', 'typing_extensions'}:
                self.typing.add(alias.asname or alias.name)

    def visit_ImportFrom(self, node):
        base = self.resolved('.' * node.level + (node.module or ''))
        for alias in node.names:
            qualified = f'{base}.{alias.name}'
            self.bindings[alias.asname or alias.name] = qualified
            self.imported(qualified if qualified in self.index.modules else base, node.lineno)
            if base in {'typing', 'typing_extensions'} and alias.name == 'TYPE_CHECKING':
                self.guards.add(alias.asname or alias.name)

    def resolved(self, name):
        if not name.startswith('.'):
            return name
        try:
            return resolve_name(name, self.package)
        except (ValueError, ImportError):
            return ''

    def visit_If(self, node):
        gate = runtime_gate(node.test, self.guards, self.typing)
        if gate is None:
            self.generic_visit(node)
        else:
            for stmt in node.orelse if gate else node.body:
                self.visit(stmt)

    def visit_ClassDef(self, node):
        outer = self.bindings
        self.bindings = outer.copy()
        self.generic_visit(node)
        self.bindings = outer

    def visit_FunctionDef(self, node):
        outer = self.bindings
        guards, typing = self.guards, self.typing
        self.guards, self.typing = guards.copy(), typing.copy()
        self.bindings = outer.copy()
        for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
            annotation = self.qualified(arg.annotation)
            self.bindings[arg.arg] = annotation
        scope, self.database_scope = self.database_scope, None
        self.deferred += 1
        self.generic_visit(node)
        self.deferred -= 1
        self.database_scope = scope
        if node.name == '__init__':
            outer.update((k, v) for k, v in self.bindings.items() if k.startswith('self.'))
        self.bindings = outer
        self.guards, self.typing = guards, typing

    visit_AsyncFunctionDef = visit_FunctionDef

    def qualified(self, node):
        if isinstance(node, ast.Call):
            name = self.qualified(node.func)
            leaf = name.rsplit('.', 1)[-1]
            # Most reads return application data, not another storage handle.
            if (leaf[:1].isupper() or leaf in {'writer', 'reader'} or
                    (leaf.startswith('get_') and leaf.endswith(('_store', '_storage', '_database')))):
                return name
            return ''
        dotted = spelling(node)
        if dotted in self.bindings:
            return self.bindings[dotted]
        if isinstance(node, ast.Attribute):
            base = self.qualified(node.value)
            if base:
                return base + '.' + node.attr
        return dotted

    def visit_Assign(self, node):
        self.visit(node.value)
        value = self.qualified(node.value)
        for target in node.targets:
            name = spelling(target)
            if name:
                self.bindings[name] = value
                if name == 'self.agent_data':
                    self.index.agent_data_types[self.package].add(self.index.store_for(value))

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        name = spelling(node.target)
        if name:
            self.bindings[name] = self.qualified(node.annotation) or self.qualified(node.value)

    def visit_Lambda(self, node):
        self.visit(node.args)
        scope, self.database_scope = self.database_scope, None
        self.visit(node.body)
        self.database_scope = scope

    def visit_With(self, node):
        outer = self.database_scope
        for item in node.items:
            self.visit(item.context_expr)
            expr = item.context_expr
            if isinstance(expr, ast.Call) and function_name(expr.func) in GUARDED_SCOPES:
                self.database_scope = (expr.lineno, function_name(expr.func))
            if name := spelling(item.optional_vars):
                self.bindings[name] = self.qualified(item.context_expr)
        for statement in node.body:
            self.visit(statement)
        self.database_scope = outer

    visit_AsyncWith = visit_With

    def review_rpc(self, node, name):
        callee = name
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
            factory = self.qualified(node.func.value.func)
            if factory in SERVICE_FACTORIES:
                callee = f'{factory}().{node.func.attr}'
        line, context = self.database_scope
        if name in RPC_CLIENTS or callee != name or name.startswith(SERVICE_PORTS):
            sites = self.index.transaction_calls
        elif name in {'open', 'io.open', 'os.listdir', 'os.scandir', 'os.stat', 'os.walk'} or name.rsplit('.', 1)[-1] in {
            'read_bytes', 'read_text', 'write_bytes', 'write_text', 'iterdir', 'rglob',
        }:
            sites = self.index.file_calls
        else:
            return
        sites.append(dict(module=self.module, line=node.lineno, context=context, context_line=line, callee=callee))

    def visit_Call(self, node):
        loader = function_name(node.func)
        if node.args and loader in {'import_module', '__import__'}:
            target = node.args[0]
            if isinstance(target, ast.BinOp) and isinstance(target.op, ast.Add):
                prefix = string(target.left)
                if prefix.startswith(('management_portal.', 'management_common.')) and prefix.endswith('_'):
                    for name in self.index.modules:
                        if name.startswith(prefix):
                            self.reference(name)
        if (node.args and loader in {'glob', 'rglob'} and (pattern := string(node.args[0]))
                and re.fullmatch(r'[a-zA-Z_]\w*\.py', pattern.rsplit('/', 1)[-1])):
            for name, path in self.index.modules.items():
                if fnmatchcase(path, '*/' + pattern):
                    self.reference(name)
        if self.module in self.index.modules:
            name = self.qualified(node.func)
            if self.database_scope:
                self.review_rpc(node, name)
            target = self.index.store_for(name)
            if target and owner(target) != owner(self.module):
                method = name.rsplit('.', 1)[-1]
                self.index.access(self.module, target, node.lineno, verb(method), method)
            elif isinstance(node.func, ast.Attribute) and spelling(node.func.value) == 'repository.agent_data':
                # Domain helper arguments can be unannotated. Report the separately
                # inferred calls only when the package declares a unique storage type.
                self.index.injected.append((self.package, self.module, node.lineno, node.func.attr))
        self.generic_visit(node)

    def visit_Constant(self, node):
        if not isinstance(node.value, str) or '\n' in node.value:
            return
        value = node.value.split(':', 1)[0]
        if value.endswith('.py'):
            self.reference(self.index.script_paths.get(value.removeprefix('code/').lstrip('./')))
        elif re.fullmatch(r'\.*[\w.]+', value):
            self.reference(self.index.module_for(self.resolved(value)))

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.Div) and string(node.right).endswith('.py'):
            path = string(node.right)
            base = node.left
            while isinstance(base, ast.BinOp) and isinstance(base.op, ast.Div) and string(base.right):
                path = string(base.right) + '/' + path
                base = base.left
            self.reference(self.index.script_paths.get(path))
        self.generic_visit(node)

    def visit_JoinedStr(self, node):
        values = []
        for piece in node.values:
            if isinstance(piece, ast.Constant):
                values.append(piece.value)
            elif isinstance(piece, ast.FormattedValue) and spelling(piece.value) in {'__name__', '__package__'}:
                values.append(self.module if spelling(piece.value) == '__name__' else self.package)
            else:
                break
        else:
            self.reference(''.join(values))


class DependencyIndex:
    def __init__(self, modules):
        self.modules = modules
        plain = sorted(m for m, p in modules.items() if not p.endswith('/__init__.py'))
        self.top_edges = {m: set() for m in plain}
        self.all_edges = {m: set() for m in plain}
        self.import_lines = {}
        self.stores = {m for m in modules if storage_module(m)}
        self.referenced = set()
        self.transaction_calls = []
        self.file_calls = []
        self.sites = defaultdict(set)
        self.injected = []
        self.agent_data_types = defaultdict(set)
        self.script_paths = {}
        for module, path in modules.items():
            parts = path.split('/')
            for start in range(len(parts)):
                suffix = '/'.join(parts[start:])
                self.script_paths[suffix] = module if suffix not in self.script_paths else None

    def store_for(self, dotted):
        while dotted:
            if dotted in self.stores:
                return dotted
            dotted = dotted.rpartition('.')[0]
        return ''

    def module_for(self, qualified):
        # A package manifest can name the callable/class inside a module.
        while qualified:
            if qualified in self.modules:
                return qualified
            qualified = qualified.rpartition('.')[0]
        return ''

    def access(self, module, target, line, kind, method):
        self.sites[owner(module), owner(target), target].add((module, line, kind, method))

    def storage(self):
        for package, module, line, method in self.injected:
            types = self.agent_data_types[package]
            if len(types) == 1 and (target := next(iter(types))) and owner(target) != owner(module):
                self.access(module, target, line, 'inferred_' + verb(method), method)
        return [
            {'caller': caller, 'owner': target, 'module': module,
             'sources': sorted({src for src, _, _, _ in sites}),
             'read_methods': sorted({name for _, _, kind, name in sites if kind in {'read', 'inferred_read'}}),
             'write_methods': sorted({name for _, _, kind, name in sites if kind in {'write', 'inferred_write'}}),
             'sites': [storage_site(src, module, line, kind, name) for src, line, kind, name in sorted(sites)]}
            for (caller, target, module), sites in sorted(self.sites.items())
        ]

    def config(self, source):
        for value in REFERENCE.findall(source):
            if module := self.module_for(value):
                self.referenced.add(module)
        for path in re.findall(r'[\w./-]+\.py\b', source):
            if target := self.script_paths.get(path.removeprefix('code/').lstrip('./')):
                self.referenced.add(target)


def cycle_example(index, graph, members):
    """One shortest return path through the first member, with actual import sites."""
    start = min(members)
    queue = deque([start])
    parent = {start: None}
    while queue:
        source = queue.popleft()
        if start in graph[source]:
            chain = [source]
            while chain[-1] != start:
                chain.append(parent[chain[-1]])
            chain.reverse()
            chain.append(start)
            example = []
            for a, b in zip(chain, chain[1:]):
                local = b not in index.top_edges[a]
                example.append(dict(path=index.modules[a], line=index.import_lines[a, b, local],
                                    target=b, deferred=local))
            return example
        for target in sorted(graph[source] & members):
            if target not in parent:
                parent[target] = source
                queue.append(target)
    raise ValueError(f'No cycle through {start}')


def dependency_report(repo, *, module_name, import_cycles, instructions=None):
    """Measure one source snapshot. Findings never enter the release deviation count."""
    paths = set(repo.scan_paths(extra_suffixes=('.ts', '.tsx', '.jsx', '.cfg', '.ini', '.txt'), root_files=CONFIG_NAMES))
    mode, sources = repo.layering_sources()
    sources = [p for p in sources if 'tests' not in PurePosixPath(p).parts]
    sources = set(sources)
    if not sources:
        return {
            'source': {'mode': mode, 'commit': repo.commit, 'modules': 0,
                       'errors': [{'error': 'no_product_sources',
                                   'message': 'Point --repo-root at the source directory containing management_portal.'}]},
            'counts': {},
        }
    modules = {module_name(p): p for p in sources}
    index = DependencyIndex(modules)
    http = HttpInventory(instructions)
    errors = []
    digest = hashlib.sha256()
    for path in sorted(paths | sources):
        parts = PurePosixPath(path)
        is_python = path in sources or (path.startswith('scripts/') and parts.suffix == '.py')
        is_page = parts.suffix in {'.js', '.mjs', '.html', '.ts', '.tsx', '.jsx'} and path.startswith('management_portal/')
        is_config = (parts.name in CONFIG_NAMES or 'resource_types' in parts.parts or
                     (path.startswith(('config/', 'systemd/', 'scripts/', 'distribution/')) and parts.suffix in CONFIG))
        if not (is_python or is_page or is_config):
            continue
        try:
            data = repo.read_source_bytes(path)
            digest.update(path.encode() + b'\0' + hashlib.sha256(data).digest())
            if is_python:
                tree = ast.parse(data, filename=path)
                SourceVisitor(index, module_name(path), path).visit(tree)
                if path.startswith('management_portal/') and (
                    b'RouteDefinition' in data or b'_principal_route' in data or '/hatg/catalog/' in path
                    or path.endswith(('/feature.py', '/tool_declarations.py', '/tools.py', '/wall/backend.py'))
                ):
                    http.python(path, tree)
            elif is_page:
                http.page(path, data.decode())
            if is_config:
                index.config(data.decode())
        except (OSError, SyntaxError, UnicodeError) as error:
            errors.append({'path': path, 'error': type(error).__name__})

    def cycles(graph):
        groups = sorted(import_cycles(graph), key=lambda group: (-len(group), group))
        sizes = []
        for group in groups:
            members = set(group)
            only_local = sum(len((graph[m] - index.top_edges[m]) & members) for m in group)
            sizes.append({'first_module': group[0], 'size': len(group),
                          'example': cycle_example(index, graph, members),
                          'by_owner': dict(sorted(Counter(map(owner, group)).items())),
                          'local_only_internal_edges': only_local})
        return dict(groups=groups, sizes=sizes, edges=sum(map(len, graph.values())), modules_in_cycles=sum(map(len, groups)),
                    largest=len(groups[0]) if groups else 0)

    top, all_runtime = cycles(index.top_edges), cycles(index.all_edges)
    storage, unused, duplicate = index.storage(), sorted(index.all_edges.keys() - index.referenced), http.report()
    return {'source': {'mode': mode, 'commit': repo.commit, 'sha256': digest.hexdigest(),
                       'modules': len(modules), 'non_package_modules': len(index.all_edges), 'errors': errors},
            'transaction_calls': sorted(index.transaction_calls, key=lambda row: (row['module'], row['line'])),
            'file_calls': sorted(index.file_calls, key=lambda row: (row['module'], row['line'])),
            'counts': {'guarded_file_candidates': len(index.file_calls),
                       'transaction_call_candidates': len(index.transaction_calls),
                       'cross_owner_storage_groups': len(storage),
                       'storage_groups_with_writes': sum(bool(row['write_methods']) for row in storage),
                       'duplicate_http_routes': len(duplicate), 'unreferenced_candidates': len(unused),
                       'top_level_sccs': len(top['groups']), 'largest_top_level_scc': top['largest'],
                       'all_runtime_sccs': len(all_runtime['groups']), 'largest_runtime_scc': all_runtime['largest']},
            'instruction_catalog': 'source' if instructions is None else 'live',
            'cross_owner_storage': storage, 'duplicate_http_routes': duplicate,
            'cycles': {'top_level': top, 'including_local': all_runtime}, 'unreferenced_candidates': unused}
