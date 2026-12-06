"""Full seed installation exposes canonical Fork selections without migration.

:module: operations.deployment
"""
from pathlib import Path
import subprocess

import psycopg

from management_common.postgres.database import _portal_row_factory
from management_portal.society_service.resident_fork_modes import selection
from tests.core.management_common.postgres_test_database import _binary, _postgres_environment
from tests.support.distribution_application_flows_test_support import distribution_target_dsn

from tests.fixtures.distribution_contract import seed as contract_seed


def restore(dsn, path):
    result = subprocess.run([str(_binary("psql")), dsn, "-X", "-v", "ON_ERROR_STOP=1", "-f", str(path)],
        env=_postgres_environment(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-1800:]


def test_complete_seed_has_canonical_fork_records(distribution_target_dsn, tmp_path):
    restore(distribution_target_dsn, contract_seed(tmp_path / 'contract') / 'database/distribution.sql')
    with psycopg.connect(distribution_target_dsn, row_factory=_portal_row_factory) as connection:
        connection.execute("SET search_path TO society")
        rows = connection.execute("SELECT fork_mode,recent_rounds FROM residents").fetchall()
        assert {row["fork_mode"] for row in rows} == {"full", "compacted", "recent", "message"}
        for row in rows:
            if row['fork_mode']:
                assert selection(row['fork_mode'], row['recent_rounds']) == (row['fork_mode'], row['recent_rounds'])
