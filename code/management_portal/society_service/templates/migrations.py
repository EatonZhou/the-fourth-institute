"""Owner-run, in-place template data migrations at SocietyService startup."""

from __future__ import annotations

from copy import deepcopy
import logging
import json

from . import persistence, store

LOGGER = logging.getLogger(__name__)


def _rewrite_template(item: dict) -> tuple[dict, list[dict]]:
    result = deepcopy(item)
    rewrites: list[dict] = []
    if result.get("kind") == "structure":
        from ..lineage.port_migration import rewrite_template

        result, rewrites = rewrite_template(result)
    if result.get("builtin_key") == "leader_pulse":
        result["builtin_key"] = "progress_check"
        result["title"] = "定期检查进展"
    return result, rewrites


def migrate_port_components() -> dict:
    """Rewrite saved templates and shop snapshots without changing their IDs.

    Structure bodies are transformed in place. Store item versions keep their
    published version number while the stored snapshot bytes and digest move
    together in the same transaction. Repeated startup is a no-op.
    """
    from psycopg.types.json import Jsonb
    from .registry import now

    report = {
        "schema": "tfi.port-template-migration.v1",
        "templates": [],
        "builtin_sources": [],
        "store_items": [],
    }
    with persistence.database().transaction("templates") as connection:
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':port-template-migration-v1', 0))"
        )
        source_rows = persistence.read_rows(connection, "builtin_template_sources")
        old_sources = {str(row["builtin_key"]): row for row in source_rows}
        old_leader = old_sources.get("leader_pulse")
        progress = old_sources.get("progress_check")
        if old_leader and progress and old_leader["template_id"] != progress["template_id"]:
            raise ValueError("Leader Pulse 与 progress_check 模板身份冲突，拒绝迁移")

        migrated_sources: dict[str, dict] = {}
        for row in source_rows:
            declaration = row.get("declaration") or {}
            migrated, rewrites = _rewrite_template(declaration)
            key = "progress_check" if row["builtin_key"] == "leader_pulse" else str(row["builtin_key"])
            if key != row["builtin_key"] or migrated != declaration:
                migrated_sources[str(row["builtin_key"])] = {
                    "new_key": key,
                    "declaration": migrated,
                    "template_id": str(row["template_id"]),
                    "component_rewrites": rewrites,
                }
                report["builtin_sources"].append({
                    "template_id": str(row["template_id"]),
                    "old_key": str(row["builtin_key"]),
                    "new_key": key,
                    "components": rewrites,
                })

        # Move the builtin identity before writing declarations so uniqueness
        # constraints never observe two different templates under one key.
        if old_leader:
            connection.execute(
                "UPDATE installed_builtins SET builtin_key='progress_check' WHERE builtin_key='leader_pulse' "
                "AND NOT EXISTS (SELECT 1 FROM installed_builtins WHERE builtin_key='progress_check')"
            )
            connection.execute(
                "DELETE FROM installed_builtins WHERE builtin_key='leader_pulse' "
                "AND EXISTS (SELECT 1 FROM installed_builtins WHERE builtin_key='progress_check')"
            )
        for old_key, value in migrated_sources.items():
            if old_key == "leader_pulse":
                connection.execute(
                    "UPDATE builtin_template_sources SET builtin_key=%s,declaration=%s,content_hash=%s "
                    "WHERE builtin_key=%s",
                    (value["new_key"], Jsonb(value["declaration"]), store.content_hash(value["declaration"]), old_key),
                )
            else:
                connection.execute(
                    "UPDATE builtin_template_sources SET declaration=%s,content_hash=%s WHERE builtin_key=%s",
                    (Jsonb(value["declaration"]), store.content_hash(value["declaration"]), old_key),
                )

        new_source_by_key = {
            value["new_key"]: value["declaration"] for value in migrated_sources.values()
        }
        old_source_hashes = {
            key: store.content_hash(row["declaration"])
            for key, row in old_sources.items()
        }
        for row in persistence.read_rows(connection, "templates"):
            migrated, rewrites = _rewrite_template(row)
            if migrated == row:
                continue
            previous_key = str(row.get("builtin_key") or "")
            next_key = str(migrated.get("builtin_key") or previous_key)
            changes = {
                "template_id": row["template_id"],
                "kind": migrated["kind"],
                "category": migrated["category"],
                "title": migrated["title"],
                "description": migrated["description"],
                "targets": Jsonb(migrated["targets"]),
                "parameters": Jsonb(migrated["parameters"]),
                "body": Jsonb(migrated["body"]),
                "builtin_key": next_key or None,
                "version": int(row["version"]) + 1,
                "updated_at": now(),
                "updated_by": "portal",
            }
            baseline = row.get("builtin_source")
            old_declaration = old_sources.get(previous_key, {}).get("declaration")
            new_declaration = new_source_by_key.get(next_key)
            if baseline and old_declaration and new_declaration and baseline == old_source_hashes.get(previous_key):
                changes["builtin_source"] = store.content_hash(new_declaration)
            connection.execute(
                "UPDATE templates SET kind=%s,category=%s,title=%s,description=%s,targets=%s,parameters=%s,body=%s,"
                "builtin_key=%s,builtin_source=COALESCE(%s,builtin_source),version=%s,updated_at=%s,updated_by=%s "
                "WHERE template_id=%s",
                (
                    changes["kind"], changes["category"], changes["title"], changes["description"],
                    changes["targets"], changes["parameters"], changes["body"], changes["builtin_key"],
                    changes.get("builtin_source"), changes["version"], changes["updated_at"],
                    changes["updated_by"], changes["template_id"],
                ),
            )
            report["templates"].append({
                "template_id": str(row["template_id"]),
                "version_before": int(row["version"]),
                "version_after": int(row["version"]) + 1,
                "components": rewrites,
            })

        for row in persistence.store_items(connection):
            migrated, rewrites = _rewrite_template(row)
            if migrated == row:
                continue
            digest = store.content_hash(migrated)
            connection.execute(
                "UPDATE template_store_items SET title=%s,body=%s,content_hash=%s WHERE store_id=%s",
                (migrated["title"], Jsonb(migrated["body"]), digest, row["store_id"]),
            )
            report["store_items"].append({
                "store_id": str(row["store_id"]),
                "source_template_id": str(row["source_template_id"]),
                "version": int(row["version"]),
                "components": rewrites,
            })
    if any(report[key] for key in ("templates", "builtin_sources", "store_items")):
        LOGGER.warning("template_port_component_migration %s", json.dumps(report, ensure_ascii=False, sort_keys=True))
    return report
