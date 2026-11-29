"""Full seed installation exposes canonical Fork selections without migration.

:module: operations.deployment
"""
from pathlib import Path
import subprocess

import psycopg

from management_common.postgres_database import _portal_row_factory
from management_portal.society_service.resident_fork_modes import selection
from tests.cases.postgres_test_database import _binary, _postgres_environment
from tests.cases.test_distribution_application_flows import distribution_target_dsn

SEED = Path(__file__).resolve().parents[3] / "instance/example_instance/seed/database/distribution.sql"


def restore(dsn, path):
    result = subprocess.run([str(_binary("psql")), dsn, "-X", "-v", "ON_ERROR_STOP=1", "-f", str(path)],
        env=_postgres_environment(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-1800:]


def test_complete_seed_has_canonical_fork_records(distribution_target_dsn):
    restore(distribution_target_dsn, SEED)
    with psycopg.connect(distribution_target_dsn, row_factory=_portal_row_factory) as connection:
        connection.execute("SET search_path TO lineage")
        rows = connection.execute("SELECT fork_mode,recent_rounds FROM resident_derivations").fetchall()
        assert rows
        for row in rows:
            if row['fork_mode']:
                assert selection(row['fork_mode'], row['recent_rounds']) == (row['fork_mode'], row['recent_rounds'])
