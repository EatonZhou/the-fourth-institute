from pathlib import Path

"""Published and draft legacy deliverables retire together; no content enters the deletion ledger."""
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from management_common.state import deletions
from scripts.migrations import state_cutover_resource as migrate
from tests.support.feature_storage_installation_support import configured, runtime


def test_retired_history_holds_identity_without_private_documents(configured):
    original = "deliverable_0123456789ab"
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        migrate.prepare_deletions(conn)
        archive = migrate.rel("resource_registry", "deliverable_records")
        revisions = migrate.rel("resource_registry", "deliverable_revision_records")
        conn.execute(
            f"CREATE TABLE {archive}(document_id text PRIMARY KEY,document_json jsonb)"
        )
        conn.execute(
            f"CREATE TABLE {revisions}(document_id text PRIMARY KEY,document_json jsonb)"
        )
        conn.execute(
            f"INSERT INTO {archive} VALUES (%s,%s)",
            (
                original,
                Jsonb(
                    {
                        "title": "Old result",
                        "project_id": "sample",
                        "created_by": "author",
                    }
                ),
            ),
        )
        conn.execute(
            f"INSERT INTO {revisions} VALUES (%s,%s)",
            (original + "/1", Jsonb({"body": "private draft"})),
        )
        index = migrate.rel("resource_release", "resource_index_records")
        from management_common.portal.database import _database_schema
        from psycopg import sql

        conn.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                sql.Identifier(_database_schema("resource_release"))
            )
        )
        conn.execute(
            f"CREATE TABLE {index}(resource_id text PRIMARY KEY,record_json jsonb)"
        )
        conn.execute(
            f"INSERT INTO {index} VALUES (%s,%s),(%s,%s)",
            (
                original,
                Jsonb({"resource_type": "deliverable"}),
                "unrelated",
                Jsonb({"resource_type": "article"}),
            ),
        )
        migrate.migrate(conn)
        migrate.verify(conn)
        entry = deletions.get(conn, "deliverable", original)
        assert (entry["title"], entry["project_id"]) == ("Old result", "sample")
        assert entry["owner_id"] == "author"
        assert conn.execute(f"SELECT resource_id FROM {index}").fetchall() == [
            {"resource_id": "unrelated"}
        ]
        assert "private draft" not in repr(entry)
        assert (
            conn.execute("SELECT to_regclass(%s) r", (revisions,)).fetchone()["r"]
            is None
        )


def test_removed_isa_routes_and_prompt_guidance(configured):
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.features import registry as portal_features
    from management_portal.web import serve_management_portal
    from management_portal.permission_system.scheme.repository import Schemes
    from management_portal.resources import isa

    assert "ListDeliverables" not in instruction_catalog()
    assert "ListDeliverables" not in isa.HANDLERS
    assert not {"resident_results", "deliverable_archive"} & {
        key for key, _ in portal_features.contributions("web.routes")
    }
    routes = serve_management_portal._portal_route_definitions()
    assert not any(
        r.path == "/results" or r.path.startswith("/api/results") for r in routes
    )
    root = Path(__file__).resolve().parents[3]
    prompt = (root / "core_skills/tfi-agent-rule/portal-resident.md").read_text()
    assert (
        "ListDeliverables" not in prompt
        and "resident-results.md" not in prompt
        and "`deliverable`" not in prompt
    )
    assert not (root / "core_skills/tfi-agent-rule/resident-results.md").exists()
    # The existing owner filters retired instruction classifications when
    # loading saved schemes; no live SQL or permission relaxation is needed.
    schemes = Schemes(None)
    from management_portal.permission_system.scheme.repository import (
        builtin_documents,
        install_published_builtins,
    )

    schemes.store.install()
    install_published_builtins(builtin_documents(), store=schemes.store)
    rules = schemes.get(schemes.builtin_ids()[0])["rules"]
    rules["instructions"]["ListDeliverables"] = {"a": "@viewer", "r": "@shared"}
    compiled = schemes.compile(rules, saved=True)
    assert not compiled.unmapped()
    assert not compiled.slots("ListDeliverables")
