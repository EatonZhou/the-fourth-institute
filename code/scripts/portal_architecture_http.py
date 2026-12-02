"""Static evidence for parallel HTTP and instruction entry points.

An HTTP spelling cannot prove equivalence to an instruction. These pairs are
the operations whose equivalence was reviewed; a row also needs a real route
declaration and a catalog declaration in the inspected source or service.
"""
from __future__ import annotations

import ast
from collections import defaultdict
import re


# Keep method in the key: a read of proxy settings is not an update.
EQUIVALENTS = {
    'GET /api/admin/access-control': 'GetPortalAccessControl',
    'GET /api/admin/network': 'GetPortalNetworkSettings',
    'POST /api/admin/network': 'UpdatePortalNetworkProxy',
    'GET /api/admin/instances': 'ListPortalInstances',
    'POST /api/admin/instances': 'SubmitPortalInstanceAction',
    'GET /api/admin/paths': 'GetPortalDataDirectories',
    'GET /api/admin/paths/usage': 'MeasurePortalDataDirectory',
    'POST /api/admin/paths': 'SubmitPortalDataAreaMove',
    'GET /api/admin/paths/operation': 'GetPortalInstanceOperation',
    'GET /api/admin/wall-scheduling': 'GetPortalWallScheduling',
    'POST /api/admin/wall-scheduling': 'SetPortalWallScheduling',
    'GET /api/admin/feature-switch': 'GetPortalFeatureSwitch',
    'POST /api/admin/feature-switch': 'SetPortalFeatureSwitch',
    'POST /api/agent-status/refresh': 'RefreshAgentStatusSummary',
    'POST /api/agent-status/usage/refresh': 'GetAgentUsageSummary',
    'GET /knowledge/api/archive/jobs': 'ListKnowledgeArchives',
    'GET /knowledge/api/archive/job': 'GetKnowledgeArchive',
    'POST /knowledge/api/archive/create': 'CreateKnowledgeArchive',
    'POST /knowledge/api/archive/chat': 'SendKnowledgeArchiveMessage',
    'POST /knowledge/api/archive/candidates': 'UpdateArchiveCandidates',
    'POST /knowledge/api/archive/drafts': 'GenerateArchiveDrafts',
    'POST /knowledge/api/archive/draft/save': 'SaveArchiveDraft',
    'POST /knowledge/api/archive/apply': 'ApplyArchiveDrafts',
    'POST /knowledge/api/archive/delete': 'DeleteKnowledgeArchive',
    'GET /knowledge/api/semantic-searches': 'ListCatalogSemanticSearches',
    'POST /knowledge/api/detail/save': 'SaveKnowledgeDetail',
    'POST /knowledge/api/detail/delete': 'DeleteKnowledgeDetail',
    'POST /knowledge/api/item-chat/prepare': 'PrepareKnowledgeChat',
}

for prefix in ('/knowledge/api', '/paper/api'):
    for action in ('start', 'refresh', 'delete'):
        EQUIVALENTS[f'POST {prefix}/semantic-search/{action}'] = f'{action.title()}CatalogSemanticSearch'

BUILTINS = {
    'GET /api/wall/projects': 'ListWallProjects',
    'GET /api/wall/board': 'GetWallBoard',
    'GET /api/wall/block': 'GetWallBlock',
    'GET /api/wall/test-binding': 'GetWallTestBinding',
    'GET /api/wall/source': 'GetWallSource',
    'GET /api/wall/semantic-searches': 'ListWallSearches',
    'POST /api/wall/documentation/preview': 'PreviewWallDocumentation',
    'POST /api/wall/semantic-search/start': 'StartWallSearch',
    'POST /api/wall/semantic-search/refresh': 'RefreshWallSearch',
    'POST /api/wall/semantic-search/delete': 'DeleteWallSearch',
    'POST /api/wall/register': 'RegisterWallProject',
    'POST /api/wall/unregister': 'UnregisterWallProject',
    'POST /api/wall/create': 'CreateWallBlock',
    'POST /api/wall/edit': 'UpdateWallBlock',
    'POST /api/wall/action': 'ApplyWallAction',
    'POST /api/wall/automation': 'UpdateWallAutomation',
    'POST /api/wall/read': 'MarkWallBlockRead',
    'POST /api/wall/review': 'SetWallBlockReviewed',
    'POST /paper/api/collector/start': 'StartPaperCollection',
    'POST /paper/api/collector/delete': 'DeletePaperCollectionJob',
    'POST /paper/api/deep-read/start': 'StartPaperDeepRead',
    'POST /paper/api/deep-read/recover': 'RecoverPaperDeepRead',
    'POST /paper/api/deep-read/provenance': 'RefreshPaperDeepReadProvenance',
}
REVIEWED = EQUIVALENTS | BUILTINS
PATHS = {key.split(' ', 1)[1] for key in REVIEWED}
PAGE_PATH = re.compile(r"""['"`](?:GET |POST )?(/(?:api|knowledge/api|paper/api)/[\w/-]*)""")
NAME = re.compile(r'[A-Z][A-Za-z]+\Z')


def string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ''


def function_name(node):
    return getattr(node, 'id', '') or getattr(node, 'attr', '')


class HttpInventory:
    def __init__(self, instructions=None):
        self.catalog = set() if instructions is None else set(instructions)
        self.use_source_catalog = instructions is None
        self.tools = set()
        self.tool_catalogs = set()
        self.routes = {}
        self.wall_prefixes = set()
        self.wall_dispatch = {}
        self.pages = defaultdict(set)

    def python(self, path, tree):
        if path.startswith('management_portal/features/') and path.endswith('/feature.py'):
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values):
                        if string(key) == 'tools.declarations':
                            self.tool_catalogs.add(string(value).split(':')[0].replace('.', '/') + '.py')
        if '/hatg/catalog/' in path and self.use_source_catalog:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    names = list(node.args[:1]) + [kw.value for kw in node.keywords if kw.arg == 'name']
                    self.catalog.update(string(value) for value in names if NAME.fullmatch(string(value)))
        if path.endswith(('/tools.py', '/tool_declarations.py')) and '/features/' in path:
            owner = path.split('/features/', 1)[1].split('/', 1)[0]
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) and any(
                    function_name(a) in {'PAGE_READS', 'PAGE_WRITES'} for a in node.targets
                ):
                    values = node.value.keys
                elif isinstance(node, ast.Call) and function_name(node.func) == 'capability':
                    values = node.args[:1]
                elif isinstance(node, ast.Call) and any(k.arg == 'tool' and string(k.value) == owner for k in node.keywords):
                    values = [k.value for k in node.keywords if k.arg == 'name']
                else:
                    continue
                self.tools.update((path, owner, string(value)) for value in values if NAME.fullmatch(string(value)))

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and function_name(node.func) in {'RouteDefinition', '_principal_route'}:
                if len(node.args) < 2:
                    continue
                method, url = map(string, node.args[:2])
                if url == '/api/wall/' and any(k.arg == 'match' and string(k.value) == 'prefix' for k in node.keywords):
                    self.wall_prefixes.add(method)
                key = f'{method} {url}'
                if key in REVIEWED:
                    self.routes[key] = (path, node.lineno)
            # Paper constructs RouteDefinition from its (method, relative path, handler) table.
            if path.endswith('/features/paper/http.py') and isinstance(node, ast.Tuple) and len(node.elts) == 3:
                method, url = map(string, node.elts[:2])
                key = f'{method} /paper/api/{url}'
                if key in REVIEWED:
                    self.routes[key] = (path, node.lineno)
        if path.endswith('/features/wall/backend.py'):
            self._wall_handlers(path, tree)

    def _wall_handlers(self, path, tree):
        for handler in tree.body:
            if not isinstance(handler, ast.FunctionDef) or handler.name not in {'handle_get', 'handle_post'}:
                continue
            method = handler.name.removeprefix('handle_').upper()
            for node in ast.walk(handler):
                if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
                    urls = [string(node.comparators[0])]
                elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                    name = function_name(node.targets[0])
                    if name not in {'handlers', 'actions'}:
                        continue
                    prefix = '/api/wall/semantic-search/' if name == 'actions' else '/api/wall/'
                    urls = [prefix + string(k) for k in node.value.keys]
                else:
                    continue
                for url in urls:
                    key = f'{method} {url}'
                    if key in BUILTINS:
                        self.wall_dispatch[key] = (path, node.lineno)

    def page(self, path, source):
        # A literal used as a URL in a template, link, request wrapper or configuration
        # may reach the server. Variable suffixes conservatively retain a route family.
        for hit in PAGE_PATH.finditer(source):
            url = hit.group(1)
            if url in PATHS:
                self.pages[url].add(path)
            tail = source[hit.end():hit.end() + 64]
            if tail.startswith('${') or re.match(r"""['"`]\s*\+""", tail):
                for candidate in PATHS:
                    if candidate.startswith(url):
                        self.pages[candidate].add(path)

    def report(self):
        installed_tools = {(owner, op) for path, owner, op in self.tools if path in self.tool_catalogs}
        for key, location in self.wall_dispatch.items():
            if key.split(' ', 1)[0] in self.wall_prefixes:
                self.routes[key] = location
        duplicates = []
        for key, (path, line) in sorted(self.routes.items()):
            method, url = key.split(' ', 1)
            operation = REVIEWED[key]
            owner = 'wall' if url.startswith('/api/wall/') else 'paper'
            present = (owner, operation) in installed_tools if key in BUILTINS else operation in self.catalog
            if present and not self.pages.get(url):
                row = dict(method=method, path=url, operation=operation, source=path, line=line,
                           surface=f'builtin:{owner}' if key in BUILTINS else 'instruction')
                if key == 'POST /api/agent-status/usage/refresh':
                    row['arguments'] = {'refresh': True}
                duplicates.append(row)
        return duplicates
