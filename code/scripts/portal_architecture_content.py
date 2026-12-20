"""Inspect documentation and selected prompt fields locally. Never report their values."""
from collections import Counter
from pathlib import Path
from ast import parse, ClassDef, walk
from functools import lru_cache
import json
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
    'telepus.service_control_incomplete', 'agent.steer', 'permission.portal_admin',
}
CODE = re.compile(r"`([a-zA-Z_][\w./-]+)`")
PATH = re.compile(r"(?<![\w-])((?:tests|scripts|management_common|management_portal|core_skills|knowledge_board_lan|skill_board_lan)/[\w./-]+\.(?:py|js|md|mjs|sh))\b")
DATE = re.compile(r"\b20\d\d[-年](?:0?[1-9]|1[0-2])[-月](?:0?[1-9]|[12]\d|3[01])(?:日|\b)")
# A month and day without the year, as in "（10-06）" or "11月7日".
SHORT_DATE = re.compile(r"(?<![\w./:+-])(?:1[0-2]|0[1-9])-(?:0[1-9]|[12]\d|3[01])(?![\w-])")
MONTH_DAY = re.compile(r"(?<![\d年])(?:1[0-2]|[1-9])月(?:[12]\d|3[01]|[1-9])日")
# Dates in links and code spans are identifiers, such as an MCP protocol version.
URL = re.compile(r"https?://[^\s)>\]]+")
INLINE_CODE = re.compile(r"`[^`\n]*`")
RETIRED = set("""active_scheme scheme_merges automation run_inputs agent_store_meta installed_builtins
service_run_fences workspace_registrants project_lineage_entries pending_event_deliveries
resident_lifecycle_operations resident_delivery_work weixin_messages outbound_queue audit_events
event_source_progress component_work family_relays resident_execution_release_work trigger_path_step_edges
trigger_path_execution_links work_summary_layers resident_execution_configuration registry_documents review_jobs
callback_tokens delivered_messages build_reports user_preferences registry_meta effect_recovery_cleanup
lineage_observation_targets resident_derivations subscription_observations""".split()) - {"automation"}
PRODUCTS = {"AutoModelForCausalLM", "AutoProcessor", "OpenGL", "OpenUSD", "OpenHands", "OpenPI", "CommitLimit", "OpenAI", "OpenSSH", "OpenCode", "OpenAPI", "OpenID", "OpenSSL", "OpenRouter", "OpenClaw", "ResetBell", "RuntimeError",
            "RunScript", "ReadOnly", "SQLite", "DeleteKey", "RuntimeWarning", "SyncTeX", "PreviewDocument", "KeepAlive", "PreviewRequest", "RestartSec", "OpenAlex", "OpenProcess", "RunAtLoad", "TriggerPath", "RunPlan"}
WIKI = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/wiki(?:/[\w%./-]*)?")
TAG = re.compile(r"\btfi\.[a-z][\w.-]*?\.v[1-9][0-9]*\b")


ABSOLUTE_CLIENT = re.compile(r"(?<![\w/}.])(/(?:[\w.-]+/)+(?:resident_)?hatg_instruction\.py)\b")
DELETION_DATE = re.compile(r"已于\s*\d{1,2}月\d{1,2}日.{0,12}(?:删除|废弃|移除)")


def inspect_text(text, *, names, tables, exists, published, clients=(), verbs=None, task_kinds=(), people=None, project_root=None):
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
        # GetInstructionSchema exposes a JSON field, not a relation.
        if value == 'permission.requirements' and not table_context:
            continue
        if (schema in tables and name.islower() and name.isidentifier() and name not in tables[schema]
                and name not in {'pdf','yaml','md','js','py','json'} and value not in NON_TABLES and value not in task_kinds
                or not name and value.isidentifier() and (value in RETIRED or table_context)
                and not any(value in relations for relations in tables.values())):
            counts['unknown_table'] += 1
    for match in PATH.finditer(text):
        path = match[1]
        # An absolute path into a project belongs to that checkout.
        prefix = re.search(r"(?<![\w./-])(/[\w./-]*/)$", text[:match.start(1)]) if project_root else None
        if prefix:
            absolute = Path(prefix[1] + path)
            if absolute.is_relative_to(project_root):
                if '..' in absolute.parts or not absolute.is_file():
                    counts['missing_path'] += 1
                continue
        if not exists(path):
            counts['missing_path'] += 1
    for path in ABSOLUTE_CLIENT.findall(text):
        if path not in clients:
            counts['missing_client'] += 1
    if published:
        dated = INLINE_CODE.sub(' ', URL.sub(' ', text))
        counts['dated_prose'] += len(DELETION_DATE.findall(dated))
        dated = DELETION_DATE.sub(' ', dated)
        counts['dated_prose'] += sum(len(pattern.findall(dated)) for pattern in (DATE, SHORT_DATE, MONTH_DAY))
        if people is not None:
            counts['site_or_person'] += len(people.findall(WIKI.sub('', text)))
    return +counts


def people_pattern(names):
    """Match this site's account and host names as whole words, case-sensitively."""
    names = sorted({name.strip() for name in names if name and len(name.strip()) >= 2}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w-])")


def site_names(connection):
    """User names of this Portal, the host account and its spelling without hyphens."""
    import pwd

    names = {row[0] for row in connection.execute(
        f'SELECT username FROM "{_database_schema("portal_identity")}".user_accounts')}
    account = pwd.getpwuid(os.getuid()).pw_name
    return names | {account, account.replace('-', '')}


def skill_paths(exists, skill_root):
    """A Skill names its own files relative to its folder, e.g. scripts/tool.py."""
    return lambda path: exists(path) or skill_root(path)


def resident_paths(exists, text, folder, projects):
    """Check relative source paths in the checkout named by this project's Resident."""
    if not folder.is_relative_to(projects):
        return exists
    project = projects / folder.relative_to(projects).parts[0]
    if project.is_symlink():
        return exists
    checkouts = set()
    declared = re.findall(r"(?im)^\s*(?:[-*]\s*)?(?:worktree|工作树|工作目录)\s*[:：]\s*`(/[^\n`]+)`", text)
    for name in declared or re.findall(r"`(/[^\n`]+)`", text):
        path = Path(name)
        if not path.is_relative_to(project) or '..' in path.parts:
            continue
        try:
            resolved = path.resolve(strict=True)
            if resolved.is_relative_to(project) and (resolved / '.git').exists():
                checkouts.add(resolved)
        except (OSError, RuntimeError, ValueError):
            continue
    if len(checkouts) != 1:
        return exists
    checkout = checkouts.pop()

    def resolves(relative):
        if exists(relative):
            return True
        try:
            target = (checkout / relative).resolve(strict=True)
            return target.is_relative_to(checkout) and target.is_file()
        except (OSError, RuntimeError):
            return False

    return resolves


def skill_folder(path, collection):
    """Resolve relative links from the package, including grouped installations."""
    for folder in path.relative_to(collection).parents:
        if folder != Path('.') and (collection / folder / 'SKILL.md').is_file():
            return collection / folder
    return collection / path.relative_to(collection).parts[0]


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


def reviewed_folder_paths(instance, connection):
    """A review covers one directory and one exact, still registered descendant."""
    receipt = instance.root / 'architecture-folder-reviews.json'
    if not receipt.is_file():
        return set()
    document = json.loads(receipt.read_text())
    if document['instance_id'] != instance.instance_id:
        return set()
    projects = instance.area('projects')
    reviewed = set()
    for entry in document['reviews']:
        relative, child = Path(entry['folder']), Path(entry['binding'])
        if (relative.is_absolute() or child.is_absolute() or '..' in relative.parts
                or '..' in child.parts or relative not in child.parents):
            continue
        folder, bound = projects / relative, projects / child
        if not bound.is_dir() or bound.resolve() != projects.resolve() / child:
            continue
        location = 'projects:' + child.as_posix()
        rid = entry['resource_id']
        if rid.startswith('workspace_'):
            schema = _database_schema('workspace')
            row = connection.execute(f'SELECT 1 FROM "{schema}".workspaces WHERE workspace_id=%s AND path=%s',
                                     (rid, location)).fetchone()
        elif rid.startswith('repo_'):
            schema = _database_schema('resource_registry')
            row = connection.execute(f"""SELECT 1 FROM "{schema}".repo_records WHERE document_id=%s
                AND document_json->>'status'='active' AND document_json->'checkouts' @> %s::jsonb""",
                                     (rid, json.dumps([{'owner_id': rid, 'path': location, 'present': True}]))).fetchone()
        else:
            continue
        if row:
            reviewed.add(folder)
    return reviewed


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
    result = {'by_pid': watches, 'inaccessible_processes': inaccessible}
    try:
        result['max_user_watches'] = int((proc/'sys/fs/inotify/max_user_watches').read_text())
    except (OSError, ValueError):
        pass
    return result


def crowded_inotify_processes(observation):
    """Processes holding more than half of the per-user watches, which leaves others none to add."""
    ceiling = observation.get('max_user_watches')
    if not ceiling:
        return 0
    return sum(count * 2 > ceiling for count in observation.get('by_pid', {}).values())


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
    people = None
    def inspect(text, group, published=False, paths=exists):
        counts = result['counts'].setdefault(group, Counter())
        counts.update(inspect_text(text, names=names, tables=tables, exists=paths, published=published, clients=clients,
                                   verbs=verbs, task_kinds=task_kinds, people=people, project_root=manifest.area('projects')))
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
            try:
                with c.raw.transaction():
                    people = people_pattern(site_names(c))
            except Exception as exc:
                result['unavailable']['people'] = type(exc).__name__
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
            try:
                with c.raw.transaction():
                    reviewed = reviewed_folder_paths(manifest, c)
            except Exception as exc:
                result['unavailable']['folder_reviews'] = type(exc).__name__
                reviewed = set()
        result['reviewed_bound_folders'] = 0
        instance = manifest
        for kind, path in node_folders(instance):
            if path.name not in registered[kind]:
                if path in reviewed:
                    result['reviewed_bound_folders'] += 1
                else:
                    source_counts['unregistered_'+kind+'_folders'] += 1
            prompt = path/'resident.md'
            if kind=='resident' and not prompt.is_symlink() and prompt.is_file():
                text = prompt.read_text()
                inspect(text, 'resident.md', paths=resident_paths(exists, text, path, instance.area('projects')))
        skills = instance.area('skills')
        for path in markdown_files(skills):
            folder = skill_folder(path, skills)
            inspect(path.read_text(), 'shared_skill',
                    paths=skill_paths(exists, lambda relative, folder=folder: (folder/relative).is_file()))
    except Exception as exc:
        result['unavailable']['instance'] = type(exc).__name__
    for body in designs:
        inspect(body, 'design', True)
    for path in files:
        if path.startswith(('core_skills/', 'docs/')) and path.endswith('.md'):
            folder = '/'.join(path.split('/')[:2])
            paths = (skill_paths(exists, lambda relative, folder=folder: exists(folder + '/' + relative))
                     if path.startswith('core_skills/') else exists)
            inspect(repo.read(path), path.split('/')[0], True, paths)
    if repo.commit:
        for path in repo.git('ls-tree','-r','--name-only','--full-tree',repo.commit,'--',':(top)docs-site').splitlines():
            if path.endswith('.md'):
                inspect(repo.git('show',repo.commit+':'+path),'docs-site',True)
    else:
        for path in markdown_files(repo.root.parent/'docs-site'):
            inspect(path.read_text(),'docs-site',True)
    result['source_counts'] = dict(source_counts)
    return result
