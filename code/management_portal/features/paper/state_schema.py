"""Paper state table layout and database handle. Installation is explicit."""
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

# These fields live on the shared task row, not in the domain result tables.
JOB_KINDS = {
    "deep_read_jobs": "deep-read",
    "exp_jobs": "exp",
    "review_jobs": "review",
    "collector_jobs": "collection",
}
JOB_LIFECYCLE = {
    "step",
    "status",
    "progress",
    "created_by",
    "created_at",
    "updated_at",
    "error",
    "process_owner",
}

SCHEMA = "paper"
OWNER = "state"
CONTENT = {"paper_id": "TEXT", "created_by": "TEXT", "created_at": "TIMESTAMPTZ"}
TASK = {
    "status": "TEXT", "step": "TEXT", "created_by": "TEXT",
    "created_at": "TIMESTAMPTZ", "updated_at": "TIMESTAMPTZ", "error": "TEXT",
}
PAPER_TASK = {**TASK, "paper_id": "TEXT", "paper_title": "TEXT"}
ANALYSIS_TASK = {**PAPER_TASK, "progress": "INTEGER", "usage": "JSONB"}
KINDS = {
    "review_jobs": ("job_id", {
        **PAPER_TASK, "review_id": "TEXT", "title": "TEXT", "process_owner": "JSONB",
    }),
    "reviews": ("review_id", {
        **CONTENT, "title": "TEXT", "status": "TEXT", "source": "TEXT",
        "summary": "TEXT", "overall_recommendation": "TEXT", "confidence": "TEXT",
        "author_action_memo": "TEXT", "raw_response": "TEXT", "error": "TEXT",
        "reviewers": "JSONB", "library_check": "JSONB", "usage": "JSONB",
    }),
    "notes": ("note_id", {**CONTENT, "body": "TEXT"}),
    "deep_read_jobs": ("job_id", {
        **ANALYSIS_TASK, "analysis_path": "TEXT", "resident_id": "TEXT",
        "resident_input_message_id": "TEXT", "resident_reply_message_ids": "TEXT[]",
        "resident_usage_message_id": "TEXT", "resident_handoff": "JSONB", "lineage_id": "TEXT",
    }),
    "exp_jobs": ("job_id", {**ANALYSIS_TASK, "exp_path": "TEXT"}),
    "collector_jobs": ("job_id", {
        **TASK, "direction": "TEXT", "collector_contract": "TEXT",
        "requested_message_id": "TEXT", "process_owner": "JSONB",
        "max_papers": "INTEGER", "progress": "INTEGER", "registered_count": "INTEGER",
        "existing_paper_ids": "TEXT[]",
        "summary": "TEXT", "result_path": "TEXT", "stdout_path": "TEXT", "stderr_path": "TEXT",
        "results": "JSONB", "invocation": "JSONB", "usage": "JSONB",
    }),
}


def _record_table(kind):
    identity, fields = KINDS[kind]
    if kind == "review_jobs":
        return ""
    if kind in JOB_KINDS:
        fields = {k: v for k, v in fields.items() if k not in JOB_LIFECYCLE}
    columns = ",".join(f"{key} {sql_type}" for key, sql_type in fields.items())
    ddl = f"CREATE TABLE IF NOT EXISTS {kind} ({identity} TEXT PRIMARY KEY,{columns});\n"
    if "paper_id" in fields:
        index_columns = "paper_id,created_at" if "created_at" in fields else "paper_id"
        ddl += f"CREATE INDEX IF NOT EXISTS {kind}_paper ON {kind}({index_columns},{identity});\n"
    return ddl


DDL = "".join(_record_table(kind) for kind in KINDS) + """

CREATE TABLE IF NOT EXISTS manifests (
    library TEXT NOT NULL, location TEXT UNIQUE NOT NULL, paper_id TEXT NOT NULL,
    document JSONB NOT NULL CHECK (document->>'paper_id' = paper_id),
    PRIMARY KEY(library,paper_id)
);
CREATE INDEX IF NOT EXISTS manifests_fingerprints ON manifests USING gin ((document->'fingerprints'));
CREATE TABLE IF NOT EXISTS package_metadata (
    kind TEXT NOT NULL, location TEXT NOT NULL, document JSONB NOT NULL,
    PRIMARY KEY(kind,location)
);
CREATE TABLE IF NOT EXISTS catalog_cache (
    location TEXT PRIMARY KEY, document JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS curated_venues (
    dblp_conf_key TEXT PRIMARY KEY,
    position BIGSERIAL NOT NULL,
    venue JSONB NOT NULL CHECK (venue->>'dblp_conf_key' = dblp_conf_key)
);
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase(SCHEMA, OWNER, DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)
