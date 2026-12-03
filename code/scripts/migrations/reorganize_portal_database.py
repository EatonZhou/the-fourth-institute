"""Apply the reviewed Portal layout migrations to an isolated copy before serving traffic.

Run as a module with the instance's Python. Supply libpq PGHOST (a private Unix
socket), PGPORT, PGUSER and PGDATABASE. The same entry point serves a rehearsal
database and the offline replacement cluster.
"""
import argparse
from importlib import import_module
import json
import os
from pathlib import Path
import stat
import subprocess
import time

import psycopg
from psycopg.conninfo import make_conninfo

from management_common.postgres.database import PostgresDatabase


AGENT_STEPS = {
    "relations": "compact_segment_relations",
    "executions": "execution_layout",
    "artifacts": "migrate_agent_artifacts",
    "compact": "compact_agent_traces",
}


def migrate_agent_stage(database, step):
    owner = import_module("scripts.migrations." + AGENT_STEPS[step])
    with database.transaction() as connection:
        return owner.migrate(connection)


def migrate_imported_storage(dsn):
    """Upgrade a historical distribution in its new instance before starting services."""
    with psycopg.connect(dsn) as connection:
        has_agent, compact, legacy_runtime = connection.execute(
            """SELECT to_regclass('agent.segments') IS NOT NULL,
                      to_regclass('agent.sequence_member_keys') IS NOT NULL,
                      EXISTS (SELECT FROM pg_attribute
                              WHERE attrelid=to_regclass('execution_runtime.executions')
                                AND attname='cancel_requested' AND atttypid<>'boolean'::regtype AND NOT attisdropped)"""
        ).fetchone()
    if has_agent and not compact:
        steps = list(AGENT_STEPS)
    elif legacy_runtime:
        steps = ["executions"]
    else:
        return
    database = PostgresDatabase(dsn, schema="agent", max_size=1)
    try:
        for step in steps:
            migrate_agent_stage(database, step)
    finally:
        database.close()


def migrate_copy(data_directory, steps):
    host = Path(os.environ["PGHOST"])
    if not host.is_absolute() or host.stat().st_uid != os.getuid() or stat.S_IMODE(host.stat().st_mode) & 0o077:
        raise ValueError("PGHOST must be a private socket directory owned by the operator")
    dsn = make_conninfo(host=str(host), port=int(os.environ["PGPORT"]),
                        user=os.environ["PGUSER"], dbname=os.environ["PGDATABASE"])
    with psycopg.connect(dsn) as conn:
        directory, listening, dbname = conn.execute(
            "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_database()"
        ).fetchone()
        if Path(directory).resolve() != data_directory.resolve(strict=True) or listening:
            raise ValueError("Expected an offline cluster with no TCP listener")
        if not conn.execute("SELECT to_regclass('agent.segments') IS NOT NULL").fetchone()[0]:
            raise ValueError("AgentData missing in the selected database")
    pid = (data_directory / 'postmaster.pid').read_text().splitlines()[0]
    psql = (Path('/proc') / pid / 'exe').resolve().with_name('psql')
    database = PostgresDatabase(dsn, schema="agent", max_size=1)
    stages = Path(__file__).resolve().parent
    for step in steps:
        start = time.monotonic()
        if step == "society":
            env = dict(os.environ, LD_LIBRARY_PATH=str(psql.parent.parent/'lib'))
            subprocess.run([psql, '-X', '-v', 'ON_ERROR_STOP=1', '-d', dsn,
                            '-f', stages/'plan312_section5_offline.sql'],env=env,check=True)
        elif step == "workbench":
            from management_portal.workbench import tables
            with PostgresDatabase(dsn,schema='workbenches').transaction() as c:
                c.executescript(tables.DDL)
        else:
            result = migrate_agent_stage(database, step)
            print(json.dumps(result, default=str), flush=True)
        print(json.dumps(dict(stage=step,database=dbname,seconds=round(time.monotonic()-start,2))),flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-data-directory", type=Path, required=True)
    parser.add_argument("--steps", nargs="+", choices=("society","relations","executions","artifacts","compact","workbench"),
                        default=["society","relations","executions","artifacts","compact","workbench"])
    options = parser.parse_args()
    migrate_copy(options.private_data_directory, options.steps)
