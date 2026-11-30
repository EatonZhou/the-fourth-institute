from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy

from management_portal.society_service.templates import migrations, store


def _legacy_leader_pulse():
    return {
        "template_id": "template_0123456789ab",
        "kind": "structure",
        "category": "role",
        "title": "Leader Pulse",
        "description": "Periodic progress check",
        "targets": [],
        "parameters": [],
        "body": {"roles": [{"key": "target", "from": "lineage_leader"}],
                 "components": [], "wires": []},
        "builtin_key": "leader_pulse",
    }


def test_template_owner_migration_renames_saved_builtin_in_place_and_is_idempotent(monkeypatch):
    declaration = _legacy_leader_pulse()
    source_rows = [{"builtin_key": "leader_pulse", "template_id": declaration["template_id"],
                    "declaration": deepcopy(declaration), "content_hash": store.content_hash(declaration)}]
    saved_template = {
        **deepcopy(declaration), "version": 4, "builtin_source": store.content_hash(declaration),
        "created_at": None, "created_by": "portal", "updated_at": None, "updated_by": "portal",
        "installed_from_store_id": None, "installed_store_version": None, "installed_store_hash": None,
    }
    templates = [saved_template]

    class FakeConnection:
        @staticmethod
        def _unwrap(value):
            return getattr(value, "obj", value)

        def execute(self, sql, params=()):
            if "UPDATE builtin_template_sources SET builtin_key" in sql:
                new_key, body, digest, old_key = params
                row = next(row for row in source_rows if row["builtin_key"] == old_key)
                row.update(builtin_key=new_key, declaration=self._unwrap(body), content_hash=digest)
            elif "UPDATE builtin_template_sources SET declaration" in sql:
                body, digest, key = params
                row = next(row for row in source_rows if row["builtin_key"] == key)
                row.update(declaration=self._unwrap(body), content_hash=digest)
            elif "UPDATE templates SET" in sql:
                    values = (
                        "kind", "category", "title", "description", "targets", "parameters", "body",
                        "builtin_key", "builtin_source", "version", "updated_at", "updated_by", "template_id",
                    )
                    changes = dict(zip(values, params, strict=True))
                    row = next(row for row in templates if row["template_id"] == changes["template_id"])
                    row.update({key: self._unwrap(value) for key, value in changes.items()})
            return None

    class FakeDatabase:
        @contextmanager
        def transaction(self, _domain):
            yield FakeConnection()

    monkeypatch.setattr(migrations.persistence, "database", lambda: FakeDatabase())
    monkeypatch.setattr(migrations.persistence, "read_rows", lambda _connection, table:
                        deepcopy(source_rows if table == "builtin_template_sources" else templates))
    monkeypatch.setattr(migrations.persistence, "store_items", lambda _connection: [])

    first = migrations.migrate_port_components()
    assert first["builtin_sources"][0]["old_key"] == "leader_pulse"
    assert first["builtin_sources"][0]["new_key"] == "progress_check"
    assert source_rows[0]["builtin_key"] == "progress_check"
    assert source_rows[0]["declaration"]["title"] == "定期检查进展"
    assert templates[0]["version"] == 5
    assert templates[0]["builtin_key"] == "progress_check"
    assert templates[0]["body"]["roles"][0]["from"] == "target"
    assert migrations.migrate_port_components() == {
        "schema": "tfi.port-template-migration.v1", "templates": [],
        "builtin_sources": [], "store_items": [],
    }
