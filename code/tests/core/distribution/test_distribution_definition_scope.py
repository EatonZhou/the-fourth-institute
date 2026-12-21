"""Typed node records do not expand project references into sibling content.

:module: platform.core
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import uuid

import psycopg
from psycopg import sql

from management_portal.distribution.database import read_snapshot


def test_project_reference_does_not_export_sibling_node_details(monkeypatch):
    namespace = 'definition_' + uuid.uuid4().hex[:12]
    configure_runtime(database_namespace=namespace)
    schema = namespace + '_society'
    with psycopg.connect(configuration().database_url, autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            connection.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
            connection.execute('CREATE TABLE lineages(lineage_id text PRIMARY KEY)')
            connection.execute('CREATE TABLE lineage_nodes(node_id text PRIMARY KEY,lineage_id text,node_type text)')
            connection.execute('CREATE TABLE residents(resident_id text PRIMARY KEY)')
            connection.execute('CREATE TABLE lineage_node_references(lineage_id text,node_id text,PRIMARY KEY(lineage_id,node_id))')
            connection.execute('CREATE TABLE lineage_components(node_id text PRIMARY KEY)')
            connection.execute("INSERT INTO lineages VALUES('selected'),('sibling')")
            connection.execute("INSERT INTO lineage_nodes VALUES('owned','selected','resident'),('external','sibling','resident'),('external-event','sibling','event_source')")
            connection.execute("INSERT INTO residents VALUES('owned'),('external')")
            connection.execute("INSERT INTO lineage_node_references VALUES('selected','external'),('selected','external-event')")
            connection.execute("INSERT INTO lineage_components VALUES('external-event')")
            with read_snapshot() as source:
                # Reduced synthetic schema: exercise the selection and portable reader contract.
                source._read_structure_rows = lambda name, predicates: source.rows("society", name, predicates=predicates)
                rows = source.definition_rows({'selected'})
            assert rows['society', 'lineage_components'] == []
            assert rows['society', 'residents'] == [{'resident_id': 'owned'}]
            # References remain explicit until selection prunes outside owners.
            assert len(rows['society', 'lineage_node_references']) == 2
        finally:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def test_template_export_only_follows_pinned_versions(monkeypatch):
    from types import SimpleNamespace
    from management_portal.distribution.selection import _ExportScope

    head = dict(template_id="family", version=2)
    role = dict(template_id="removed-role", version=1)
    edge = dict(template_id="family", template_version=2, slot_key="router",
                dependency_id="removed-role", dependency_version=1)
    data = {
        "templates": [head],
        "template_versions": [head, role, dict(role, version=2), dict(head, version=1)],
        "template_dependencies": [edge, dict(edge, template_version=1, dependency_version=2)],
        "builtin_template_sources": [],
    }

    def rows(schema, table, predicates=None):
        return [r for r in data[table] if not predicates or r["template_id"] in predicates["template_id"]]

    monkeypatch.setattr("management_portal.distribution.permissions.selected_permissions", lambda *args: {})
    scope = SimpleNamespace(selection={"society_templates": {"selected": [{"id": "family"}]}},
                            rows={}, ids=set(), projection_tables={},
                            source=SimpleNamespace(rows=rows, tables={("templates", k) for k in data}))
    _ExportScope._collect_templates_and_permissions(scope)
    assert scope.rows["templates", "templates"] == [head]
    assert scope.rows["templates", "template_versions"] == [head, role]
    assert scope.rows["templates", "template_dependencies"] == [edge]
