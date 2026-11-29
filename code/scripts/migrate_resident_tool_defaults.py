"""Preview or apply the one-time Society selection migration after builtin registration."""
import argparse
import json

from management_common.json_columns import json_value
from management_common.portal_database import portal_database
from management_common.postgres_database import atomic_transaction
from management_portal.resources.registry_store import SCHEMA
from management_portal.society_service.resident_tool_default_migration import migrate
from management_portal.society_service.resident_tool_defaults import CAPABILITIES


def run(*, apply):
    registry = portal_database(schema=SCHEMA)
    lineage = portal_database(schema="lineage")

    def process(tools, residents):
        rows = tools.execute("SELECT document_id,document_json FROM registry_documents "
                             "WHERE collection='tool' AND document_json::jsonb->>'tool_key'=ANY(%s)",
                             (list(CAPABILITIES),)).fetchall()
        records = {r["document_id"]: json_value(r["document_json"]) for r in rows}
        return migrate(residents, records, apply=apply)

    if apply:
        with atomic_transaction(registry, lineage), registry.transaction() as tools, lineage.transaction() as residents:
            return process(tools, residents)
    with registry.readonly_snapshot() as tools, lineage.readonly_snapshot() as residents:
        return process(tools, residents)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--apply", action="store_true")
    print(json.dumps(run(apply=parser.parse_args().apply)))
