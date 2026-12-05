"""Backfill Paper keywords and invalidate opaque adapter checkpoints while writers are stopped."""
import argparse
from functools import cache
import json
from stat import S_ISREG
from pathlib import Path

from management_common.instance.locations import located_path
from management_common.portal.database import portal_database
from management_portal.resources.config import resource_database_schema


MISSING_KEYWORD = """
    record_json->>'resource_type' = 'paper'
    AND jsonb_typeof(record_json->'_paper_keyword_text') IS DISTINCT FROM 'string'
"""
OPAQUE_CHECKPOINT = """
    status_json #>> '{source_state,projection_code_fingerprint}' ~ '^[0-9a-f]{64}$'
"""


def keyword_for(row, discover_paths):
    from management_portal.features.paper import store
    from management_portal.features.paper.resource_index import PaperManifestAdapter

    rid = row["resource_id"]
    if row["adapter"] != "paper" or row["record_id"] != rid:
        raise ValueError(f"Unexpected index owner or identity for {rid}")
    source = Path(located_path(row["path"]))
    found = store.PAPER_STORE.manifest_for_paper_id(rid, allow_scan=False)
    if found:
        path, manifest = found
    elif source in discover_paths():
        path, manifest = source, store.PAPER_STORE.read_manifest(source)
    else:
        raise ValueError(f"Missing authoritative Paper manifest for {rid}")
    if manifest.get("paper_id") != rid or path.resolve(strict=True) != source.resolve(strict=True):
        raise ValueError(f"Index and manifest disagree for {rid}")
    if store.PAPER_STORE.paper_dir_from_manifest(manifest, path).resolve(strict=True) != path.parent.resolve(strict=True):
        raise ValueError(f"Index and Paper directory disagree for {rid}")
    paper = store.PAPER_STORE.manifest_to_paper(manifest, path)
    for kind in ("analysis", "summary"):
        attachment = store.PAPER_STORE.paper_file(paper, kind)
        if attachment is not None:
            try:
                if not S_ISREG(attachment.stat().st_mode):
                    raise ValueError(f"Invalid {kind} file for {rid}")
                with attachment.open("rb") as stream:
                    stream.read(1)
                continue
            except FileNotFoundError:
                pass
        if row["attributes"].get(f"has_{kind}"):
            raise ValueError(f"Missing indexed {kind} file for {rid}")
    paper = store._paper_public(paper)
    return PaperManifestAdapter()._record_for_paper(paper)["_paper_keyword_text"]


def migrate(database, *, apply=False):
    @cache
    def discover_paths():
        from management_portal.features.paper.store import PAPER_STORE
        return set(PAPER_STORE.manifest_paths())

    with database.transaction() if apply else database.readonly_snapshot() as connection:
        if apply:
            connection.execute("LOCK TABLE resource_index_records, resource_index_adapters IN SHARE ROW EXCLUSIVE MODE")
        rows = connection.execute(f"""
            SELECT resource_id, adapter, record_json->>'resource_id' AS record_id,
                   record_json #>> '{{source,path}}' AS path, record_json->'attributes' AS attributes
            FROM resource_index_records WHERE {MISSING_KEYWORD} ORDER BY resource_id
        """).fetchall()
        adapters = [row["adapter"] for row in connection.execute(f"""
            SELECT adapter FROM resource_index_adapters WHERE {OPAQUE_CHECKPOINT} ORDER BY adapter
        """).fetchall()]
        for row in rows:
            text = keyword_for(row, discover_paths)
            if apply:
                connection.execute("""
                    UPDATE resource_index_records SET record_json =
                        jsonb_set(record_json, '{_paper_keyword_text}', to_jsonb(%s::text))
                    WHERE resource_id=%s
                """, (text, row["resource_id"]))
        if apply:
            connection.execute(f"""
                UPDATE resource_index_adapters SET status_json = status_json
                    #- '{{source_state,projection_code_fingerprint}}'
                    #- '{{source_state,type_fingerprints}}' #- '{{source_state,fingerprint}}'
                WHERE {OPAQUE_CHECKPOINT}
            """)
            remaining = connection.execute(f"""
                SELECT EXISTS (SELECT FROM resource_index_records WHERE {MISSING_KEYWORD})
                    OR EXISTS (SELECT FROM resource_index_adapters WHERE {OPAQUE_CHECKPOINT}) AS pending
            """).fetchone()["pending"]
            if remaining:
                raise RuntimeError("Resource index migration left pending rows")
    return {"apply": apply, "paper_rows": len(rows), "opaque_checkpoints": adapters}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    result = migrate(portal_database(schema=resource_database_schema()), apply=args.apply)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
