"""The Project list and a Project's overview read registry, index and team in one call.

:module: spec.design-governance
:design: decision_46c37026e8ea, decision_6591e7793116
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from management_portal import society_service
from management_portal.resources import isa as resource_isa
from management_portal.society_service.lineage import access_policy as lineage_access_policy; from management_portal.society_service import project_domain; from management_portal.society_service.resident import protocol as resident_protocol
from management_portal.society_service.lineage import aggregate as lineage_aggregate


def project(project_id, **attributes):
    return {"resource_id": project_id, "resource_type": "project", "title": project_id,
            "summary": f"{project_id} description", "source": {"modified_at": "2026-01-01T00:00:00Z"},
            "attributes": {"status": "active", "project_type": "academic", "ddl": "", "tags": [], **attributes}}


def resource(resource_id, resource_type, projects, modified_at):
    return {"resource_id": resource_id, "resource_type": resource_type, "title": resource_id.upper(),
            "url": f"/r/{resource_id}", "source": {"modified_at": modified_at},
            "attributes": {"project_ids": list(projects)}}


class Index:
    """Answers queries the way ResourceService filters them, a page at a time."""

    def __init__(self, records, state):
        self.records = records
        self.state = state

    def get(self, resource_id, *, actor):
        assert actor == "alice"
        return next((record for record in self.records if record["resource_id"] == resource_id), None)

    def query(self, *, actor, limit, offset=0, include_attributes=False, resource_types=(), projects=(), q=""):
        assert actor == "alice" and include_attributes
        found = [record for record in self.records
                 if (not resource_types or record["resource_type"] in resource_types)
                 and (not projects or set(projects) & set(record["attributes"].get("project_ids") or ()))
                 and (not q or q == record["resource_id"])]
        return {"resources": found[offset:offset + limit], "total": len(found)}

    def project_changes(self, project_ids, *, actor):
        assert actor == "alice"
        changed = {}
        for record in self.query(actor=actor, limit=5000, include_attributes=True, projects=project_ids)["resources"]:
            for project_id in set(project_ids) & set(record["attributes"].get("project_ids") or ()):
                changed[project_id] = max(changed.get(project_id, ""), record["source"]["modified_at"])
        return changed

    def projection_state(self, adapter):
        assert adapter == "project"
        return self.state


def team(resident="", lineages=(), running=0):
    return {"project_resident_id": resident, "project_lineage_id": "lineage_000000000001" if resident else "",
            "lineages": list(lineages), "resident_count": 1 + sum(item["member_count"] for item in lineages),
            "running_resident_count": running}


def use(monkeypatch, index, teams):
    from management_portal.identity import avatar_store

    monkeypatch.setattr(resource_isa, "_service", lambda: index)
    monkeypatch.setattr(avatar_store, "get_scope_avatar",
                        lambda kind, object_id: {"kind": "sprite", "sprite_index": 3} if object_id == "Zeta" else None)
    monkeypatch.setattr(avatar_store, "get_scope_avatars",
                        lambda kind, ids: {key: avatar_store.get_scope_avatar(kind, key) for key in ids})
    calls = []

    def project_teams(project_ids, actor):
        calls.append((list(project_ids), actor))
        return {project_id: teams[project_id] for project_id in project_ids}

    monkeypatch.setattr(project_domain, "project_teams", project_teams)
    return calls


def test_project_list_reads_only_visible_avatar_metadata_once(monkeypatch, isolated_portal_case):
    from management_common.postgres.database import PostgresConnection
    from management_portal.identity import avatar_store

    with isolated_portal_case():
        ids = [f'Project {i}' for i in range(32)]
        index = Index([project(name) for name in ids], {"project_ids": ids})
        avatar = avatar_store.scope_avatar_store()
        avatar.update('project:' + ids[2], {"kind": "sprite", "sprite_index": 3})
        avatar.update('project:hidden', {"kind": "sprite", "sprite_index": 4})
        monkeypatch.setattr(resource_isa, '_service', lambda: index)
        monkeypatch.setattr(resource_isa, 'society', lambda: SimpleNamespace(project_teams=lambda *_: {}))
        reads = []
        execute = PostgresConnection.execute
        def count(connection, statement, parameters=None, **keywords):
            if 'FROM avatars' in statement:
                reads.append(parameters)
            return execute(connection, statement, parameters, **keywords)
        monkeypatch.setattr(PostgresConnection, 'execute', count)
        result = resource_isa.list_projects(invocation())['projects']
        assert [row['project_id'] for row in result] == ids
        assert [row['avatar'] for row in result if row['avatar']] == [avatar_store.sprite(3)]
        assert len(reads) == 1
        assert set(reads[0][1]) == {'project:' + name for name in ids}


def invocation(**arguments):
    return SimpleNamespace(caller="alice", argument=arguments.get)


@pytest.mark.parametrize("metadata", [{"schema_version": 1}, {}, {"schema_version": 999}, {"schema_version": None}])
def test_project_list_carries_registry_fields_and_signals_in_registry_order(monkeypatch, metadata):
    """ListProjects 按登记顺序列出项目，并带团队规模、运行中的 Resident 数和最近变化时间"""
    lineage = {"lineage_id": "lineage_000000000002", "title": "Speed", "leader_resident_id": "resident_000000000002",
               "member_count": 3, "running_count": 1}
    index = Index([
        project("Zeta", tags=["robot"], ddl="2026-12-31"), project("Alpha", status="paused"),
        resource("decision_000000000001", "decision", ["Zeta"], "2026-10-02T00:00:00Z"),
        resource("paper_000000000001", "paper", ["Zeta", "Alpha"], "2026-10-05T00:00:00Z"),
        resource("decision_000000000002", "decision", ["Zeta"], "2026-10-09T00:00:00Z"),
    ], {**metadata, "project_ids": ["Zeta", "Alpha"], "status_vocab": ["active", "paused"]})
    calls = use(monkeypatch, index, {"Zeta": team("resident_000000000001", [lineage], running=2),
                                     "Alpha": team()})
    result = resource_isa.list_projects(invocation())
    assert calls == [(["Zeta", "Alpha"], "alice")]
    assert result["status_vocab"] == ["active", "paused"]
    zeta, alpha = result["projects"]
    assert zeta == {"project_id": "Zeta", "status": "active", "project_type": "academic",
                    "description": "Zeta description", "ddl": "2026-12-31", "tags": ["robot"],
                    "avatar": {"kind": "sprite", "sprite_index": 3}, "project_resident_id": "resident_000000000001", "lineage_count": 1, "resident_count": 4,
                    "running_resident_count": 2, "last_changed_at": "2026-10-09T00:00:00Z"}
    assert (alpha["project_id"], alpha["status"], alpha["lineage_count"]) == ("Alpha", "paused", 0)
    assert alpha["last_changed_at"] == "2026-10-05T00:00:00Z"
    assert index.state == {**metadata, "project_ids": ["Zeta", "Alpha"], "status_vocab": ["active", "paused"]}


@pytest.mark.parametrize("state, message", [
    ([], "must be an object"),
    ({"project_ids": "Demo"}, "project_ids must be an array"),
    ({"status_vocab": "active"}, "status_vocab must be an array"),
])
def test_project_list_rejects_unreadable_projection_fields(monkeypatch, state, message):
    use(monkeypatch, Index([], state), {})
    with pytest.raises(RuntimeError, match=message):
        resource_isa.list_projects(invocation())


def test_project_overview_counts_resources_and_lists_recent_changes_without_the_team(monkeypatch):
    """GetProject 按类型计数资源、按时间列出最近修改，团队对象不计入，团队由 SocietyService 给出

    结果带项目可用的状态；include_resources=false 时不查项目下的资源，只给登记信息、摘要与团队。
    """
    from management_portal.resources.providers import project as project_provider

    records = [project("Demo", tags=["vla"])]
    records += [resource(f"decision_{index:012x}", "decision", ["Demo"], f"2026-10-{index:02d}T00:00:00Z")
                for index in range(1, 25)]
    records += [resource("lineage_00000000000a", "lineage", ["Demo"], "2026-11-01T00:00:00Z"),
                resource("resident_00000000000a", "resident", ["Demo"], "2026-11-01T00:00:00Z"),
                resource("paper_00000000000a", "paper", ["Demo"], "2026-10-30T00:00:00Z"),
                resource("decision_0000000000ff", "decision", ["Other"], "2026-12-01T00:00:00Z")]
    article = resource("article_111111111111", "article", ["Demo"], "2026-01-01T00:00:00Z")
    article["url"] = "/resource/article?item=article_111111111111"
    records.append(article)
    the_team = team("resident_000000000001")
    index = Index(records, {"status_vocab": ["active", "paused"]})
    use(monkeypatch, index, {"Demo": the_team})
    monkeypatch.setattr(project_provider, "project_summary", lambda project_id: {"exists": True, "text": "# Demo"})
    scans = []
    query = index.query

    def scanning(**kwargs):
        if kwargs.get("projects"):
            scans.append(tuple(kwargs["projects"]))
        return query(**kwargs)

    index.query = scanning
    light = resource_isa.get_project(invocation(project_id="Demo", include_resources=False))
    assert (light["resource_counts"], light["recent_changes"], scans) == ({}, [], [])
    assert (light["team"], light["summary"]["text"], light["status_vocab"]) == (the_team, "# Demo", ["active", "paused"])
    result = resource_isa.get_project(invocation(project_id="Demo"))
    assert scans == [("Demo",)]
    assert result["status_vocab"] == ["active", "paused"]
    assert result["resource_counts"] == {"decision": 24, "paper": 1, "article": 1}
    assert result["single_resource_urls"] == {"article": article["url"], "paper": "/r/paper_00000000000a"}
    assert all(entry["resource_type"] != "article" for entry in result["recent_changes"])
    assert [item["resource_id"] for item in result["recent_changes"]][:2] == ["paper_00000000000a", "decision_000000000018"]
    assert len(result["recent_changes"]) == resource_isa.RECENT_PROJECT_CHANGES
    assert result["recent_changes"][0] == {"resource_id": "paper_00000000000a", "resource_type": "paper",
                                           "title": "PAPER_00000000000A", "url": "/r/paper_00000000000a",
                                           "modified_at": "2026-10-30T00:00:00Z"}
    assert result["team"] == the_team
    assert result["summary"]["text"] == "# Demo"
    assert result["project"]["resource_id"] == "Demo" and "project_id" not in result["project"]
    assert (result["project"]["status"], result["project"]["tags"]) == ("active", ["vla"])
    assert "state" not in result


def test_project_projections_exclude_unused_team_summary_and_resource_reads(monkeypatch):
    """项目页的第二次读取不再装配团队和摘要，地图不读文件或统计资源。"""
    from management_portal.resources.providers import project as provider
    from management_portal.hatg.contracts import InstructionError
    index = Index([project("Demo"), resource("paper_000000000001", "paper", ["Demo"], "2026-10-01")], {})
    calls = use(monkeypatch, index, {"Demo": team()})
    def unexpected(*args, **kwargs):
        raise AssertionError("unrequested content")
    monkeypatch.setattr(provider, "project_summary", unexpected)
    monkeypatch.setattr(index, "projection_state", unexpected)
    counts = resource_isa.get_project(invocation(project_id="Demo", view="resources"))
    assert calls == [] and set(counts) == {"resource_counts", "single_resource_urls", "recent_changes"}
    assert counts["resource_counts"] == {"paper": 1}
    assert counts["single_resource_urls"] == {"paper": "/r/paper_000000000001"}
    monkeypatch.setattr(index, "query", unexpected)
    info = resource_isa.get_project(invocation(project_id="Demo", view="team"))
    assert len(calls) == 1 and set(info) == {"project", "team"}
    assert info["project"]["description"] == "Demo description" and "attributes" not in info["project"]
    with pytest.raises(InstructionError):
        resource_isa.get_project(invocation(project_id="Demo", view="team", include_resources=False))


def test_project_reads_get_team_on_the_request_thread(monkeypatch):
    import threading

    index = Index([project("Demo"), resource("paper_000000000001", "paper", ["Demo"], "2026-10-05T00:00:00Z")],
                  {"schema_version": 1, "project_ids": ["Demo"], "status_vocab": []})
    use(monkeypatch, index, {"Demo": team()})
    reader = threading.current_thread()

    def project_teams(project_ids, actor):
        assert threading.current_thread() is reader
        return {project_id: team() for project_id in project_ids}

    monkeypatch.setattr(project_domain, "project_teams", project_teams)
    monkeypatch.setattr(society_service, "get_society_service", lambda: pytest.fail("reverse Society dispatch"))
    assert resource_isa.list_projects(invocation())["projects"][0]["last_changed_at"] == "2026-10-05T00:00:00Z"
    assert resource_isa.get_project(invocation(project_id="Demo"))["resource_counts"] == {"paper": 1}


def test_project_team_is_its_readable_lineages_with_leaders_and_running_members(monkeypatch):
    """Project 的团队由它能读到的 Project 层与普通 Lineage 组成，个人与 User 层 Lineage 不算在内"""
    rows = [
        {"lineage_id": "lineage_00000000000a", "project_id": "Demo", "title": "Project Lineage",
         "leader_resident_id": "resident_00000000000a", "principal_hierarchy": {"level": "project"}},
        {"lineage_id": "lineage_00000000000b", "project_id": "Demo", "title": "Vision",
         "leader_resident_id": "resident_00000000000b", "principal_hierarchy": {"level": "lineage"}},
        {"lineage_id": "lineage_00000000000c", "project_id": "Demo", "title": "Hidden",
         "leader_resident_id": "resident_00000000000c", "principal_hierarchy": {"level": "lineage"}},
        {"lineage_id": "lineage_00000000000d", "project_id": "Demo", "title": "AMA", "lineage_membership": "personal",
         "leader_resident_id": "resident_00000000000d", "principal_hierarchy": {"level": "lineage"}},
        {"lineage_id": "lineage_00000000000e", "project_id": "Other", "title": "Elsewhere",
         "leader_resident_id": "resident_00000000000e", "principal_hierarchy": {"level": "lineage"}},
    ]
    nodes = {"lineage_00000000000a": ["resident_00000000000a", "resident_00000000000b"],
             "lineage_00000000000b": ["resident_00000000000b", "resident_000000000001", "resident_000000000002"]}

    class Catalog:
        def leader_records(self, resident_ids):
            return [{"lineage_id": row["lineage_id"], "resident_id": row["leader_resident_id"]}
                    for row in rows if row["leader_resident_id"] in resident_ids]

        def team_records(self, project_ids):
            assert project_ids == ["Demo", "Empty"]
            return [dict(row, is_project_entry=row["principal_hierarchy"]["level"] == "project") for row in rows
                    if row["project_id"] in project_ids and row.get("lineage_membership") != "personal"]

        def listing_graph_summaries(self, lineage_ids):
            assert sorted(lineage_ids) == ["lineage_00000000000a", "lineage_00000000000b"]
            return {lineage_id: {"lineage_node_ids": nodes[lineage_id]} for lineage_id in lineage_ids}

    monkeypatch.setattr(lineage_aggregate, "lineage_catalog_store", lambda: Catalog())
    monkeypatch.setattr(lineage_access_policy, "changeable_ids",
                        lambda actor, owners, instruction, parameter: set(owners) - {"lineage_00000000000c"})
    monkeypatch.setattr(resident_protocol, "read_work_states", lambda ids: {
        resident_id: "running" if resident_id in {"resident_00000000000a", "resident_000000000002"}
                      else "idle" for resident_id in ids})
    teams = project_domain.project_teams(["Demo", "Empty"], "alice")
    assert teams["Empty"] == {"project_resident_id": "", "project_lineage_id": "", "lineages": [],
                              "resident_count": 0, "running_resident_count": 0}
    # The Project Lineage's reference to the Vision Leader is not a second member.
    assert teams["Demo"] == {
        "project_resident_id": "resident_00000000000a", "project_lineage_id": "lineage_00000000000a",
        "lineages": [{"lineage_id": "lineage_00000000000b", "title": "Vision",
                      "leader_resident_id": "resident_00000000000b", "member_count": 3, "running_count": 1}],
        "resident_count": 4, "running_resident_count": 2,
    }
    # The actor can still read the team when its Leader's Chat isn't visible.
    monkeypatch.setattr(lineage_access_policy, "changeable_ids",
                        lambda actor, owners, instruction, parameter: set(owners) - {
                            "lineage_00000000000c", "resident_00000000000b", "resident_00000000000a"})
    restricted = project_domain.project_teams(["Demo", "Empty"], "alice")["Demo"]
    assert restricted["project_resident_id"] == teams["Demo"]["project_resident_id"]
    assert restricted["project_chat_available"] is False
    assert restricted["lineages"] == [{**teams["Demo"]["lineages"][0], "leader_chat_available": False}]
    assert restricted["resident_count"] == teams["Demo"]["resident_count"]


def test_team_query_filters_projects_and_personal_rows_before_assembly(isolated_portal_case):
    with isolated_portal_case():
        catalog = lineage_aggregate.lineage_catalog_store()
        with catalog.state_store.database.transaction() as connection:
            connection.execute("CREATE TEMP TABLE lineages (lineage_id text, project_id text, title text, "
                               "leader_resident_id text, is_project_entry boolean, lineage_membership text) ON COMMIT DROP")
            connection.execute("INSERT INTO lineages VALUES ('A','one','a','r',true,NULL), "
                               "('B','one','b','s',false,'personal'), ('C','two','c','t',false,NULL)")
            assert catalog.team_records(['one']) == [dict(lineage_id='A', project_id='one', title='a',
                                                          leader_resident_id='r', is_project_entry=True)]
            assert catalog.team_records([]) == []
