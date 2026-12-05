"""Inspect documentation and selected prompt fields locally. Never report their values."""
from collections import Counter
from pathlib import Path
from ast import parse, ClassDef, walk
from functools import lru_cache
import subprocess
import os
import re

from management_common.instance.manifest import current_instance
from management_common.portal.database import _database_schema, portal_database

TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Z][a-z]+(?:[A-Z][A-Za-z0-9]*)+\b", re.ASCII)
VERB = re.compile(r'^[A-Z][a-z]+(?=[A-Z])')
REMOVED_VERBS = {'Open','Prepare','Create','Update','Delete','Move','Set','Install','Run','Relay'}
NON_TABLES = {
    'permission.records', 'paper.conversations', 'research_map.digest_until', 'templates.create_family',
    'telepus.service_unavailable', 'telepus.service_missing','telepus.service_control_failed',
    'telepus.service_control_incomplete',
}
CODE = re.compile(r"`([a-zA-Z_][\w./-]+)`")
PATH = re.compile(r"(?<![\w-])((?:tests|scripts|management_common|management_portal|core_skills|knowledge_board_lan|skill_board_lan)/[\w./-]+\.(?:py|js|md|mjs|sh))\b")
DATE = re.compile(r"\b20\d\d[-年](?:0?[1-9]|1[0-2])[-月](?:0?[1-9]|[12]\d|3[01])(?:日|\b)")
RETIRED = set("""active_scheme scheme_merges automation run_inputs agent_store_meta installed_builtins
service_run_fences workspace_registrants project_lineage_entries pending_event_deliveries
resident_lifecycle_operations resident_delivery_work weixin_messages outbound_queue audit_events
event_source_progress component_work family_relays resident_execution_release_work trigger_path_step_edges
trigger_path_execution_links work_summary_layers resident_execution_configuration registry_documents review_jobs
callback_tokens delivered_messages build_reports user_preferences registry_meta effect_recovery_cleanup
lineage_observation_targets resident_derivations subscription_observations""".split()) - {"automation"}
PRODUCTS = {"OpenAI", "OpenSSH", "OpenCode", "OpenAPI", "OpenID", "OpenSSL", "RuntimeError",
            "RunScript", "ReadOnly", "SQLite", "DeleteKey", "RuntimeWarning", "SyncTeX", "PreviewDocument", "KeepAlive", "PreviewRequest", "RestartSec", "OpenAlex", "OpenProcess", "RunAtLoad", "TriggerPath", "RunPlan"}
SITE = re.compile(r"(?<![\w-])(?:weihao|lukai|dirtybase|dirty-base)(?![\w-])", re.I)
WIKI = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/wiki(?:/[\w%./-]*)?")
TAG = re.compile(r"\btfi\.[a-z][\w.-]*?\.v[1-9][0-9]*\b")


ABSOLUTE_CLIENT = re.compile(r"(?<![\w/}.])(/(?:[\w.-]+/)+(?:resident_)?hatg_instruction\.py)\b")
DELETION_DATE = re.compile(r"已于\s*\d{1,2}月\d{1,2}日.{0,12}(?:删除|废弃|移除)")


def inspect_text(text, *, names, tables, exists, published, clients=(), verbs=None, task_kinds=()):
    counts = Counter()
    if verbs is None:
        verbs = REMOVED_VERBS | {m[0] for name in names if (m := VERB.match(name))}
    for token in TOKEN.findall(text):
        if VERB.match(token)[0] not in verbs:
            continue
        if token not in names and token not in PRODUCTS:
            counts['unknown_instruction'] += 1
    for match in CODE.finditer(text):
        value = match[1]
        schema, _, name = value.partition('.')
        table_context = bool(re.search(r'(?:数据表|(?<![列报时目映])表|FROM|JOIN)\s*$', text[max(0,match.start()-12):match.start()]))
        table_context |= bool(re.match(r'\s*表(?!示|达|单|格|现)', text[match.end():match.end()+6]))
        if (schema in tables and name.islower() and name.isidentifier() and name not in tables[schema]
                and name not in {'pdf','yaml','md','js','py','json'} and value not in NON_TABLES and value not in task_kinds
                or not name and (value in RETIRED or table_context)
                and not any(value in relations for relations in tables.values())):
            counts['unknown_table'] += 1
    for path in PATH.findall(text):
        if not exists(path):
            counts['missing_path'] += 1
    for path in ABSOLUTE_CLIENT.findall(text):
        if path not in clients:
            counts['missing_client'] += 1
    if published:
        counts['dated_prose'] += len(DELETION_DATE.findall(text))
        counts['dated_prose'] += len(DATE.findall(text))
        counts['site_or_person'] += len(SITE.findall(WIKI.sub('', text)))
    return +counts


def markdown_files(directory):
    if directory.is_symlink() or not directory.is_dir():
        return
    for root, dirs, files in os.walk(directory):
        base = Path(root)
        dirs[:] = [d for d in dirs if not d.startswith('.') and d not in {'node_modules','__pycache__'}
                   and not (base/d).is_symlink()]
        for name in files:
            path = base/name
            if path.suffix.lower()=='.md' and not path.is_symlink() and path.is_file():
                yield path


def node_folders(instance):
    def children(root, pattern):
        if root.is_dir() and not root.is_symlink():
            yield from (p for p in root.glob(pattern) if not p.is_symlink() and p.is_dir())
    parents = [instance.area('lineages')]
    parents.extend(p/'agents' for p in children(instance.area('projects'), '*'))
    for parent in parents:
        for lineage in children(parent, 'lineage_*'):
            yield 'lineage', lineage
            for resident in children(lineage/'residents', 'resident_*'):
                yield 'resident', resident


def inotify_watches(proc=Path('/proc')):
    watches, inaccessible = {}, 0
    for directory in proc.iterdir():
        if not directory.name.isdecimal():
            continue
        count = 0
        try:
            for fd in (directory/'fd').iterdir():
                try:
                    if os.readlink(fd) == 'anon_inode:inotify':
                        info = (directory/'fdinfo'/fd.name).read_bytes()
                        count += sum(line.startswith(b'inotify wd:') for line in info.splitlines())
                except FileNotFoundError:
                    continue
        except (OSError, ValueError):
            inaccessible += 1
            continue
        watches[directory.name] = count
    return {'by_pid': watches, 'inaccessible_processes': inaccessible}


def inspect_sources(repo, designs, names):
    from management_portal.hatg.catalog import instruction_catalog
    from management_common.runtime_configuration import configuration
    from scripts.check_python_names import SOURCES, python_files, undefined_names

    names = set(names) | set(instruction_catalog(scope='script'))
    verbs = REMOVED_VERBS | {m[0] for name in names if name and (m := VERB.match(name))}
    from management_common.tasks.kinds import policies
    task_kinds = policies()
    files = repo.scan_paths()
    # Class declarations are legitimate references in engineering prose.
    previous = None
    changed = set()
    if repo.has_worktree:
        try:
            previous = repo.git('rev-parse','--verify',repo.commit+'^' if repo.commit else 'HEAD').strip()
            changed.update(repo.git('diff','--relative','--name-only',previous,
                                    *([repo.commit] if repo.commit else []),'--','.').splitlines())
            if not repo.commit:
                changed.update(repo.git('ls-files','--others','--exclude-standard').splitlines())
        except subprocess.CalledProcessError:
            previous = None
    new_tags = Counter()
    source_counts = Counter()
    tags = Counter()
    for path in files:
        if path.endswith('.py'):
            source = repo.read(path)
            names.update(n.name for n in walk(parse(source, path)) if isinstance(n, ClassDef))

        if path.startswith(('management_common/', 'management_portal/', 'knowledge_board_lan/', 'skill_board_lan/')) and path.endswith(('.py','.js','.mjs')):
            current = set(TAG.findall(repo.read(path)))
            tags.update(current)
            if current and previous and path in changed:
                try:
                    old = repo.git('show',f'{previous}:{repo.prefix}{path}')
                except subprocess.CalledProcessError:
                    old = ''
                new_tags.update(current-set(TAG.findall(old)))
    checked_paths = (sorted(path for path in repo.files if path.endswith('.py')
                            and path.split('/',1)[0] in SOURCES and not {'node_modules','vendor'}.intersection(Path(path).parts))
                     if repo.commit else [path.relative_to(repo.root).as_posix() for path in python_files(repo.root)])
    python_issues = {path: problems for path in checked_paths if (problems := undefined_names(repo.read(path),path))}
    source_counts['unresolved_python_names'] = sum(map(len, python_issues.values()))
    result = {'source_counts': dict(source_counts), 'python_names':python_issues, 'versioned_types': dict(sorted(tags.items())),
              'added_versioned_types': dict(new_tags), 'comparison_commit': previous,
              'counts': {}, 'unavailable': {}, 'inotify': inotify_watches() if Path('/proc/self/fdinfo').is_dir() else {'unavailable':'procfs'}}
    manifest = current_instance()
    roots = (*repo.source_roots, *(manifest.code_root(name) for name in manifest.deployments))
    clients = {str(root/'scripts/resident_hatg_instruction.py') for root in roots
               if (root/'scripts/resident_hatg_instruction.py').is_file()}
    exists = lru_cache(maxsize=8192)(repo.exists)
    def inspect(text, group, published=False):
        counts = result['counts'].setdefault(group, Counter())
        counts.update(inspect_text(text, names=names, tables=tables, exists=exists, published=published, clients=clients,
                                   verbs=verbs, task_kinds=task_kinds))
    tables = {}
    try:
        with portal_database(schema='society').readonly_snapshot() as c:
            prefix = configuration().database_namespace.lower()
            for row in c.execute("""SELECT n.nspname, c.relname FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE c.relkind IN ('r','v','m','p') AND left(n.nspname,3)<>'pg_'
                  AND n.nspname <> 'information_schema'"""):
                schema, relation = row[0], row[1]
                if not prefix or schema.startswith(prefix+'_'):
                    tables.setdefault(schema.removeprefix(prefix+'_'),set()).add(relation)
            society = '"' + _database_schema('society') + '"'
            for table, column in [('residents',"execution_settings_json->'prompt_context'->>'system_prompt'"),
                                  ('lineage_edges','config_json'), ('lineage_components','config_json'),
                                  ('function_blocks','role_json'), ('templates','body'), ('template_store_items','body')]:
                schema = f'"{_database_schema("templates")}"' if table in {'templates','template_store_items'} else society
                try:
                    with c.raw.transaction():
                        for row in c.execute(f'SELECT ({column})::text FROM {schema}.{table} WHERE ({column}) IS NOT NULL'):
                            inspect(row[0], table)
                except Exception as exc:
                    result['unavailable'][table] = type(exc).__name__
            registered = {kind:{row[0] for row in c.execute(f'SELECT {kind}_id FROM {society}.{kind}s')}
                          for kind in ('resident','lineage')}
        instance = current_instance()
        for kind, path in node_folders(instance):
            if path.name not in registered[kind]:
                source_counts['unregistered_'+kind+'_folders'] += 1
            prompt = path/'resident.md'
            if kind=='resident' and not prompt.is_symlink() and prompt.is_file():
                inspect(prompt.read_text(), 'resident.md')
        for path in markdown_files(instance.area('skills')):
            inspect(path.read_text(), 'shared_skill')
    except Exception as exc:
        result['unavailable']['instance'] = type(exc).__name__
    for body in designs:
        inspect(body, 'design', True)
    for path in files:
        if path.startswith(('core_skills/', 'docs/')) and path.endswith('.md'):
            inspect(repo.read(path), path.split('/')[0], True)
    if repo.commit:
        for path in repo.git('ls-tree','-r','--name-only','--full-tree',repo.commit,'--',':(top)docs-site').splitlines():
            if path.endswith('.md'):
                inspect(repo.git('show',repo.commit+':'+path),'docs-site',True)
    else:
        for path in markdown_files(repo.root.parent/'docs-site'):
            inspect(path.read_text(),'docs-site',True)
    result['source_counts'] = dict(source_counts)
    return result
