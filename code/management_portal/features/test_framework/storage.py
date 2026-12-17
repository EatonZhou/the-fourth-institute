"""PostgreSQL state for Test. Evidence and local browser profiles remain on disk."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from psycopg.types.json import Jsonb

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

DDL = """
CREATE TABLE IF NOT EXISTS runs (
    deployment text NOT NULL,
    run_id text NOT NULL CHECK (run_id ~ '^testrun_[0-9a-f]{16}$'),
    ordinal bigint GENERATED ALWAYS AS IDENTITY,
    record jsonb NOT NULL,
    summary jsonb NOT NULL,
    PRIMARY KEY (deployment, run_id),
    CHECK (record->>'run_id' = run_id AND summary->>'run_id' = run_id
           AND summary->>'status' = record->>'status')
);
CREATE INDEX IF NOT EXISTS runs_history ON runs (deployment, ordinal DESC);
CREATE TABLE IF NOT EXISTS case_state (
    scope_id text PRIMARY KEY,
    deployment text,
    run_id text,
    checkpoint jsonb,
    cleanup jsonb,
    original_cleanup jsonb,
    FOREIGN KEY (deployment, run_id) REFERENCES runs ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS case_run ON case_state (deployment, run_id);
CREATE TABLE IF NOT EXISTS team_cleanup (
    scope_id text PRIMARY KEY,
    deployment text,
    run_id text,
    state jsonb NOT NULL,
    FOREIGN KEY (deployment, run_id) REFERENCES runs ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS team_run ON team_cleanup (deployment, run_id);
CREATE TABLE IF NOT EXISTS tau_assignments (
    deployment text NOT NULL,
    actor text NOT NULL,
    module_id text NOT NULL,
    assignment jsonb NOT NULL,
    PRIMARY KEY (deployment, actor, module_id),
    CHECK (assignment->>'module_id' = module_id AND assignment->>'actor' = actor
           AND assignment->>'slot_id' <> '')
);
CREATE TABLE IF NOT EXISTS release_receipts (
    scope_key text PRIMARY KEY,
    receipt jsonb NOT NULL CHECK (receipt->>'scope_key' = scope_key)
);
"""


@lru_cache(maxsize=8)
def _store(dsn, namespace):
    return DomainDatabase("test_framework", "test_framework", DDL)


def store():
    return _store(portal_database_url(), configuration().database_namespace)


def install():
    store().install()


def deployment(root: Path) -> str:
    # Instance paths can move. Nonstandard caller-provided roots (including
    # isolated fixture runs) must not alias an installed deployment.
    if root.parent.name == "test-framework":
        return root.name
    return str(root.resolve())


def lock_key(category: str, *parts: str) -> int:
    identity = "\0".join((store().database.schema, category, *parts))
    return int.from_bytes(sha256(identity.encode()).digest()[:8], "big", signed=True)


def scope_key(directory: Path):
    # The same case scope identity as LifecycleStore. A standalone helper has
    # no parent run. Campaign checkpoints expire together with their report.
    scope = sha256(str(directory.resolve()).encode()).hexdigest()
    run = directory.parent.parent
    if re.fullmatch(r"testrun_[0-9a-f]{16}", run.name):
        return scope, deployment(run.parent.parent), run.name
    return scope, None, None


def case_state(directory: Path):
    with store().read() as connection:
        row = connection.execute(
            "SELECT checkpoint, cleanup, original_cleanup FROM case_state WHERE scope_id=%s",
            (scope_key(directory)[0],),
        ).fetchone()
    return dict(row) if row else {}


def save_case(directory: Path, *, checkpoint=None, cleanup=None):
    if (checkpoint is None) == (cleanup is None):
        raise ValueError("Exactly one case update required")
    with store().transaction() as connection:
        connection.execute(
            """INSERT INTO case_state(scope_id, deployment, run_id, checkpoint, cleanup)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT (scope_id) DO UPDATE SET
               checkpoint=coalesce(excluded.checkpoint, case_state.checkpoint),
               original_cleanup=CASE WHEN excluded.cleanup IS NOT NULL THEN
                   coalesce(case_state.original_cleanup, case_state.cleanup)
                   ELSE case_state.original_cleanup END,
               cleanup=coalesce(excluded.cleanup, case_state.cleanup)""",
            (*scope_key(directory), Jsonb(checkpoint) if checkpoint is not None else None,
             Jsonb(cleanup) if cleanup is not None else None),
        )


def team_cleanup(directory: Path):
    with store().read() as connection:
        row = connection.execute("SELECT state FROM team_cleanup WHERE scope_id=%s",
                                 (scope_key(directory)[0],)).fetchone()
    return row[0] if row else None


def save_team_cleanup(directory: Path, state):
    with store().transaction() as connection:
        connection.execute(
            """INSERT INTO team_cleanup(scope_id, deployment, run_id, state)
               VALUES (%s,%s,%s,%s) ON CONFLICT (scope_id) DO UPDATE SET state=excluded.state""",
            (*scope_key(directory), Jsonb(state)),
        )
