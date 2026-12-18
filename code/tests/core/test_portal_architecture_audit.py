"""
:module: platform.core
"""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import check_portal_architecture as check


D = 'decision_111111111111'
P = 'plan_111111111111'
Q = 'plan_222222222222'


def fixture(tmp_path):
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/owned.py').write_text('')
    mapping = {'schema': check.SCHEMA, 'modules': [
        {'id': 'one', 'level': 'runtime', 'layer': 'service', 'title': 'One', 'code_paths': ['src'], 'designs': [D], 'instruction_owners': ['lineage']}],
        'protocols': []}
    docs = {D: {'links': {'source': [str(tmp_path / 'src/owned.py')]}}}
    return check.Repository(tmp_path), mapping, docs


def test_reverse_ownership_includes_unlinked_entries_and_respects_directory_boundaries(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    root = tmp_path / 'management_portal'
    root.mkdir()
    for name in ('view.ts', 'view.mjs', 'shell.html', 'theme.css', 'worker.py', 'notes.txt'):
        (root / name).touch()
    mapping['modules'][0]['code_paths'].extend(['management_portal/*.ts', 'management_portal/shell.html'])
    findings = runtime_audit(repo, mapping, docs)['findings']
    assert {f['subject'] for f in findings if f['code'] == 'module.source_unowned'} == {
        'management_portal/view.mjs', 'management_portal/theme.css', 'management_portal/worker.py'}
    files = {'src/owned.py', 'src/sub/deep.js', 'src2/unrelated.py'}
    assert list(check.unowned_sources(repo, mapping['modules'], files)) == ['src2/unrelated.py']


def test_catalog_ignores_prose_fences_and_thinking():
    """Design 目录只从表格提取 ID，忽略正文和代码块中的 ID"""
    text = f'{D}\n\n| Name | ID |\n| --- | --- |\n| One | `{D}` |\n\n```\n| X | decision_222222222222 |\n```\n'
    assert check.indexed_ids(text, 'decision') == [D]


def test_catalog_reads_list_resource_links_without_indexing_examples():
    text = (f'# SPEC\n\nMention {D}\n\n'
            f'- [Design](/r/{D}) · [Copy](docs/design.md)\n'
            f'- [Thinking](/r/thinking_111111111111)\n'
            f'- [Plan](/r/{P})\n\n'
            '```md\n- [Example](/r/decision_222222222222)\n```\n')
    assert check.indexed_ids(text, 'decision') == [D]
    assert check.indexed_ids(text, 'plan') == [P]


def runtime_fixture(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    mapping['model_version'] = 2
    mapping['modules'][0].update(level='runtime', layer='service', title='Service')
    (tmp_path / 'client.py').write_text('')
    mapping['modules'].append({'id': 'client', 'level': 'runtime', 'layer': 'frontend',
                              'title': 'Browser', 'code_paths': ['client.py'], 'designs': []})
    mapping['protocols'] = [{'id': 'read', 'title': 'Read protocol', 'modules': ['one', 'client'],
                             'description': 'read by address', 'example': 'browser reads a record',
                             'designs': [D], 'related_designs': []}]
    mapping['modules'][0]['designs'] = []
    docs[D]['links']['source'].append('client.py')
    return repo, mapping, docs


def runtime_audit(repo, mapping, docs):
    return check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])


@pytest.mark.parametrize('tags', [{}, {'schema': 'other', 'model_version': 99}])
def test_map_uses_current_ownership_and_audits_required_fields(tmp_path, tags):
    repo, mapping, docs = runtime_fixture(tmp_path)
    del mapping['schema'], mapping['model_version']
    mapping.update(tags)
    assert runtime_audit(repo, mapping, docs)['design_owners'][D] == {'kind': 'protocol', 'id': 'read'}
    del mapping['modules'][0]['layer']
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'module.invalid_layer': 1}


def test_direct_cli_imports_from_outside_repository(tmp_path):
    """独立 CLI 不依赖工作目录或 PYTHONPATH 才能导入共享 helper。"""
    result = subprocess.run(
        [sys.executable, '-I', str(Path(check.__file__).resolve()), '--help'],
        cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert '--repo-root' in result.stdout


def test_protocol_can_uniquely_own_design_and_cover_its_participants(tmp_path):
    """协议可以唯一归属 Design 并覆盖其参与模块的源码"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    report = runtime_audit(repo, mapping, docs)
    assert report['findings'] == []
    assert report['design_owners'][D] == {'kind': 'protocol', 'id': 'read'}


def test_protocol_participants_do_not_cover_unrelated_implementation(tmp_path):
    """协议参与者不覆盖无关模块的实现，未映射和缺失的源码分别报出"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    (tmp_path / 'unrelated.py').write_text('')
    mapping['modules'].append({'id': 'third', 'level': 'runtime', 'layer': 'service',
                              'title': 'Other service', 'code_paths': ['unrelated.py'], 'designs': []})
    docs[D]['links']['source'].extend(['unrelated.py', 'missing.py'])
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code'] == {'design.source_without_protocol': 1, 'design.source_unmapped': 1,
                                'design.source_missing': 1}


def test_related_design_is_evidence_not_another_primary_owner(tmp_path):
    """协议的 related_designs 只作证据，不构成第二个主归属"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['modules'][0]['designs'] = [D]
    mapping['protocols'][0]['designs'] = []
    mapping['protocols'][0]['related_designs'] = [D]
    report = runtime_audit(repo, mapping, docs)
    assert report['findings'] == []
    assert report['design_owners'][D] == {'kind': 'module', 'id': 'one'}
    mapping['protocols'][0]['designs'] = [D]
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'design.ownership': 1}


def test_protocol_endpoint_covers_components_but_not_sibling_endpoints(tmp_path):
    """协议端点覆盖其下组件的源码，端点换成组件后不再覆盖父模块自身代码"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['modules'][0]['code_paths'] = ['src/owned.py']
    (tmp_path / 'component.py').write_text('')
    mapping['modules'].append({'id': 'one.component', 'parent': 'one', 'level': 'component',
                              'layer': 'service', 'title': 'Resolver', 'code_paths': ['component.py'], 'designs': []})
    docs[D]['links']['source'].append('component.py')
    assert runtime_audit(repo, mapping, docs)['findings'] == []
    mapping['protocols'][0]['modules'] = ['one.component', 'client']
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'design.source_without_protocol': 1}


def test_map_checks_runtime_layers_component_parents_and_duplicate_protocols(tmp_path):
    """模块映射报出非法层级、组件父级错误和重复协议"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['modules'][0]['layer'] = 'magic'
    mapping['modules'][1].update(parent='client', level='component')
    mapping['protocols'].append(dict(mapping['protocols'][0], designs=[]))
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code']['module.invalid_layer'] == 1
    assert report['by_code']['module.invalid_parent'] == 1
    assert report['by_code']['protocol.duplicate'] == 1


def test_external_actor_has_no_fabricated_repository_implementation(tmp_path):
    """外部模块不需要仓库代码路径，也不产生发现"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['modules'].append({'id': 'models', 'title': 'Model services', 'level': 'external',
                              'layer': 'external', 'implementation': 'external',
                              'code_paths': [], 'designs': []})
    assert runtime_audit(repo, mapping, docs)['findings'] == []


def composition_fixture(tmp_path):
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['protocols'] = []
    mapping['modules'][0]['code_paths'] = ['src/owned.py']
    for mid, parent in [('branch', 'one'), ('leaf', 'branch'), ('deep', 'leaf'),
                        ('below', 'deep'), ('sibling', 'branch'), ('cousin', 'one')]:
        (tmp_path / f'{mid}.py').write_text('')
        mapping['modules'].append({'id': mid, 'parent': parent, 'level': 'component',
                                  'layer': 'service', 'title': mid,
                                  'code_paths': [f'{mid}.py'], 'designs': [D] if mid == 'leaf' else []})
    docs[D]['links']['source'] = ['src/owned.py', 'branch.py', 'leaf.py', 'deep.py', 'below.py']
    return repo, mapping, docs


def test_module_design_covers_all_descendants_and_ancestors_own_paths(tmp_path):
    """模块的 Design 覆盖其全部后代模块和祖先自有路径的源码"""
    repo, mapping, docs = composition_fixture(tmp_path)
    assert runtime_audit(repo, mapping, docs)['findings'] == []


def test_composition_excludes_siblings_cousins_and_other_runtimes(tmp_path):
    """模块组合不覆盖兄弟、旁支和其他运行时的源码，需要显式协议列出参与者"""
    repo, mapping, docs = composition_fixture(tmp_path)
    docs[D]['links']['source'] += ['sibling.py', 'cousin.py', 'client.py']
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code'] == {'design.source_without_protocol': 3}
    assert {f['path'] for f in report['findings']} == {'sibling.py', 'cousin.py', 'client.py'}
    mapping['protocols'] = [{'id': 'cross', 'title': 'Explicit participants',
                            'modules': ['leaf', 'sibling', 'cousin', 'client'],
                            'description': 'Named calls', 'example': 'leaf calls sibling',
                            'designs': [], 'related_designs': [D]}]
    assert runtime_audit(repo, mapping, docs)['findings'] == []


@pytest.mark.parametrize('parent_path', ['src', 'src/*.py'])
def test_ancestor_directory_does_not_cover_sibling_component(tmp_path, parent_path):
    """父模块目录或通配符不能将已登记的兄弟组件源码当作祖先自身代码放行"""
    repo, mapping, docs = composition_fixture(tmp_path)
    by_id = {m['id']: m for m in mapping['modules']}
    by_id['one']['code_paths'] = [parent_path]
    by_id['sibling']['code_paths'] = ['src/sibling.py']
    (tmp_path / 'src/sibling.py').write_text('')
    docs[D]['links']['source'].append('src/sibling.py')
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code'] == {'design.source_without_protocol': 1}
    assert report['findings'][0]['candidate_modules'] == ['sibling']
    mapping['protocols'] = [{'id': 'cross', 'title': 'Sibling call',
                            'modules': ['leaf', 'sibling'], 'designs': [],
                            'related_designs': [D], 'description': 'Call sibling',
                            'example': 'leaf calls sibling'}]
    assert runtime_audit(repo, mapping, docs)['findings'] == []


def test_parent_graph_reports_missing_and_multi_node_cycle_without_granting_scope(tmp_path):
    """模块父级缺失和多节点环被报出，环内模块不因此获得覆盖范围"""
    repo, mapping, docs = composition_fixture(tmp_path)
    by_id = {m['id']: m for m in mapping['modules']}
    by_id['branch']['parent'] = 'deep'
    by_id['cousin']['parent'] = 'absent'
    docs[D]['links']['source'] = ['leaf.py', 'branch.py']
    report = runtime_audit(repo, mapping, docs)
    invalid = [f for f in report['findings'] if f['code'] == 'module.invalid_parent']
    assert len(invalid) == 2
    assert any(f['subject'] == 'cousin' and f['parent'] == 'absent' for f in invalid)
    assert any(set(f.get('cycle', [])) == {'branch', 'leaf', 'deep'} for f in invalid)
    assert report['by_code']['design.source_without_protocol'] == 1


def test_protocol_endpoint_covers_arbitrarily_deep_descendants(tmp_path):
    """协议端点模块覆盖任意深度后代模块的源码"""
    repo, mapping, docs = composition_fixture(tmp_path)
    next(m for m in mapping['modules'] if m['id'] == 'leaf')['designs'] = []
    mapping['protocols'] = [{'id': 'read', 'title': 'Read', 'modules': ['one', 'client'],
                            'description': 'read request', 'example': 'client reads leaf', 'designs': [D]}]
    docs[D]['links']['source'] = ['below.py', 'client.py']
    assert runtime_audit(repo, mapping, docs)['findings'] == []


def test_system_overview_has_unique_primary_owner_and_separate_report_list(tmp_path):
    """系统级 Design 唯一归属 system 并在报告中单列，被模块或协议再认领时报归属冲突"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['system'] = {'id': 'portal', 'designs': [D]}
    mapping['protocols'] = []
    report = runtime_audit(repo, mapping, docs)
    assert report['findings'] == []
    assert report['design_owners'][D] == {'kind': 'system', 'id': 'portal'}
    assert report['system_designs'] == [D]
    mapping['modules'][0]['designs'] = [D]
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'design.ownership': 1}
    mapping['modules'][0]['designs'] = []
    mapping['protocols'] = [{'id': 'read', 'title': 'Read', 'modules': ['one', 'client'],
                            'description': 'read request', 'example': 'client reads one', 'designs': [D]}]
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'design.ownership': 1}


def test_system_overview_sources_still_require_existing_mapped_implementation(tmp_path):
    """系统级 Design 引用的源码仍须存在并已映射到模块"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['system'] = {'id': 'portal', 'designs': [D]}
    mapping['protocols'] = []
    (tmp_path / 'unmapped.py').write_text('')
    docs[D]['links']['source'] += ['unmapped.py', 'src/missing.py']
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code'] == {'design.source_unmapped': 1, 'design.source_missing': 1}


def test_system_is_not_an_ancestor_and_legacy_singular_design_is_not_primary(tmp_path):
    """system 不能作为模块父级，旧的单数 design 字段不构成主归属"""
    repo, mapping, docs = runtime_fixture(tmp_path)
    mapping['system'] = {'id': 'portal', 'design': D}
    assert runtime_audit(repo, mapping, docs)['findings'] == []
    mapping['protocols'] = []
    mapping['modules'][0].update(parent='portal', level='component', designs=[D])
    report = runtime_audit(repo, mapping, docs)
    assert report['by_code'] == {'module.invalid_parent': 1, 'design.source_without_protocol': 1}


def test_untagged_map_checks_ownership_and_protocol_contract(tmp_path):
    """无标签地图同样报告重复的 Design 归属和不完整的协议端点"""
    repo, mapping, docs = fixture(tmp_path)
    mapping['protocols'] = [{'id': 'old', 'modules': ['one', 'one'], 'designs': [D],
                            'description': 'old evidence contract', 'example': 'read'}]
    assert runtime_audit(repo, mapping, docs)['by_code'] == {'design.ownership': 1, 'protocol.invalid_contract': 1}


def test_clean_map_and_exact_directory_boundary(tmp_path):
    """完整的模块映射没有发现，目录边界按精确路径判断，相似前缀目录的源码报未映射"""
    repo, mapping, docs = fixture(tmp_path)
    clean = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert clean['findings'] == []
    (tmp_path / 'src-other').mkdir()
    (tmp_path / 'src-other/unowned.py').touch()
    docs[D]['links']['source'] += [str(tmp_path / 'src-other/unowned.py')]
    result = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert result['by_code'] == {'design.source_unmapped': 1}


def test_tests_are_excluded_and_cross_module_source_requires_design_protocol(tmp_path):
    """Design 引用的测试文件不参与检查，跨模块源码需要协议声明"""
    repo, mapping, docs = fixture(tmp_path)
    (tmp_path / 'other').mkdir()
    (tmp_path / 'other/api.py').write_text('')
    mapping['modules'].append({'id': 'other', 'level': 'runtime', 'layer': 'service', 'title': 'Other', 'code_paths': ['other'], 'designs': [], 'instruction_owners': []})
    docs[D]['links']['source'] += ['tests/untracked.py', 'other/api.py']
    result = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert result['by_code'] == {'design.source_without_protocol': 1}
    mapping['protocols'] = [{'id': 'cross', 'title': 'Cross', 'modules': ['one', 'other'], 'related_designs': [D],
                             'description': 'call other', 'example': 'one calls api'}]
    assert check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])['findings'] == []


def test_safe_error_code_keeps_diagnostic_without_payload():
    """错误码提取只保留 code，不带错误消息内容"""
    assert check.error_code(RuntimeError('{"code":"instruction.forbidden","message":"private"}')) == 'instruction.forbidden'


def test_duplicate_owners_designs_missing_paths_and_inaccessible_resources(tmp_path):
    """Design 重复归属、缺演进文件、指令归属不符、路径缺失和资源不可读各自报出并判审计失败"""
    repo, mapping, docs = fixture(tmp_path)
    mapping['modules'].append({'id': 'two', 'level': 'runtime', 'layer': 'service', 'title': 'Two', 'designs': [D], 'code_paths': ['absent*'],
                               'instruction_owners': ['lineage']})
    result = check.audit(repo, mapping, [D], [], None, {}, [{'owner': 'lineage'}, {'owner': 'web'}],
                         {D: 'InstructionFailed'})
    assert result['audit_failed']
    assert result['by_code'] == {'design.ownership': 1, 'evolution.missing': 1,
        'instruction.owner_mapping': 2, 'module.path_missing': 1, 'resource.read_failed': 1}


def test_plan_missing_index_resource_dependency_and_cycle(tmp_path):
    """演进计划的未索引、不可读、依赖缺失、未知模块和循环依赖各报一项"""
    repo, mapping, docs = fixture(tmp_path)
    evolution = {'plans': [{'id': P, 'modules': ['one'], 'depends_on': [Q]},
                           {'id': Q, 'modules': ['unknown'], 'depends_on': [P, 'plan_333333333333']}]}
    docs[P] = {}
    result = check.audit(repo, mapping, [D], [P], evolution, docs, [{'owner': 'lineage'}])
    assert result['by_code'] == {'plan.cycle': 1, 'plan.dependency_missing': 1,
                                'plan.not_indexed': 1, 'plan.unknown_module': 1, 'plan.unreadable': 1}


@pytest.mark.parametrize('subdirectory', ['', 'code'])
def test_commit_reads_do_not_follow_working_tree(tmp_path, subdirectory):
    """架构审计按指定提交读取文件，不受工作区并发修改影响"""
    import subprocess
    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path), *args], text=True).strip()
    git('init', '-q')
    root = tmp_path / subdirectory
    root.mkdir(exist_ok=True)
    (root / 'source.txt').write_text('published')
    if subdirectory:
        (tmp_path / 'source.txt').write_text('wrong repository-level file')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
    repo = check.Repository(root, git('rev-parse', 'HEAD'))
    (root / 'source.txt').write_text('concurrent editing')
    (root / 'extra.txt').write_text('not published')
    assert repo.read('source.txt') == 'published'
    assert repo.exists('source*') and not repo.exists('extra.txt')


def test_missing_plan_index_does_not_abort_other_architecture_checks(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    (tmp_path / 'architecture').mkdir()
    (tmp_path / 'architecture/modules.yaml').write_text(json.dumps(mapping))
    (tmp_path / 'architecture/evolution.yaml').write_text(json.dumps({'plans': [
        {'id': P, 'modules': ['one'], 'depends_on': []}]}))
    (tmp_path / 'SPEC.md').write_text(f'- [Design](/r/{D})\n')

    def call(name, args):
        if name == 'ListInstructions':
            return {'instructions': [{'owner': 'lineage'}]}
        address = args['address']
        return {'version': '1', 'text': '---\n' + json.dumps({
            'kb_id': address, **docs.get(address, {})}) + '\n---\n'}

    report = check.run(repo, call)
    assert report['audit_failed']
    assert report['by_code'] == {'input.missing': 1}
    assert report['findings'] == [{'code': 'input.missing', 'subject': 'IMPROVE.md'}]
    assert report['counts']['designs'] == 1
    assert report['counts']['plans'] == 1
    assert 'IMPROVE.md' not in report['sources']['files']


@pytest.mark.parametrize('frozen', [False, True])
def test_registered_worktree_sources_use_repository_checks(tmp_path, frozen):
    """Dev 的绝对来源在 Release 仍核归属，文档按审计提交读取。"""
    main, peer = tmp_path / 'main', tmp_path / 'dev'
    root = main / 'code'
    root.mkdir(parents=True)
    repo, mapping, docs = fixture(root)
    (root / 'unmapped.py').write_text('')

    def git(*args):
        return subprocess.check_output(['git', '-C', str(main), *args],
                                       text=True, stderr=subprocess.PIPE).strip()

    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
        'commit', '-qm', 'source')
    commit = git('rev-parse', 'HEAD')
    git('worktree', 'add', '--detach', str(peer), commit)
    (peer / 'code/unpublished.md').write_text('present only in the other worktree')
    outside = tmp_path / 'other/code/src/owned.py'
    outside.parent.mkdir(parents=True)
    outside.write_text('unrelated repository')
    docs[D]['links']['source'] = [str(peer / 'code/src/owned.py'),
                                 str(peer / 'code/unmapped.py'),
                                 str(peer / 'code/unpublished.md'), str(outside)]
    report = check.audit(check.Repository(root, commit if frozen else ''), mapping,
                         [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert report['by_code'] == {'design.source_unmapped': 1,
                                 'design.source_invalid_reference': 1}
    assert next(f for f in report['findings'] if f['code'] == 'design.source_unmapped')['path'] == 'unmapped.py'
    refs = report['external_references']
    assert [(r['kind'], r['target'], r['status']) for r in refs] == [
        ('repository_document', 'unpublished.md', 'invalid'),
        ('external_path', str(outside), 'readable')]


def test_absolute_source_cannot_escape_repository_by_parent_segment(tmp_path):
    assert check.source_reference(str(tmp_path / '../outside.py'), tmp_path) == (
        'external_path', str(tmp_path.parent / 'outside.py'))


def test_failed_resource_read_is_reported_not_silently_omitted(tmp_path):
    """资源读取失败记为 resource.read_failed 并判审计失败，报告不含错误详情"""
    repo, mapping, docs = fixture(tmp_path)
    (tmp_path / 'architecture').mkdir()
    (tmp_path / 'architecture/modules.yaml').write_text(json.dumps(mapping))
    (tmp_path / 'IMPROVE.md').write_text('')
    (tmp_path / 'SPEC.md').write_text(f'| Design | ID |\n| --- | --- |\n| One | `{D}` |\n')
    def call(name, args):
        if name == 'ListInstructions':
            return {'instructions': [{'owner': 'lineage'}]}
        raise PermissionError('private detail must not be logged')
    report = check.run(repo, call)
    assert report['audit_failed']
    assert 'private detail' not in json.dumps(report)
    assert {'code': 'resource.read_failed', 'subject': D, 'error': 'PermissionError'} in report['findings']


def test_report_uses_content_version_when_resource_index_is_stale(tmp_path):
    """资源索引版本滞后时，审计报告采用文档内容中的版本号"""
    repo, mapping, docs = fixture(tmp_path)
    (tmp_path / 'architecture').mkdir()
    (tmp_path / 'architecture/modules.yaml').write_text(json.dumps(mapping))
    (tmp_path / 'architecture/evolution.yaml').write_text('plans: []')
    (tmp_path / 'IMPROVE.md').write_text('')
    (tmp_path / 'SPEC.md').write_text(f'| Design | ID |\n| --- | --- |\n| One | `{D}` |\n')
    document = {'kb_id': D, 'version': {'number': 2}, **docs[D]}
    def call(name, args):
        if name == 'ListInstructions':
            return {'instructions': [{'owner': 'lineage'}]}
        return {'version': '1', 'text': '---\n' + json.dumps(document) + '\n---\n# Design'}
    report = check.run(repo, call)
    assert not report['audit_failed'] and not report['findings']
    assert report['sources']['resources'][D]['version'] == '2'
    assert report['sources']['resources'][D]['response_version'] == '1'


def test_nonimplementation_sources_are_listed_separately(tmp_path):
    """外部路径、仓库文档、URL 和资源地址等非实现来源单独列入外部引用清单"""
    repo, mapping, docs = fixture(tmp_path)
    external = tmp_path.parent / (tmp_path.name + '-external.md')
    external.write_text('not code')
    (tmp_path / 'guide.md').write_text('documentation')
    address = 'repo_111111111111/file/src/owned.py'
    docs[D]['links']['source'] += [str(external), 'guide.md', 'https://example.invalid/reference#part', address]
    resolved = []
    def resolve(value):
        resolved.append(value)
        return {'target': {'exists': True}, 'operations': ['read']}
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}],
                         resolve_resource=resolve)
    assert report['findings'] == [] and not report['audit_failed']
    assert resolved == [address]
    refs = report['external_references']
    assert len(refs) == 4
    assert {r['kind'] for r in refs} == {'external_path', 'repository_document', 'url', 'resource'}
    assert next(r for r in refs if r['kind'] == 'url')['status'] == 'valid_format'
    assert any(ref['reference'] == address for ref in refs)


def test_invalid_references_do_not_become_protocol_deviations(tmp_path):
    """无效源码引用报为 design.source_invalid_reference，不算协议偏差也不判审计失败"""
    repo, mapping, docs = fixture(tmp_path)
    docs[D]['links']['source'] = [str(tmp_path.parent / 'absent' / 'rules.md'),
                                'missing.md', 'https://', 'https://host.invalid:bad',
                                'resident_111111111111']
    def resolve(address):
        raise PermissionError('private response must not appear')
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}],
                         resolve_resource=resolve)
    assert report['by_code'] == {'design.source_invalid_reference': 5}
    assert not report['audit_failed']  # Checking completed and found broken references.
    assert 'private response' not in json.dumps(report)


def test_unreadable_external_path_is_a_reference_finding(tmp_path, monkeypatch):
    """无权读取的仓库外路径报为无效引用，只记录错误类型"""
    repo, mapping, docs = fixture(tmp_path)
    external = tmp_path.parent / (tmp_path.name + '-denied.py')
    external.write_text('implementation outside the repository')
    docs[D]['links']['source'] = [str(external)]
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path == external:
            raise PermissionError('private detail')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded)
    result = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert result['by_code'] == {'design.source_invalid_reference': 1}
    assert result['external_references'][0]['error'] == 'PermissionError'


def test_resource_transport_failure_keeps_audit_incomplete(tmp_path):
    """资源解析超时使审计判为未完成，引用标为 check_failed 且不泄露连接细节"""
    repo, mapping, docs = fixture(tmp_path)
    docs[D]['links']['source'] = ['decision_222222222222/file/nested.md']
    def resolve(address):
        raise TimeoutError('private connection details')
    result = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}],
                         resolve_resource=resolve)
    assert result['audit_failed']
    assert result['external_references'][0]['status'] == 'check_failed'
    assert 'private connection' not in json.dumps(result)


def test_resource_references_resolve_through_run_callers_isa(tmp_path):
    """资源引用经运行者的 ISA 解析，相同地址只调用一次 ResolveResource"""
    repo, mapping, docs = fixture(tmp_path)
    address = 'resident_111111111111/file/resident.md'
    docs[D]['links']['source'] = [address, address]
    (tmp_path / 'architecture').mkdir()
    (tmp_path / 'architecture/modules.yaml').write_text(json.dumps(mapping))
    (tmp_path / 'architecture/evolution.yaml').write_text('plans: []')
    (tmp_path / 'IMPROVE.md').write_text('')
    (tmp_path / 'SPEC.md').write_text(f'| Design | ID |\n| --- | --- |\n| One | `{D}` |\n')
    calls = []
    def call(name, args):
        calls.append((name, args))
        if name == 'ListInstructions':
            return {'instructions': [{'owner': 'lineage'}]}
        if name == 'ResolveResource':
            assert args == {'address': address}
            return {'target': {'exists': True}, 'operations': ['read']}
        assert name == 'ReadResource' and args == {'address': D}
        return {'version': '1', 'text': '---\n' + json.dumps({'kb_id': D, **docs[D]}) + '\n---\n'}
    report = check.run(repo, call)
    assert not report['audit_failed'] and not report['findings']
    assert sum(name == 'ResolveResource' for name, _ in calls) == 1
    assert report['counts']['external_references'] == 2


@pytest.mark.parametrize('subdirectory', ['', 'code'])
def test_repository_documents_follow_publication_snapshot(tmp_path, subdirectory):
    """仓库文档引用按发布快照判断可读，工作区删除文件不影响结果"""
    import subprocess
    root = tmp_path / subdirectory
    root.mkdir(exist_ok=True)
    repo, mapping, docs = fixture(root)
    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path), *args], text=True).strip()
    (root / 'guide.md').write_text('published guide')
    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
    repo = check.Repository(root, git('rev-parse', 'HEAD'))
    (root / 'guide.md').unlink()
    docs[D]['links']['source'] = ['guide.md']
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert not report['findings']
    assert report['external_references'][0]['status'] == 'readable'


def test_core_module_importing_a_feature_at_the_top_level_is_a_finding(tmp_path):
    """核心模块在顶层导入功能模块记为 feature.core_import；函数内按需导入和功能之间的导入不算

    :module: spec.design-governance
    :design: decision_15aab18c0ab3
    """
    import subprocess
    repo, mapping, docs = fixture(tmp_path)
    package = tmp_path / 'management_portal'
    (package / 'sub').mkdir(parents=True)
    (package / 'portal_features.py').write_text(
        'FEATURES = (PortalFeature("paper", "Paper", modules=("management_portal.paper_*",)),)\n')
    (package / 'paper_backend.py').write_text('from management_portal import shell\n')
    (package / 'shell.py').write_text(
        'from management_portal import paper_backend\n'
        'def lazy():\n    from management_portal import paper_store\n')
    (package / 'sub' / 'view.py').write_text('class View:\n    from ..paper_backend import Store\n')
    subprocess.run(['git', '-C', str(tmp_path), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert sorted((item['subject'], item['line'], item['feature'], item['module']) for item in report['findings']
                  if item['code'] == 'feature.core_import') == [
        ('management_portal/shell.py', 1, 'paper', 'management_portal.paper_backend'),
        ('management_portal/sub/view.py', 2, 'paper', 'management_portal.paper_backend'),
    ]
    assert report['by_code']['feature.core_import'] == 2


def test_module_map_lists_each_feature_with_the_modules_holding_its_code(tmp_path):
    """modules.yaml 的 features 与功能声明一一对应，功能的模块文件都在所列模块的 code_paths 中

    :module: spec.design-governance
    :design: decision_15aab18c0ab3
    """
    import subprocess
    repo, mapping, docs = fixture(tmp_path)
    package = tmp_path / 'management_portal'
    package.mkdir()
    (package / 'portal_features.py').write_text(
        'FEATURES = (PortalFeature("paper", "Paper", modules=("management_portal.paper_*",)),'
        ' PortalFeature("wall", "WALL", modules=("management_portal.wall_*",)))\n')
    for name in ('paper_backend.py', 'paper_store.py', 'wall_backend.py'):
        (package / name).write_text('')
    subprocess.run(['git', '-C', str(tmp_path), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    mapping['modules'].append({'id': 'workflows', 'code_paths': ['management_portal/paper_backend.py',
                                                                 'management_portal/wall_*.py'], 'designs': []})
    mapping['features'] = [{'id': 'paper', 'modules': ['workflows', 'missing']},
                           {'id': 'pulse', 'modules': ['workflows']}]
    findings = [f for f in check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])['findings']
                if f['code'].startswith('feature.')]
    assert sorted((f['code'], f['subject'], f.get('module') or f.get('path')) for f in findings) == [
        ('feature.code_outside_modules', 'paper', 'management_portal/paper_store.py'),
        ('feature.unknown', 'pulse', None),
        ('feature.unknown_module', 'paper', 'missing'),
        ('feature.unmapped', 'wall', None),
    ]
    mapping['features'] = [{'id': 'paper', 'modules': ['workflows', 'one']}, {'id': 'wall', 'modules': ['workflows']}]
    (package / 'paper_store.py').unlink()
    subprocess.run(['git', '-C', str(tmp_path), 'add', '-A'], check=True)
    assert check.feature_mapping(repo, mapping, {m['id']: m for m in mapping['modules']}) == []


def write_feature(root, key, *, requires=(), contributions=None, store_source=''):
    path = root / 'management_portal/features' / key
    path.mkdir(parents=True)
    declaration = dict(key=key, title=key.title(), order=0, contributions=contributions or {}, requires=requires)
    (path / 'feature.py').write_text(f'FEATURE = {declaration!r}\n')
    (path / 'store.py').write_text(store_source)
    return path


def test_default_audit_checks_directory_layers_in_top_level_and_deferred_imports(tmp_path, monkeypatch, capsys):
    mapping = {
        'modules': [{'id': 'product', 'level': 'runtime', 'layer': 'service', 'title': 'Product',
                     'code_paths': ['management_portal', 'management_common'], 'instruction_owners': []}],
        'view': {'layers': ['service', 'entry']},
        'reorganization': {'layers': ['web', 'resources', 'management_common']},
    }
    source = 'management_portal/resources/reader.py'
    files = {
        'architecture/modules.yaml': json.dumps(mapping),
        'architecture/evolution.yaml': '{"plans": []}',
        'SPEC.md': '',
        'IMPROVE.md': '',
        source: (
            'from management_portal.web import endpoint\n'
            'from management_common import clock\n'
            'def deferred():\n'
            '    from ..web import endpoint\n'
            '    from management_portal import web\n'
            '    from . import sibling\n'
        ),
        'management_portal/resources/sibling.py': '',
        'management_portal/web/endpoint.py': 'from management_portal.resources import reader\n',
        'management_common/clock.py': '',
    }
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def call(name, _arguments):
        assert name == 'ListInstructions'
        return {'instructions': []}

    monkeypatch.setattr(check, 'isa_client', lambda _resident_id: call)
    output = tmp_path / 'audit'
    assert check.main(['--repo-root', str(tmp_path), '--output-dir', str(output)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['has_deviations'] and not summary['audit_failed']
    assert summary['by_code'] == {'import.upward': 3}
    report = json.loads((output / 'architecture-audit.json').read_text())
    sites = {(1, 'management_portal.web.endpoint'), (4, 'management_portal.web.endpoint'),
             (5, 'management_portal.web')}
    assert report['findings'] == [
        {'code': 'import.upward', 'subject': source, 'line': line, 'target': target,
         'source_layer': 'resources', 'target_layer': 'web'}
        for line, target in sorted(sites)
    ]


def test_package_feature_audit_uses_real_owners_and_reports_boundary_failures(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    paper = write_feature(tmp_path, 'paper', requires=('wall', 'missing'), contributions={
        'outside': 'management_common.clock',
        'missing': 'management_portal.features.paper.absent:install',
        'local': 'management_portal.features.paper.store',
    })
    write_feature(tmp_path, 'wall', requires=('paper',))
    write_feature(tmp_path, 'article', store_source='from ..paper import store\n')
    (paper / 'static').mkdir()
    (paper / 'static/Panel.js').write_text('')
    core = tmp_path / 'management_portal'
    (core / 'static').mkdir()
    (core / 'static/panel.js').write_text('')
    (core / 'entry.py').write_text('def invoke():\n    from management_portal.features.wall import store\n')
    mapping['modules'][0]['code_paths'].append('management_portal/features')
    mapping['features'] = [{'id': key, 'modules': ['one']} for key in ('paper', 'wall', 'article')]
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert {code: value for code, value in report['by_code'].items() if code.startswith('feature.')} == {
        'feature.core_import': 1, 'feature.dependency_cycle': 1, 'feature.dependency_map_drift': 2,
        'feature.dependency_missing': 1, 'feature.dependency_undeclared': 1,
        'feature.hook_outside_package': 1, 'feature.hook_target_missing': 1, 'feature.static_duplicate': 1,
    }
    assert not report['audit_failed']


def test_broken_manifests_cannot_hide_package_imports(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    paper = write_feature(tmp_path, 'paper')
    (paper / 'feature.py').write_text('FEATURE = load_from_runtime()\n')
    wall = write_feature(tmp_path, 'wall')
    (wall / 'feature.py').unlink()
    (tmp_path / 'management_portal/shared.py').write_text('import management_portal.features.paper.store\n')
    mapping['modules'][0]['code_paths'].append('management_portal/features')
    mapping['features'] = [{'id': key, 'modules': ['one']} for key in ('paper', 'wall')]
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert report['by_code']['feature.manifest_invalid'] == 1
    assert report['by_code']['feature.manifest_missing'] == 1
    assert report['by_code']['feature.core_import'] == 1


def test_core_registry_keeps_core_areas_out_of_optional_ownership(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    paper = write_feature(tmp_path, 'paper')
    (paper.parent / 'manifest.py').write_text('')
    (paper.parent / 'registry.py').write_text(
        "FEATURES = installed_features(root)\n"
        "CORE_AREAS = (PortalFeature(key='workbench', contributions={"
        "'view': 'management_portal.features.paper.store'}),)\n"
    )
    mapping['modules'][0]['code_paths'].append('management_portal/features')
    mapping['features'] = [{'id': 'paper', 'modules': ['one']}, {'id': 'workbench', 'modules': ['one']}]
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert report['feature_inventory'] == {
        'packages': ['paper'], 'core_areas': ['workbench'], 'requires': {'paper': []},
    }
    assert report['by_code']['feature.core_hook_import'] == 1
    assert 'feature.unknown' not in report['by_code']


def test_empty_modern_inventory_is_reported_when_map_expects_packages(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    features = tmp_path / 'management_portal/features'
    features.mkdir(parents=True)
    (features / 'manifest.py').write_text('')
    (features / 'registry.py').write_text('FEATURES = installed_features(root)\n')
    mapping['features'] = [{
        'id': 'paper', 'python_modules': ['management_portal.features.paper.*'], 'modules': ['one'],
    }]
    report = check.audit(repo, mapping, [D], [], {'plans': []}, docs, [{'owner': 'lineage'}])
    assert report['feature_inventory']['packages'] == []
    assert report['by_code']['feature.inventory_missing'] == 1
    assert not report['audit_failed']


def test_working_state_lists_extra_worktrees_and_untracked_paths(tmp_path):
    """工作状态报告只列出额外工作树和未纳入版本管理的路径，不计入偏差"""
    repo_dir = tmp_path / 'repo'
    repo_dir.mkdir()

    def git(*args, cwd=repo_dir):
        subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                       env={'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                            'GIT_COMMITTER_EMAIL': 't@t', 'PATH': '/usr/bin:/bin'})

    git('init', '-b', 'dev')
    (repo_dir / 'tracked.txt').write_text('x')
    git('add', 'tracked.txt')
    git('commit', '-m', 'init')
    (repo_dir / 'stray').mkdir()
    (repo_dir / 'stray/file.txt').write_text('y')
    release = tmp_path / 'release'
    git('worktree', 'add', '-b', 'main', str(release))
    git('worktree', 'add', '--detach', str(release / 'candidate'))
    (release / 'release-only').touch()
    git('rm', 'tracked.txt', cwd=release)
    (repo_dir / 'tracked.txt').write_text('changed')
    state = check.working_state(check.Repository(repo_dir))
    assert state['worktrees']['total'] == 3
    assert state['worktrees']['extra'] == 1
    assert state['worktrees']['extra_paths'] == [str(release / 'candidate')]
    assert state['worktrees']['inside_checkout'] == 1
    assert state['untracked']['paths'] == ['stray/']

    assert state['dev']['untracked_paths'] == ['stray/file.txt']
    assert state['release']['untracked_paths'] == ['candidate/', 'release-only']
    assert state['release']['modified_paths'] == [{'path': 'tracked.txt', 'status': 'D ', 'mtime_ns': None}]
    row, = state['dev']['modified_paths']
    assert (row['path'], row['status'], row['mtime_ns']) == (
        'tracked.txt', ' M', (repo_dir / 'tracked.txt').stat().st_mtime_ns)


def test_site_content_lists_ids_account_names_and_host_paths_without_blocking(tmp_path):
    package = tmp_path / 'management_portal'
    package.mkdir()
    (package / 'feature.py').write_text(
        'FACADE = "resident_5f7d890fc033"\n'
        'SYSTEM = "lineage_ed619225d417"\n'
        'API = "kimi_primary"\n'
        'ROOT = "/share/Projects/Example"\n'
        'SANDBOX = "/home/builder/work"\n'
        'LOCAL = "/usr/bin/env"\n')
    tests = package / 'tests'
    tests.mkdir()
    (tests / 'fixture.py').write_text('X = "resident_5f7d890fc033"\n')

    skill = tmp_path / 'core_skills' / 'example'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('See account codex_two.')
    (skill / 'outside.md').symlink_to(tests / 'fixture.py')

    report = check.site_content(check.Repository(tmp_path))

    assert report['scanned_files'] == 2
    assert report['kinds']['resident_or_lineage_id'] == {'count': 1, 'files': {'management_portal/feature.py': 1}}
    assert report['kinds']['account_or_site_name']['files'] == {'core_skills/example/SKILL.md': 1, 'management_portal/feature.py': 1}
    assert report['kinds']['absolute_path']['count'] == 1


def test_partial_indexes_report_source_predicates_and_runtime_pages(tmp_path):
    from scripts.portal_partial_index_audit import compare_read_paths

    package = tmp_path / 'management_common'
    package.mkdir()
    (package / 'reader.py').write_text("""
sql1 = 'SELECT * FROM app.nodes n WHERE n.deleted_at IS NULL AND n.owner=%s'
sql2 = 'SELECT deleted_at FROM app.nodes WHERE owner=%s'
sql3 = f'SELECT * FROM app.nodes WHERE {condition}'
sql4 = "SELECT * FROM app.nodes a JOIN app.nodes b ON a.id=b.id WHERE b.deleted_at IS NULL"
""")
    catalog = [{'schema': 'app', 'relation': 'nodes', 'name': 'live', 'predicate': '(deleted_at IS NULL)'}]
    rows = [{'queryid': '55', 'query': 'SELECT * FROM app.nodes n WHERE n.deleted_at IS NULL AND n.owner=$1',
             'mean_shared_pages_read': 2.0, 'mean_shared_pages_hit': 5.0, 'calls': 10}]
    result = compare_read_paths(check.Repository(tmp_path), catalog, {'nodes': {'app'}}, {'rows': rows})
    paths = result['source_paths']
    assert [p['status'] for p in paths] == [
        'explicit', 'missing_explicit_predicate', 'undetermined', 'missing_explicit_predicate', 'explicit']
    assert paths[0]['statistics_queryids'] == ['55']
    assert result['statistics']['statements'] == [{
        'queryid': '55', 'mean_shared_pages_read': 2.0, 'mean_shared_pages_hit': 5.0, 'calls': 10,
        'candidate_relations': ['app.nodes']}]
    assert all(p['path'] == 'management_common/reader.py' for p in paths)


def test_stale_queue_observation_distinguishes_group_members_and_mailbox(monkeypatch):
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_database as audit_db

    monkeypatch.setattr(audit_db, '_database_schema', lambda schema: 'pg_temp')
    query = audit_db.work_queries()['society.queued_without_mailbox_or_active_group']
    with portal_database(schema='society').transaction() as c:
        c.execute('''CREATE TEMP TABLE conversation_input_states(
            resident_id text, message_id text, group_id text, state text, updated_at timestamptz) ON COMMIT DROP''')
        c.execute('CREATE TEMP TABLE resident_mailbox(resident_id text,message_id text) ON COMMIT DROP')
        c.execute("""INSERT INTO conversation_input_states VALUES
            ('a','queued-elsewhere',NULL,'queued',now()-interval '2 day'),
            ('a','stored',NULL,'queued',now()-interval '2 day'),
            ('a','active-group',NULL,'running',now()-interval '2 day'),
            ('a','valid','active-group','queued',now()-interval '2 day'),
            ('a','waiting-group',NULL,'queued',now()-interval '2 day'),
            ('a','in-waiting-group','waiting-group','queued',now()-interval '2 day'),
            ('a','ghost-group',NULL,'queued',now()-interval '2 day'),
            ('a','in-ghost-group','ghost-group','queued',now()-interval '2 day'),
            ('a','orphan','old-group','queued',now()-interval '2 day'),
            ('a','old-group',NULL,'failed',now()-interval '2 day'),
            ('a','recent',NULL,'queued',now())""")
        c.execute("INSERT INTO resident_mailbox VALUES ('b','queued-elsewhere'),('a','stored'),('a','waiting-group')")
        assert c.execute(query).fetchone()[0] == 4
        # A facade can release its local envelope only when its own Router
        # really holds the same request. A matching title or family alone is insufficient.
        owned = audit_db.work_queries()['society.queued_without_local_or_router_work']
        c.execute("CREATE TEMP TABLE family_residents(family_id text,resident_id text,role text) ON COMMIT DROP")
        c.execute("""CREATE TEMP TABLE resident_execution_work(resident_id text,input_message_id text,
                    execution_id text,preparation_json jsonb) ON COMMIT DROP""")
        c.execute("CREATE TEMP TABLE execution_inputs(execution_id text,message_id text,role text) ON COMMIT DROP")
        c.execute("""CREATE TEMP TABLE executions(execution_id text,agent_id text,status text,
                    finished_at timestamptz) ON COMMIT DROP""")
        c.execute("INSERT INTO family_residents VALUES ('f','a','facade'),('f','b','router')")
        c.execute("INSERT INTO conversation_input_states VALUES ('b','copy',NULL,'running',now())")
        c.execute("""INSERT INTO resident_execution_work VALUES ('b','copy','work',
                    '{"input_message":{"author_id":"a"},"business_ref":"family-route/a/message/queued-elsewhere"}')""")
        c.execute("INSERT INTO execution_inputs VALUES ('work','copy','primary')")
        c.execute("INSERT INTO executions VALUES ('work','b','preparing',NULL)")
        assert c.execute(owned).fetchone()[0] == 4  # Includes recent work.
        c.execute("UPDATE family_residents SET family_id='other' WHERE role='router'")
        assert c.execute(owned).fetchone()[0] == 5
        c.execute("UPDATE family_residents SET family_id='f'")
        c.execute("UPDATE executions SET finished_at=now(),status='completed'")
        assert c.execute(owned).fetchone()[0] == 5


def test_partial_index_observation_handles_implicit_and_unknown_filters():
    from scripts.portal_partial_index_audit import predicate_evidence, tokens

    def evidence(query, predicate):
        return predicate_evidence(tokens(query), predicate, 'n', False)[:2]

    assert evidence('select id from nodes n where n.owner=%s', '(owner IS NOT NULL)') == (
        'implied_by_comparison', None)
    assert evidence('select id from nodes n where n.kind=%s', "(kind = 'resident'::text)") == (
        'undetermined', 'parameter_values')
    assert evidence('select id from nodes n where n.deleted_at is null or public',
                    '(deleted_at IS NULL)')[0] == 'undetermined'


def test_database_observations_continue_after_missing_column_and_statistics(tmp_path, monkeypatch):
    from scripts import portal_architecture_database as audit_db

    def missing_extension(connection):
        raise PermissionError

    monkeypatch.setattr(audit_db, 'work_queries', lambda: {
        'missing': 'SELECT missing_audit_column',
        'readonly': "SELECT current_setting('transaction_read_only')='on'"})
    monkeypatch.setattr(audit_db, 'followup_queries', lambda: {})
    monkeypatch.setattr(audit_db, 'statement_statistics', missing_extension)
    result = audit_db.observe_database(check.Repository(tmp_path))
    assert result['counts'] == {'readonly': True}
    assert result['unavailable'] == {'missing': 'UndefinedColumn'}
    assert result['partial_indexes']['statistics']['unavailable'] == 'PermissionError'


def test_deferred_callback_inventory_reports_calls_including_aliases(tmp_path):
    from scripts.portal_architecture_callbacks import observe_callbacks

    package = tmp_path / 'management_portal'
    package.mkdir()
    (package / 'reader.py').write_text(
        'from locks import defer_until_state_unlock as later\n'
        'class Consumer:\n'
        '    async def run(self, db):\n'
        '        db.after_commit(lambda: later(print))\n'
        '        print("after_commit()")\n'
    )
    (package / 'incomplete.py').write_text('def after_commit(')
    report = observe_callbacks(check.Repository(tmp_path))
    assert report['unavailable'] == {'management_portal/incomplete.py': 'SyntaxError'}
    assert [(row['callback'], row['line'], row['caller']) for row in report['callers']] == [
        ('after_commit', 4, 'Consumer.run'), ('defer_until_state_unlock', 4, 'Consumer.run')]


def test_instruction_reconciliation_uses_owner_registrations():
    result = check.observe_reconciliation()
    assert result['unavailable'] == {}
    assert result['without_reconciliation']
    assert not {'RelayRequest', 'ReadResource'}.intersection(result['without_reconciliation'])


def test_followup_observations_use_owner_task_schema_and_business_facts(monkeypatch):
    from management_common.portal.database import portal_database
    from management_common.tasks import store as business_tasks_store
    from scripts import portal_architecture_database as audit_db

    business_tasks_store.install()
    task_schema = business_tasks_store.database().schema
    monkeypatch.setattr(audit_db, '_database_schema', lambda s: task_schema if s == 'business_tasks' else 'pg_temp')
    queries = audit_db.followup_queries()
    with portal_database(schema='society').transaction() as c:
        c.execute(f'''INSERT INTO "{task_schema}".tasks
            (owner_service,kind,task_id,payload,state,deadline_at,next_attempt_at,lease_owner,lease_until,ended_at) VALUES
            ('Web','paper','both','{{}}','expiring',now(),now(),'worker',now(),null),
            ('Web','paper','lease','{{}}','running',now()+interval '1 day',now(),'worker',now(),null),
            ('Web','paper','later','{{}}','queued',now()+interval '1 day',now(),null,null,null),
            ('Web','wall','deadline','{{}}','queued',now(),now(),null,null,null),
            ('Web','wall','active','{{}}','queued',now()+interval '1 hour',now(),null,null,null),
            ('Web','wall','done','{{}}','failed',now(),now(),null,null,now())''')
        assert c.execute(queries['business_tasks.expired_by_kind']).fetchone()[0] == [
            {'owner_service': 'Web', 'kind': 'paper', 'affected': 2, 'expired_lease': 2, 'past_deadline': 1},
            {'owner_service': 'Web', 'kind': 'wall', 'affected': 1, 'expired_lease': 0, 'past_deadline': 1}]
        assert c.execute(queries['business_tasks.undeclared_kinds']).fetchone()[0] == [
            {'kind': 'paper', 'affected': 3}, {'kind': 'wall', 'affected': 2}]
        scanner_rows = c.execute(queries['business_tasks.scanners']).fetchone()[0]
        assert {r['owner_service'] for r in scanner_rows} == {'ExecutionService', 'ResourceService', 'SocietyService', 'Web'}
        assert next(r for r in scanner_rows if r['owner_service'] == 'Web')['oldest_wait_seconds'] == 0
        c.execute(f"""UPDATE "{task_schema}".tasks SET created_at=now()-interval '31 days',
                      next_attempt_at=now()+interval '1 day' WHERE task_id='later'""")
        c.execute(f"""UPDATE "{task_schema}".tasks SET next_attempt_at=now()-interval '17 seconds'
                      WHERE task_id='active'""")
        waits = {r['owner_service']: r['oldest_wait_seconds'] for r in
                 c.execute(queries['business_tasks.scanners']).fetchone()[0]}
        assert waits['Web'] == 17
        assert waits['SocietyService'] is None
        c.execute('CREATE TEMP TABLE content_changes(change_id text,payload jsonb)')
        c.execute("""INSERT INTO content_changes SELECT id,jsonb_build_object('created_at', now()-age)
                     FROM (VALUES ('legacy',interval '2 days'), ('waiting',interval '2 days'),
                                  ('confirmed',interval '2 days'), ('recent',interval '1 hour')) t(id,age)""")
        # Confirmation removes the owner row in the same transaction.
        c.execute("DELETE FROM content_changes WHERE change_id='confirmed'")
        assert c.execute(queries['resource_registry.unconfirmed_changes']).fetchone()[0] == 2
        c.execute('CREATE TEMP TABLE instruction_executions(service text, instruction text, instruction_id text, error_json jsonb)')
        c.execute("""INSERT INTO instruction_executions VALUES
            ('web','A','unknown','{"commit_state":"unknown"}'),('web','B','known','{"commit_state":"not_committed"}')""")
        assert c.execute(queries['instruction_receipts.unknown']).fetchone()[0] == {
            'count': 1, 'receipts': [{'service': 'web', 'instruction': 'A', 'instruction_id': 'unknown'}]}


def test_creation_and_projection_wait_use_original_times(monkeypatch):
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_database as audit_db

    monkeypatch.setattr(audit_db, '_database_schema', lambda schema: 'pg_temp')
    creation = audit_db.work_queries()['directory_lifecycle.resource_creations']
    wait = audit_db.followup_queries()['resource_registry.projection_release_wait']
    with portal_database(schema='society').transaction() as c:
        c.execute('CREATE TEMP TABLE resource_creations(operation_id text, completed bool, aborted bool, created_at timestamptz)')
        c.execute('CREATE TEMP TABLE path_reservations(operation_id text, created_at timestamptz)')
        c.execute("""INSERT INTO resource_creations VALUES
             ('old',false,false,now()-interval '2 days'), ('migrated',false,false,now()),
             ('recent',false,false,now()), ('done',true,false,now()-interval '2 days'),
             ('aborted',false,true,now()-interval '2 days')""")
        c.execute("INSERT INTO path_reservations VALUES ('migrated',now()-interval '3 days')")
        assert c.execute(creation).fetchone()[0] == 2
        c.execute('CREATE TEMP TABLE projection_release_records(document_json jsonb)')
        c.execute("""INSERT INTO projection_release_records VALUES
            (jsonb_build_object('enqueued_at',now()-interval '3 hours','attempts',2)),
            (jsonb_build_object('enqueued_at',now()-interval '1 hour')),
            ('{"status":"failed"}')""")
        assert c.execute(wait).fetchone()[0] == {
            'oldest_wait_seconds': 10800, 'pending': 2, 'missing_enqueue_time': 0, 'unavailable': None}
        c.execute("INSERT INTO projection_release_records VALUES ('{}')")
        result = c.execute(wait).fetchone()[0]
        assert result['oldest_wait_seconds'] is None and result['unavailable'] == 'missing_enqueue_time'
        assert result['missing_enqueue_time'] == 1


def test_wire_delivery_audit_requires_missing_main_row_and_overdue_work(monkeypatch):
    from management_common.portal.database import portal_database
    from management_common.state import deletions
    from scripts import portal_architecture_database as audit

    monkeypatch.setattr(audit, '_database_schema', lambda schema: 'pg_temp')
    monkeypatch.setattr(deletions, 'table', lambda: 'pg_temp.deleted_identities')
    with portal_database(schema='society').transaction() as db:
        db.execute('CREATE TEMP TABLE lineage_edges(lineage_id text, edge_id text)')
        db.execute('CREATE TEMP TABLE lineage_program_work(lineage_id text, key text, collection text, payload jsonb)')
        db.execute('CREATE TEMP TABLE deleted_identities(kind text,resource_id text,deleted_at timestamptz)')
        db.execute("INSERT INTO lineage_edges VALUES ('scope','live')")
        db.execute("""INSERT INTO deleted_identities VALUES ('edge','removed',now()-interval '2 days'),
                       ('node','new-gap',now()-interval '2 days')""")
        db.execute("""INSERT INTO lineage_program_work SELECT 'scope',id,'event_wires',
                       jsonb_build_object('queued_at',now()-age) FROM (VALUES
                       ('live', interval '5 days'),('removed',interval '1 hour'),
                       ('old-gap',interval '3 days'),('new-gap',interval '1 hour')) AS v(id,age)""")
        assert db.execute(audit.work_queries()['society.deliveries_on_deleted_wires']).fetchone()[0] == 2


def test_aged_path_needs_exact_pause_evidence_for_every_delivery(monkeypatch):
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_database as audit

    monkeypatch.setattr(audit, "_database_schema", lambda _: "pg_temp")
    queries = audit.work_queries()
    with portal_database(schema="society").transaction() as db:
        for table, fields in {
            "lineage_program_work": "lineage_id text,collection text,key text,secondary text,payload jsonb",
            "lineage_edges": "lineage_id text,source_node_id text,edge_id text,edge_type text",
            "trigger_paths": "lineage_id text,trigger_path_id text,status text,occurred_at timestamptz,"
                             "root_node_id text,occurrence_id text",
            "trigger_path_steps": "trigger_path_id text,finished_at timestamptz",
            "trigger_path_work": "lineage_id text,trigger_path_id text,checkpoint_json jsonb",
        }.items():
            db.execute(f"CREATE TEMP TABLE {table} ({fields}) ON COMMIT DROP")

        def counts():
            return tuple(db.execute(queries["society." + k]).fetchone()[0] for k in (
                "claimed_deliveries_without_attempt", "active_paths_without_open_steps",
                "aged_deliveries_not_paused", "aged_paths_not_paused"))

        db.execute("""INSERT INTO lineage_program_work VALUES
            ('l','event_sources','s','','{"paused":true}'),
            ('l','event_wires','w','claim',
            '{"queued_at":"2000-01-01Z","cursor":"c","event_source_id":"s","event":{"id":"e","identity":{"id":"u"}}}')""")
        db.execute("INSERT INTO lineage_edges VALUES ('l','s','w','route')")
        db.execute("INSERT INTO trigger_paths VALUES ('l','p','active',now()-interval '2 days','s','e')")
        db.execute("""INSERT INTO trigger_path_work VALUES ('l','p',
            '{"dispatch_done":true,"outbox":{},"deliveries":{"step":{"wire_id":"w","event_id":"e","cursor":"c"}}}')""")
        assert counts() == (1, 1, 0, 0)
        db.execute("""UPDATE trigger_path_work SET checkpoint_json=jsonb_set(checkpoint_json,
                      '{deliveries,other}','{"wire_id":"w","event_id":"e","cursor":"other"}')""")
        assert counts() == (1, 1, 0, 1)
        db.execute("UPDATE trigger_path_work SET checkpoint_json=checkpoint_json #- '{deliveries,other}'")
        db.execute("DELETE FROM lineage_edges")
        assert counts() == (1, 1, 1, 1)


def test_wire_delivery_unknown_outcomes_require_review(monkeypatch):
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_database as audit

    monkeypatch.setattr(audit, '_database_schema', lambda schema: 'pg_temp')
    with portal_database(schema='society').transaction() as db:
        db.execute('CREATE TEMP TABLE instruction_executions(instruction text, request_key text, status text, error_json jsonb)')
        db.execute("""INSERT INTO instruction_executions VALUES
            ('DeliverMessage','lineage-delivery:a','failed','{"commit_state":"unknown"}'),
            ('DeliverMessage','lineage-delivery:b','failed','{"commit_state":"unknown","details":{"requires_resolution":true}}'),
            ('DeliverMessage','other','failed','{"commit_state":"unknown"}'),
            ('DeliverMessage','lineage-delivery:c','failed','{"commit_state":"not_committed"}')""")
        assert db.execute(audit.work_queries()['society.unreviewed_wire_deliveries']).fetchone()[0] == 1
