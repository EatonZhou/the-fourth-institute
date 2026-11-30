"""Shared test fixtures for distribution application flows."""

from management_common.runtime_configuration import configuration
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest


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
