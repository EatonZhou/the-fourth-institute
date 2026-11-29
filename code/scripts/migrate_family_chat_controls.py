"""Explicit one-time LineageData v65 → v66 conversion of Family chat controls.

The old M excluded routing and hid the conversation. Preserve that routing
choice as Exclude, stop hiding history, and leave the new notification Mute
off. Existing requests keep exactly their frozen routing choice. Default is
a complete conversion and validation followed by rollback; --apply commits.
Coordinate the schema switch with loading the v66 SocietyService code.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.portal_database import portal_database
from management_portal.society_service import state_store


def _install_reporting_column(connection) -> dict:
    """Explicit additive owner migration; called by the authorized integrator."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init', 0))")
    relation = connection.execute(
        "SELECT relkind FROM pg_class WHERE oid=to_regclass("
        "quote_ident(current_schema()) || '.resident_execution_configuration')").fetchone()
    if not relation or relation["relkind"] not in {"r", "p"}:
        raise ValueError("Reporting upgrade requires a Resident configuration table")
    columns = {r["column_name"]:r for r in connection.execute(
        "SELECT column_name,data_type,is_nullable FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name='resident_execution_configuration'").fetchall()}
    expected = {"resident_id": {"text"}, "execution_settings_json": {"text", "jsonb", "json"},
                "harness_config_json": {"text", "jsonb", "json"}}
    for name, types in expected.items():
        if name not in columns or columns[name]["data_type"] not in types:
            raise ValueError(f"Unexpected Resident configuration column: {name}")
    # Fresh owner schemas store objects as JSONB; the additive legacy upgrade
    # uses TEXT. Both are readable/writable by the same configuration owner.
    if "reporting_json" in columns and (columns["reporting_json"]["data_type"] not in {"text", "jsonb"}
                                       or columns["reporting_json"]["is_nullable"] != "YES"):
        raise ValueError("Reporting column must be nullable TEXT or JSONB")
    version = None
    if connection.execute("SELECT to_regclass(quote_ident(current_schema()) || '.lineage_meta') AS name").fetchone()["name"]:
        version = connection.execute(
            "SELECT to_jsonb(meta)->>'value' AS value FROM lineage_meta meta "
            "WHERE to_jsonb(meta)->>'key'='schema'").fetchone()
    if "reporting_json" not in columns:
        connection.execute("ALTER TABLE resident_execution_configuration ADD COLUMN reporting_json TEXT")
    return {"schema":str(version["value"] or "") if version else "", "changed":"reporting_json" not in columns,
            "default":{"initiative":"off","quality":"medium"}}

def convert(connection):
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init', 0))")
    connection.execute('LOCK TABLE family_chat_preferences, family_chat_inputs IN ACCESS EXCLUSIVE MODE')
    tables = [('family_chat_preferences', 'actor'), ('family_chat_inputs', 'message_id')]
    columns = {table: {r['column_name'] for r in connection.execute(
        'SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s',
        (table,)).fetchall()} for table, _ in tables}
    legacy = {table: {'facade_id', key, 'muted_member_ids', 'solo_member_id'} for table, key in tables}
    current = {table: {'facade_id', key, 'excluded_member_ids', 'solo_member_id'} for table, key in tables}
    current['family_chat_preferences'].add('muted_member_ids')
    if columns == current:
        _install_reporting_column(connection)
        if not state_store.lineage_data_schema_matches(connection):
            raise ValueError('Current LineageData has an unexpected structure')
        return {'schema': state_store.LINEAGE_DATA_SCHEMA, 'changed': False}
    if columns != legacy:
        raise ValueError('Unexpected or mixed Family control structure')
    before = {}
    for table, key in tables:
        before[table] = [tuple(r) for r in connection.execute(
            f'SELECT facade_id,{key},muted_member_ids,solo_member_id FROM {table} ORDER BY facade_id,{key}').fetchall()]
        connection.execute(f'ALTER TABLE {table} RENAME COLUMN muted_member_ids TO excluded_member_ids')
    connection.execute("ALTER TABLE family_chat_preferences ADD COLUMN muted_member_ids TEXT[] NOT NULL DEFAULT '{}'")
    for table, key in tables:
        after = [tuple(r) for r in connection.execute(
            f'SELECT facade_id,{key},excluded_member_ids,solo_member_id FROM {table} ORDER BY facade_id,{key}').fetchall()]
        if before[table] != after:
            raise ValueError('Family control identity or routing snapshot changed')
    connection.execute("UPDATE lineage_meta SET value=%s WHERE key='schema'", (state_store.LINEAGE_DATA_SCHEMA,))
    _install_reporting_column(connection)
    if not state_store.lineage_data_schema_matches(connection):
        raise ValueError('Converted LineageData does not match the current structure')
    return {'schema': state_store.LINEAGE_DATA_SCHEMA, 'changed': True,
            'preferences': len(before['family_chat_preferences']), 'routing_snapshots': len(before['family_chat_inputs'])}


class PreviewRollback(Exception):
    pass


def migrate(database, *, apply=False):
    result = {}
    try:
        with database.transaction() as connection:
            result = convert(connection)
            if not apply:
                raise PreviewRollback()
    except PreviewRollback:
        pass
    return {**result, 'committed': apply}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(migrate(portal_database(schema='lineage'), apply=args.apply)))


if __name__ == '__main__':
    main()
