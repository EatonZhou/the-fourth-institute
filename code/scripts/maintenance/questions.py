"""Offline maintenance for Conversation recipients, templates, Tool selections and publication receipts.

Run from the integrated code directory with the instance writers stopped.
Each named phase commits independently. --check runs the same assertions then rolls back.
"""
import argparse
import json
import re
from collections import defaultdict

from psycopg import sql
from psycopg.types.json import Jsonb

from management_common.portal.database import portal_database
from management_common.state import changes
from management_portal.execution.resident.capability_settings import normalize_capability_config
from management_portal.resources.tool_store import get_tool_by_key, list_tools
from management_portal.society_service import background_tasks
from management_portal.society_service import user_pending_question_storage as storage
from management_portal.society_service.resident.conversation_stream import get_repository
from management_portal.society_service.templates import persistence
from management_portal.society_service.user_pending_questions import restore_source
from management_common.portal.database import _database_schema
from . import embed_family_duties


def embed_templates(connection=None):
    if connection is None:
        with persistence.database().transaction("templates") as c:
            return embed_templates(c)
    return embed_family_duties.migrate(connection, society_schema=_database_schema("society"))


def publication_receipts(connection):
    from scripts.migrate_release_state import migrate_publications
    return migrate_publications(connection.raw, _database_schema)


OLD_OPERATIONS = {
    "paper.translation_binding": "GetPaperTranslationBinding",
    "paper.export_bibtex": "ExportPaperBibtex",
    "pulse.read": "GetPulse",
    "pulse.publish": "PublishPulseItem",
    "pulse.unpublish": "UnpublishPulseItem",
    "telepus.weixin_notifications_read": "GetTelepusWeixinNotifications",
    "telepus.weixin_notifications_update": "UpdateTelepusWeixinNotifications",
    "telepus.weixin_start": "StartTelepusWeixinBinding",
    "telepus.weixin_read": "GetTelepusWeixinBinding",
    "telepus.weixin_pin": "SubmitTelepusWeixinPin",
    "telepus.weixin_unbind": "UnbindTelepusWeixin",
    "telepus.status": "GetTelepusStatus",
    "telepus.set_enabled": "SetTelepusEnabled",
    "telepus.telegram_bind": "BindTelepusContact",
    "telepus.telegram_unbind": "UnbindTelepusContact",
}


def convert_selections(entries, lookup, *, retired=None):
    """Convert known individual operations without broadening their enabled/required scopes."""
    result = {}
    for old in entries:
        entry = dict(old)
        ref = entry["ref"]
        if retired and ref in retired:
            ref = "application:" + retired[ref]
        if ref.startswith("application:"):
            suffix = ref.removeprefix("application:")
            op = OLD_OPERATIONS[suffix]
            module = lookup("builtin:" + suffix.split(".")[0])
            if op not in module["capabilities"] or "capabilities" in entry:
                raise ValueError(f"Cannot establish the operation scope of {ref}")
            entry.update(ref=module["resource_id"], capabilities=[op])
        elif ref.startswith("builtin:"):
            entry["ref"] = lookup(ref)["resource_id"]
        elif not re.fullmatch(r"tool_[0-9a-f]{12}", ref):
            raise ValueError(f"Unrecognized Tool selection {ref}")
        prior = result.get(entry["ref"])
        if prior:
            if any(prior.get(k, d) != entry.get(k, d) for k, d in (("required", False), ("enabled", True))):
                raise ValueError("The combined Tool selections have different enabled/required settings")
            if "capabilities" in prior and "capabilities" in entry:
                prior["capabilities"] = list(dict.fromkeys([*prior["capabilities"], *entry["capabilities"]]))
            else:
                prior.pop("capabilities", None)
        else:
            result[entry["ref"]] = entry
    converted = list(result.values())
    normalize_capability_config({"tools": converted})
    return converted


def tool_selections(c, *, apply=True):
    retired = {}
    for tool in list_tools():
        key = tool.get("tool_key", "")
        if key and key.startswith("portal:") and key != "portal:hatg_instruction":
            suffix = key.removeprefix("portal:")
            if suffix not in OLD_OPERATIONS or tool.get("mount") != {"type": "portal", "name": OLD_OPERATIONS[suffix]}:
                raise ValueError(f"Unknown retired Tool declaration {key}")
            retired[tool["resource_id"]] = suffix
    count = 0
    lock = " FOR UPDATE" if apply else ""
    for r in c.execute("SELECT resident_id,execution_settings_json FROM residents "
                       "WHERE execution_settings_json->'capability_config' ? 'tools'" + lock).fetchall():
        config = r["execution_settings_json"]["capability_config"]
        converted = convert_selections(config["tools"], get_tool_by_key, retired=retired)
        if converted == config["tools"]:
            continue
        if not apply:
            count += 1
            continue
        actual = c.execute("UPDATE residents SET execution_settings_json=jsonb_set(execution_settings_json,"
                           "'{capability_config,tools}',%s) WHERE resident_id=%s "
                           "RETURNING execution_settings_json", (Jsonb(converted), r["resident_id"])).fetchone()
        expected = {**r["execution_settings_json"], "capability_config": {**config, "tools": converted}}
        if actual["execution_settings_json"] != expected:
            raise ValueError("Tool selection readback differs")
        count += 1
    return count


def exists(c, relation):
    return c.execute("SELECT to_regclass(current_schema() || '.' || %s)", (relation,)).fetchone()[0] is not None


def migrate_questions(c):
    legacy = exists(c, "user_pending_requests")
    if exists(c, storage.TABLE):
        if legacy:
            raise ValueError("Both recipient indexes exist. Resolve the unexpected partial schema")
        return {"already_current": True}
    schema = c.execute("SELECT current_schema()").fetchone()[0]
    storage.create_schema(c)
    for source in changes.STATE.stream_sources:
        if source.table == "society." + storage.TABLE:
            for ddl in changes.source_ddl(schema, source):
                c.execute(ddl)
    c.execute("CREATE TEMP TABLE question_sources(rid text,mid text,PRIMARY KEY(rid,mid)) ON COMMIT DROP")
    ready = False
    if legacy:
        c.execute("LOCK TABLE user_pending_requests IN ACCESS EXCLUSIVE MODE")
        c.execute("INSERT INTO question_sources SELECT DISTINCT source_resident_id,source_message_id "
                  "FROM user_pending_requests")
        if exists(c, "lineage_meta"):
            ready = bool(c.execute("SELECT 1 FROM lineage_meta WHERE key='user_pending_requests' "
                                   "AND value='ready'").fetchone())
    if not ready:
        # Even an interrupted old backfill may have missed edited or artifact-backed messages.
        agent = sql.Identifier(portal_database(schema="agent").schema)
        c.execute(sql.SQL("INSERT INTO question_sources SELECT DISTINCT t.agent_id,p.message_id FROM "
                          "{}.agent_trace_ids t JOIN {}.chat_positions p ON t.trace_sequence_id=p.sequence_id "
                          "JOIN residents r ON r.resident_id=t.agent_id WHERE p.message_id IS NOT NULL "
                          "ON CONFLICT DO NOTHING").format(agent, agent))
    repairs = c.execute(f"SELECT * FROM {background_tasks.table()} WHERE kind=%s AND state IN "
                        f"{background_tasks.ACTIVE} FOR UPDATE", (background_tasks.REPAIR,)).fetchall()
    repairs_by_key = defaultdict(list)
    for repair in repairs:
        key = tuple(repair["payload"]["key"])
        repairs_by_key[key].append(repair)
        c.execute("INSERT INTO question_sources VALUES (%s,%s) ON CONFLICT DO NOTHING", key)

    repo = get_repository()
    after = ("", "")
    count = checked = 0
    while batch := c.execute("SELECT rid,mid FROM question_sources WHERE (rid,mid)>(%s,%s) "
                             "ORDER BY rid,mid LIMIT 256", after).fetchall():
        for source in batch:
            key = source["rid"], source["mid"]
            recipients = None
            old = []
            if legacy and key not in repairs_by_key:
                old = c.execute("SELECT user_id,resident_id,created_at FROM user_pending_requests WHERE "
                                "(source_resident_id,source_message_id)=(%s,%s)", key).fetchall()
                recipients = {r["user_id"]: r["resident_id"] for r in old} or None
            rows = restore_source(c, *key, repo, recipients=recipients)
            for original in old:
                c.execute(f"UPDATE {storage.TABLE} SET created_at=%s WHERE source_resident_id=%s AND "
                          "source_message_id=%s AND user_id=%s AND created_at IS DISTINCT FROM %s",
                          (original["created_at"], *key, original["user_id"], original["created_at"]))
            # Check the exact recipient, opening place, question kind and slot before retiring the old index.
            actual = c.execute(f"SELECT user_id,resident_id,kind,slot FROM {storage.TABLE} WHERE "
                               "(source_resident_id,source_message_id)=(%s,%s)", key).fetchall()
            if {(r["user_id"], r["resident_id"], r["kind"], r["slot"]) for r in actual} != {
                (r.user_id, r.resident_id, r.kind, r.slot) for r in rows
            }:
                raise ValueError("Recipient readback differs")
            count += len(actual)
            checked += 1
            for repair in repairs_by_key.get(key, ()):
                background_tasks.close(c, repair)
        after = batch[-1]["rid"], batch[-1]["mid"]
    if count != c.execute(f"SELECT count(*) FROM {storage.TABLE}").fetchone()[0]:
        raise ValueError("Recipient count differs")
    if legacy:
        c.execute("DROP TABLE user_pending_requests")
    return {"sources": checked, "slots": count, "repairs": len(repairs)}


def drop_metadata(c):
    if exists(c, "user_pending_requests") or not exists(c, storage.TABLE):
        raise ValueError("Migrate Conversation question recipients first")
    if not exists(c, "lineage_meta"):
        return 0
    c.execute("LOCK TABLE lineage_meta IN ACCESS EXCLUSIVE MODE")
    from management_portal.society_service import workspace_dependencies as fences

    schema = c.execute("SELECT current_schema()").fetchone()[0]
    body = fences._move_trigger_body(sql.Identifier(schema).as_string())
    if "lineage_meta" in body or not fences._move_triggers_installed(c, schema, body):
        raise ValueError("Install the resources Workspace advisory fence on both binding tables first")
    keys = {r["key"] for r in c.execute("SELECT key FROM lineage_meta").fetchall()}
    if keys - {"schema", "user_pending_requests", "user_pending_requests_cleanup_after"}:
        raise ValueError("Workspace epoch or unrecognized Lineage metadata keys remain")
    c.execute("DROP TABLE lineage_meta")
    if exists(c, "lineage_meta"):
        raise ValueError("Lineage metadata still exists")
    return len(keys)


PHASES = {"templates": embed_templates, "selections": tool_selections, "publications": publication_receipts,
          "questions": migrate_questions, "drop-meta": drop_metadata}


def run(phase, *, check):
    transaction = (persistence.database().transaction("templates") if phase == "templates"
                   else portal_database(schema="society").transaction())
    with transaction as c, c.raw.transaction(force_rollback=check):
        return PHASES[phase](c)



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=PHASES)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    # The offline process reads both owners in the selected database. Family
    # projection also obtains its Conversation repository through the bound ports.
    if args.phase == "questions":
        from types import SimpleNamespace
        from management_portal.execution.agent_data.data_store import get_agent_data_store
        from management_portal.society_service.application import configure_default_domain_ports
        from management_portal.society_service.domain_ports import execution_port

        configure_default_domain_ports()
        execution_port.bind(SimpleNamespace(agent_data=get_agent_data_store()))
    print(json.dumps(run(args.phase, check=args.check), ensure_ascii=False))
