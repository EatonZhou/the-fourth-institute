"""Embedded duty ownership, independent pins and transactional Family role reordering.

:module: platform.core
"""

from copy import deepcopy

from tests.support.family_familize_test_support import lineage, charters, future_creation_store  # noqa: F401
from tests.support.isa_test_support import ok, run


def test_family_role_order_is_private_and_pin_is_independent(lineage):
    catalog = {t["builtin_key"]: t for t in ok("ListTemplates")["templates"] if t["builtin_key"]}
    family = catalog["family"]
    steward = catalog["family_role_steward"]
    keys = [d["key"] for d in steward["body"]["duties"]]
    body = deepcopy(family["body"])
    body["role_duty_orders"] = {"steward": {"version": steward["version"], "keys": keys[::-1]}}
    template = {"kind": "familize", "title": "自定义 Family", "body": body}
    preview = ok("GetTemplateCreatePreview", {"template": template})["template"]
    projected = preview["editor"]["graph"]["body"]["presentation"]["residents"]["steward_resident"]["duties"]
    assert [d["key"] for d in projected] == keys[::-1]
    result = ok("CreateTemplate", {"template": template})["template"]
    assert "role_duty_orders" not in result["body"]
    assert result["body"]["role_templates"]["router"] == body["role_templates"]["router"]
    new_steward = ok("GetTemplate", {"template_id": result["body"]["role_templates"]["steward"]})["template"]
    assert new_steward["template_id"] != steward["template_id"]
    assert [d["key"] for d in new_steward["body"]["duties"]] == keys[::-1]
    assert ok("GetTemplate", {"template_id": steward["template_id"]})["template"]["body"] == steward["body"]
    entry = new_steward["body"]["duties"][0]
    origin = {
        "template_id": new_steward["template_id"],
        "duty_key": entry["key"],
        "version": new_steward["version"],
    }
    pin = ok(
        "CreateTemplate",
        {
            "template": {
                "kind": "structure",
                "targets": ["resident"],
                "title": entry["title"],
                "parameters": entry["parameters"],
                "body": {**entry["body"], "source_duty": origin},
            }
        },
    )["template"]
    assert pin["body"]["source_duty"] == origin
    pin["body"]["duty"]["description"] = "独立修改"
    ok("UpdateTemplate", {"template_id": pin["template_id"], "template": {"body": pin["body"]}})
    assert (
        ok("GetTemplate", {"template_id": new_steward["template_id"]})["template"]["body"]["duties"][0]
        == entry
    )
    body["role_duty_orders"]["steward"]["version"] -= 1
    assert run("CreateTemplate", {"template": template}).error


def test_publication_migrates_catalogue_and_applied_source_atomically(lineage, charters):
    from psycopg.types.json import Jsonb
    from management_common.portal.database import portal_database
    from management_portal.society_service.templates import builtins, persistence, store
    from management_portal.society_service.templates.registry import now
    from management_portal.society_service.templates.registry import template_id
    from tests.support.family_familize_test_support import graph, resident

    role = ok("GetTemplate", {"template_id": template_id("family_role_router")})["template"]
    applied = ok("Familize", {"lineage_id": lineage, "resident_ids": [resident(lineage, "Member")]})
    before = graph(lineage)
    block = next(
        b
        for b in before["function_blocks"]
        if b.get("duty", {}).get("parameters", {}).get("family_task") == "route"
    )
    (entry,) = role["body"]["duties"]
    old_id = template_id("family_duty_route")
    old = {
        **entry,
        "template_id": old_id,
        "kind": "structure",
        "category": "apply",
        "description": "",
        "targets": ["resident"],
        "builtin_key": "family_duty_route",
    }
    old.pop("key")
    source = {k: deepcopy(role[k]) for k in (*store.CONTENT, "template_id", "builtin_key")}
    source["body"]["duties"] = [old_id]
    # Install a reference-form role and a duty with a local guide edit.
    with store.database().transaction("templates") as connection:
        rows = {r["template_id"]: r for r in store.read_rows(connection, "templates")}
        for row in (source, old):
            digest = store.content_hash(row)
            rows[row["template_id"]] = {
                **rows.get(row["template_id"], rows[role["template_id"]]),
                **row,
                "builtin_source": digest,
            }
            connection.execute(
                "INSERT INTO builtin_template_sources(builtin_key,template_id,declaration,content_hash) VALUES (%s,%s,%s,%s) ON CONFLICT (builtin_key) "
                "DO UPDATE SET declaration=excluded.declaration,content_hash=excluded.content_hash",
                (row["builtin_key"], row["template_id"], Jsonb(row), digest),
            )
        rows[old_id]["body"] = deepcopy(old["body"])
        rows[old_id]["body"]["duty"]["memory"]["prompt"] = "用户修改过的指南"
        rows[role["template_id"]]["version"] += 1
        store._write(connection, [rows[role["template_id"]], rows[old_id]])
        release = dict(source, store_id="store-123456789abc", version=1, publisher="user",
                       source_template_id=role["template_id"], active=True, published_at=now(),
                       updated_at=now(), release_note="", dependency_versions={})
        persistence.save_release(connection, release)
    old_params = {**block["duty"]["parameters"], "source": {"template_id": old_id, "version": 1}}
    with portal_database(schema="society").transaction() as connection:
        connection.execute(
            "UPDATE function_blocks SET template_id=%s WHERE function_block_id=%s", (old_id, block["id"])
        )
        connection.execute(
            "UPDATE function_block_duties SET parameters=%s WHERE function_block_id=%s",
            (Jsonb(old_params), block["id"]),
        )
    from scripts.maintenance.questions import embed_templates
    report = embed_templates()
    store.install_builtins(builtins.definitions())
    assert report == {
        "templates": [role["template_id"]],
        "store_items": [release["store_id"]],
        "removed": [old_id],
        "installed_sources": 1,
    }
    with store.database().read() as connection:
        saved = [r["snapshot"] for r in connection.execute(
            "SELECT snapshot FROM template_store_versions WHERE store_id=%s ORDER BY version",
            (release["store_id"],))]
        assert len(saved) == 2 and saved[0]["body"]["duties"] == [old_id]
        assert saved[1]["body"]["duties"][0]["key"] == entry["key"]
        listing = persistence.active_item(connection, release["store_id"])
        assert listing["version"] == 2 and listing["content_hash"] == saved[1]["content_hash"]
    installed = store.get(role["template_id"])
    assert installed["body"]["duties"][0]["body"]["duty"]["memory"]["prompt"] == "用户修改过的指南"
    after = graph(lineage)
    assert after["program"] == before["program"]
    assert [b["id"] for b in after["function_blocks"]] == [b["id"] for b in before["function_blocks"]]
    assert applied["function_block_id"] in {b["id"] for b in after["function_blocks"]}
    actual = next(b for b in after["function_blocks"] if b["id"] == block["id"])
    assert actual["duty"]["memory"] == block["duty"]["memory"]
    assert actual["duty"]["parameters"]["source"] == {
        "template_id": role["template_id"],
        "duty_key": "route",
        "version": installed["version"],
    }
    report = embed_templates()
    store.install_builtins(builtins.definitions())
    assert report == {"templates": [], "store_items": [], "removed": [], "installed_sources": 0}
    assert store.get(role["template_id"])["version"] == installed["version"]


def test_review_effect_draft_inside_role(lineage):
    router = next(t for t in ok("ListTemplates")["templates"] if t.get("builtin_key") == "family_role_router")
    body = deepcopy(router["body"])
    effect = next(c for c in body["duties"][0]["body"]["components"] if c["kind"] == "effect")
    effect["config"]["script_draft"] = {"description": "返回候选结果", "script": 'output result="reviewed"'}
    template = ok(
        "CreateTemplate",
        {"template": {"kind": "role", "title": "候选角色", "body": body, "parameters": router["parameters"]}},
    )["template"]

    def nested_effect(record):
        return next(c for c in record["body"]["duties"][0]["body"]["components"] if c["key"] == effect["key"])

    assert run("PublishTemplate", {"template_id": template["template_id"]}).error
    confirmed = ok(
        "ConfirmTemplateScript",
        {
            "template_id": template["template_id"],
            "effect_id": f"route/{effect['key']}",
            "draft_hash": nested_effect(template)["config"]["script_draft"]["hash"],
        },
        version=template["version"],
    )["template"]
    assert nested_effect(confirmed)["config"]["script"] == 'output result="reviewed"'
    assert "script_draft" not in nested_effect(confirmed)["config"]


def test_live_effect_switch_creates_one_member_and_moves_route(lineage, monkeypatch):
    from tests.support.lineage_lifecycle_test_support import graph, resident

    sink = resident(lineage, "Receiver")
    settings = {"branches":["pass"], "semantic_prompt":"Keep matching packets", "program_script":'output pass="ok"'}
    created = ok("ApplyLineageChanges", {"lineage_id":lineage, "operations":[
        {"op":"create", "kind":"component", "ref":"flow", "value":{"kind":"effect", "title":"Filter",
         "control_kind":"filter", "control_settings":settings, "config":{"script":settings["program_script"]}}},
        {"op":"create", "kind":"wire", "ref":"out", "value":{"kind":"route", "source":"$ref:flow",
         "source_port":"output:pass", "target":sink}},
    ]})
    before = graph(lineage)
    req = {"lineage_id":lineage, "node_id":created["refs"]["flow"], "mode":"resident", "settings":settings}
    from management_portal import permission_system
    check = permission_system.allows_elements
    with monkeypatch.context() as limited:
        limited.setattr(permission_system, "allows_elements", lambda actor, checks:
            False if ("ApplyLineageChanges:update_wire", lineage) in checks else check(actor, checks))
        denied = run("ConfigureFlowControl", req, version=before["revision"])
        assert denied.error and denied.error["code"] == "instruction.forbidden"
    assert graph(lineage)["revision"] == before["revision"]
    result = ok("ConfigureFlowControl", req, version=before["revision"], key="convert-once")
    after = graph(lineage)
    assert result["node_id"].startswith("resident_")
    assert len(after["nodes"]) == len(before["nodes"]) + 1
    new = next(n for n in after["nodes"] if n["id"] == result["node_id"])
    assert new["control_kind"] == "filter" and new["control_settings"] == {**settings, "input_count": 2, "output_count": 1}
    assert not any(n["id"] == req["node_id"] for n in after["program"]["components"])
    assert next(w for w in after["program"]["wires"] if w["id"] == created["refs"]["out"])["source"] == new["id"]
    assert after["revision"] == before["revision"] + 1
    assert ok("ConfigureFlowControl", req, version=before["revision"], key="convert-once") == result


def test_custom_embedded_duty_with_real_control_member(lineage, charters):
    from tests.support.lineage_lifecycle_test_support import graph, resident
    catalog = {item["builtin_key"]:item for item in ok("ListTemplates")["templates"] if item["builtin_key"]}
    family = deepcopy(catalog["family"]["body"])
    entry = deepcopy(family["duties"][0])
    entry["key"] = "duty_0123456789ab"
    entry["title"] = "Custom gate"
    draft = entry["body"]
    draft["organization"].update(task=entry["key"], bindings=[], handoffs=[])
    draft["roles"] = [{"key":"ref__facade", "from":"target"},
                      {"key":"part_gate", "title":"Gate", "from":"new", "control_kind":"filter",
                       "control_settings":{"branches":["pass"], "semantic_prompt":"Gate"}}]
    draft["components"] = [{"key":"part_sink","kind":"effect", "config":{"script":"output result=true"}}]
    draft["wires"] = [{"key":"part_link","kind":"route","source":"part_gate","source_port":"output:pass","target":"part_sink"}]
    family["duties"].append(entry)
    saved = ok("CreateTemplate", {"template":{"kind":"familize","title":"With Gate","body":family}})["template"]
    member = resident(lineage, "Team member")
    ok("ApplyTemplate", {"template_id":saved["template_id"], "lineage_id":lineage,
                         "target":{"kind":"resident","resident_ids":[member]}})
    definition = graph(lineage)
    block = next(b for b in definition["function_blocks"] if b.get("duty",{}).get("parameters",{}).get("family_task") == entry["key"])
    refs = {e["key"]:e["id"] for e in block["elements"]}
    gate = next(n for n in definition["nodes"] if n["id"] == refs["part_gate"])
    assert gate["id"].startswith("resident_") and gate["control_kind"] == "filter"
    wire = next(w for w in definition["program"]["wires"] if w["id"] == refs["part_link"])
    assert (wire["source"], wire["source_port"],wire["target"]) == (gate["id"], "output:pass", refs["part_sink"])
