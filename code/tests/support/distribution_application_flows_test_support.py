"""Shared test fixtures for distribution application flows."""

from management_common.runtime_configuration import configuration
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest


def install_target_execution_settings(connection):
    """Prepare the target owner independently of applying selected defaults."""
    from management_portal.distribution.initialization import _TargetDatabase
    from management_portal.execution.service_settings import ExecutionSettings

    with _TargetDatabase(connection, "execution_runtime").transaction() as target:
        ExecutionSettings.install_tables(target)


@pytest.fixture
def distribution_target_dsn():
    # Installations own fixed schema names. Give this target its own database
    # on the server selected by conftest, without dropping another case's data.
    dsn = configuration().database_url
    name = 'distribution_target_' + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            yield make_conninfo(dsn, dbname=name)
        finally:
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
