"""A Campaign freezes its own TAU declaration, not unrelated JSON neighbours.

:module: operations.test-framework
:importance: P1
:design: decision_8273271b67b1, decision_c953eab654cd
"""
from copy import deepcopy
import hashlib
import json

import pytest

from management_portal.features.test_framework import planner
from management_portal.features.test_framework.catalog import CatalogRepository, ROOT, planned_source_changed
from management_portal.features.test_framework.models import CatalogError
from management_portal.features.test_framework.registry import RunnerRegistry


@pytest.fixture(params=['tfi.portal-tau-cases.v1', 'tfi.portal-spec-design-cases.v1'])
def planned_tau(tmp_path, monkeypatch, request):
    document = json.loads((ROOT / 'tests/cases/tau_cases.json').read_text())
    document['schema'] = request.param
    document['cases'] = document['cases'][:2]
    filename = ('tau_cases.json' if request.param == 'tfi.portal-tau-cases.v1'
                else 'spec_design_cases.json')
    relative = 'tests/cases/' + filename
    for case in document['cases']:
        for implementation in case['implementations']:
            implementation['source'] = relative
    source = tmp_path / relative
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(document))
    monkeypatch.setattr(planner, 'ROOT', tmp_path)
    plan_builder = planner.RunPlanner(CatalogRepository(root=tmp_path, verify_sources=False),
                                      RunnerRegistry(tau_available=True))
    request = {'select': {'case_ids': [document['cases'][0]['id']]},
               'implementation': {'runners': ['tau']}}
    item = plan_builder.preview(request)['selected'][0]
    assert not planned_source_changed(item, tmp_path)
    return tmp_path, source, document, item, plan_builder, request


@pytest.mark.parametrize('change', ['neighbour', 'add', 'layout'])
def test_tau_plan_survives_unrelated_declaration_changes(planned_tau, change):
    """TAU 新计划不因相邻用例修改而失效

    独立计划在相邻用例编辑、新增和 JSON 重排后仍可执行；源码文件摘要继续保留。

    :risk: no-external-side-effects
    """
    root, source, document, item, _, _ = planned_tau
    if change == 'neighbour':
        document['cases'][1]['implementations'][0]['task_prompt'] += '\nUnrelated preparation.'
    elif change == 'add':
        neighbour = deepcopy(document['cases'][1])
        neighbour['id'] = 'test_0123456789ab'
        document['cases'].append(neighbour)
    else:
        document['cases'].reverse()
        for case in document['cases']:
            for implementation in case['implementations']:
                implementation['line'] = 999
    source.write_text(json.dumps(document, indent=4, sort_keys=True))
    assert hashlib.sha256(source.read_bytes()).hexdigest() != item['source_sha256']
    assert not planned_source_changed(item, root)


@pytest.mark.parametrize('change', ['task', 'risk', 'remove', 'duplicate', 'schema', 'invalid', 'missing'])
def test_tau_plan_rejects_changed_or_unverifiable_declaration(planned_tau, change):
    """TAU 自身声明变化及不可验证源码继续拒绝

    所选任务或风险改变、删除、重复声明、未知格式及缺失源码均使已冻结的计划失效；任务改动后新计划冻结新的声明，声明不合法、消失或重复时无法生成新计划。

    :risk: no-external-side-effects
    """
    root, source, document, item, builder, request = planned_tau
    if change == 'task':
        document['cases'][0]['implementations'][0]['task_prompt'] += '\nChanged task.'
    elif change == 'risk':
        document['cases'][0]['implementations'][0]['risk'] = 'unspecified'
    elif change == 'remove':
        document['cases'].pop(0)
    elif change == 'duplicate':
        document['cases'].append(deepcopy(document['cases'][0]))
    elif change == 'schema':
        document['schema'] += '-changed'
    source.write_text('not json' if change == 'invalid' else json.dumps(document))
    if change == 'missing':
        source.unlink()
    assert planned_source_changed(item, root)
    if change == 'task':
        # The catalog follows the source: a new plan freezes the changed declaration.
        renewed = builder.preview(request)['selected'][0]
        assert renewed['source_case_sha256'] != item['source_case_sha256']
        assert not planned_source_changed(renewed, root)
    elif change in {'risk', 'remove', 'duplicate', 'invalid', 'missing'}:
        with pytest.raises(CatalogError):
            builder.preview(request)


def test_legacy_plans_and_local_tests_keep_whole_file_checks(planned_tau):
    """既有计划与本地代码测试保留全文件源码校验

    已有 TAU 计划不追溯改写，pytest 源码变更继续失效。

    :risk: no-external-side-effects
    """
    root, source, document, item, _, _ = planned_tau
    legacy = {k: v for k, v in item.items() if k != 'source_case_sha256'}
    source.write_text(json.dumps(document, indent=2))
    assert planned_source_changed(legacy, root)
    local = root / 'test_example.py'
    local.write_text('def test_example():\n    assert True\n')
    item = {'implementation': {'source': 'test_example.py', 'runner': 'pytest'},
            'source_sha256': hashlib.sha256(local.read_bytes()).hexdigest()}
    assert not planned_source_changed(item, root)
    local.write_text(local.read_text() + '# shared helper changed\n')
    assert planned_source_changed(item, root)


def test_preview_reads_shared_document_once_per_selection(planned_tau, monkeypatch):
    """同一份声明在一轮预览内读取一次，下一轮重新读取并匹配各用例。"""
    _, source, document, _, builder, request = planned_tau
    request["select"]["case_ids"] = [case["id"] for case in document["cases"]]
    reads = []
    original = type(source).read_bytes

    def read(path):
        if path == source:
            reads.append(path)
        return original(path)

    monkeypatch.setattr(type(source), "read_bytes", read)
    first = builder.preview(request)["selected"]
    assert len(first) == 2 and len(reads) == 1
    assert first[0]["source_case_sha256"] != first[1]["source_case_sha256"]
    source.write_text(json.dumps(document, indent=2))
    second = builder.preview(request)["selected"]
    assert len(reads) == 2
    assert first[0]["source_sha256"] != second[0]["source_sha256"]
    assert first[0]["source_case_sha256"] == second[0]["source_case_sha256"]


def test_local_group_rechecks_each_source_after_slot_wait(tmp_path, monkeypatch):
    """同文件多个用例共享一次核对，等待期间修改的文件不能执行旧计划。"""
    from types import SimpleNamespace
    from management_portal.features.test_framework import local_runs

    path = tmp_path / "test_local.py"
    path.write_text("def test_first(): pass\ndef test_second(): pass\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    items = [{"source_sha256": digest, "implementation": {
        "source": path.name, "entrypoint": f"{path.name}::test_{name}",
    }} for name in ("first", "second")]
    reads = []
    original = type(path).read_bytes

    def read(file):
        if file == path:
            reads.append(file)
        return original(file)

    def acquire(*args, **kwargs):
        assert len(reads) == 1
        path.write_text("# changed\n")
        return SimpleNamespace(release=lambda: None)

    monkeypatch.setattr(type(path), "read_bytes", read)
    monkeypatch.setattr(local_runs, "pytest_runtime_issue", lambda _: "")
    monkeypatch.setattr(local_runs.slots, "acquire", acquire)
    group = local_runs.PytestGroup({"item_indexes": [0, 1]}, items, root=tmp_path)
    results = []
    group.run(SimpleNamespace(patch=lambda _: None, result=lambda *result: results.append(result)))
    assert len(reads) == 2
    assert [(x[0], x[1]) for x in results] == [(0, "error"), (1, "error")]
