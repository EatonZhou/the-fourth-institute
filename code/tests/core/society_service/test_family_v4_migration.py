"""Family upgrades preserve user fields and cell lifetime across a second run."""
import os
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb


def test_retired_state_and_guide_migration():
    script = (Path(__file__).resolve().parents[3] / "scripts/migrations/family_v4_retire.sql").read_text()
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"]) as db:
        db.execute("SET LOCAL search_path TO pg_temp")
        for table, columns in {
            "families": "family_id text,lineage_id text",
            "family_residents": "family_id text,resident_id text,role text",
            "lineage_edges": "edge_id text,lineage_id text,edge_type text,config_json jsonb",
            "function_block_elements": "element_id text,function_block_id text,element_key text",
            "lineage_shared_state": "lineage_id text,cells_json jsonb",
            "family_relays": "relay_json jsonb",
            "family_task_dispatches": "message_id text",
            "family_quota_reviews": "resident_id text",
            "family_quota_migrations": "resident_id text",
        }.items():
            db.execute(f"CREATE TEMP TABLE {table} ({columns})")
        db.execute("INSERT INTO families VALUES ('fbi_test','lineage')")
        db.execute("INSERT INTO family_residents VALUES ('fbi_test','facade','facade')")
        db.execute("INSERT INTO function_block_elements VALUES ('wire','fbi_test','route')")
        tasks = {"queue": {"guide": "自定义指南", "prompt": "评估成员队列，决定是否并行处理。\n${facts}\n指南：${guide_path}（${guide_version}）"},
                 "quota": {"guide": "obsolete"}}
        db.execute("INSERT INTO lineage_edges VALUES ('wire','lineage','route',%s)", (Jsonb(
            {"invoke_profiles": {"effect": {"arguments": {"family_tasks": {"value": tasks}}}}}),))
        old = "family_corrections_facade"
        db.execute("INSERT INTO lineage_shared_state VALUES ('lineage',%s)", (Jsonb({
            "revision": 2, "cells": {old: ["example"]}, "expires_at": {old: "2030-01-01"}}),))
        db.execute("INSERT INTO family_relays VALUES (%s)", (Jsonb({"progress": {}, "links": {"a": "b"}}),))
        db.execute(script)
        db.execute(script)
        assert db.execute("SELECT relay_json FROM family_relays").fetchone()[0] == {"links": {"a": "b"}}
        assert db.execute("SELECT config_json #> '{invoke_profiles,effect,arguments,family_tasks,value}' "
                          "FROM lineage_edges").fetchone()[0] == {"queue": {"guide": "自定义指南"}}
        state = db.execute("SELECT cells_json FROM lineage_shared_state").fetchone()[0]
        assert state["revision"] == 3
        assert state["cells"] == {"family.fbi_test.corrections": ["example"]}
        assert state["expires_at"] == {"family.fbi_test.corrections": "2030-01-01"}
        assert db.execute("SELECT to_regclass('family_task_dispatches'),to_regclass('family_quota_reviews'),"
                          "to_regclass('family_quota_migrations')").fetchone() == (None, None, None)


def test_retired_template_fields_and_role_references():
    from management_portal.society_service.templates.registry import template_id

    script = (Path(__file__).resolve().parents[3] / "scripts/migrations/family_v4_templates.sql").read_text()
    retired = template_id("family_duty_quota")
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"]) as db:
        db.execute("SET LOCAL search_path TO pg_temp")
        db.execute("CREATE TEMP TABLE templates(kind text,builtin_key text,body jsonb,parameters jsonb,"
                   "version integer,updated_at timestamptz)")
        for table in ("builtin_template_sources", "installed_builtins"):
            db.execute(f"CREATE TEMP TABLE {table}(builtin_key text)")
        db.execute("INSERT INTO templates VALUES ('role',NULL,%s,'[]',8,NULL)", (Jsonb({
            "duties": ["custom", retired], "duty_snapshots": {"custom": {}, retired: {}}}),))
        db.execute("INSERT INTO templates VALUES ('familize',NULL,%s,%s,5,NULL)", (Jsonb({
            "auto_migrate": True, "tasks": {"quota": {}, "queue": {"guide": "custom"}}}),
            Jsonb([{"name": "goal"}, {"name": "auto_migrate"}])))
        db.execute(script)
        db.execute(script)
        assert db.execute("SELECT body,version FROM templates WHERE kind='role'").fetchone() == (
            {"duties": ["custom"], "duty_snapshots": {"custom": {}}}, 9)
        assert db.execute("SELECT body,parameters,version FROM templates WHERE kind='familize'").fetchone() == (
            {"tasks": {"queue": {"guide": "custom"}}}, [{"name": "goal"}], 6)
