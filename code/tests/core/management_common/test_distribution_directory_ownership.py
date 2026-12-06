"""The shipped SQL installs ownership facts without resource classification.

:module: operations.deployment
:design: decision_4aa13bc21e8e
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
from copy import deepcopy
import subprocess

import psycopg

from management_common.json_columns import json_value
from management_common.postgres.database import _portal_row_factory
from tests.core.management_common.postgres_test_database import _binary, _postgres_environment
from tests.support.distribution_application_flows_test_support import distribution_target_dsn


from tests.fixtures.distribution_contract import seed as contract_seed


def _snapshot(connection):
    result = {}
    for table in ('society.lineages', 'society.residents', 'workspace.workspaces'):
        result[table] = [dict(row) for row in connection.execute(f'SELECT * FROM {table} ORDER BY 1')]
    result['registry'] = {
        (row['collection'], row['document_id']): json_value(row['document_json'])
        for row in connection.execute('SELECT collection,document_id,document_json '
                                      'FROM resource_registry.current_resource_documents')
    }
    return result


def _directories(collection, document):
    if collection == 'project_registry':
        return [item['directory'] for item in document.get('projects', []) if 'directory' in item]
    if collection in ('article', 'repo'):
        return document.get('roots' if collection == 'article' else 'checkouts', [])
    return []


def test_public_seed_installs_current_ownership_records(
        distribution_target_dsn, monkeypatch, tmp_path):
    from scripts.tfi_release_install import map_directories, directory_replacements
    materialized_seed = tmp_path / 'distribution.sql'
    materialized_seed.write_text(map_directories((contract_seed(tmp_path / 'contract') / 'database/distribution.sql').read_text(), directory_replacements(
        {'directory_mappings': [{'placeholder': '${code_root}', 'root': 'code_root', 'path': '.'}]},
        Path(__file__).resolve().parents[3])), encoding='utf-8')
    imported = subprocess.run(
        [str(_binary('psql')), distribution_target_dsn, '-X', '-v', 'ON_ERROR_STOP=1', '-f', str(materialized_seed)],
        env=_postgres_environment(), capture_output=True, text=True)
    assert imported.returncode == 0, imported.stderr[-1500:]
    configure_runtime(database_namespace='')
    with psycopg.connect(distribution_target_dsn, row_factory=_portal_row_factory) as connection:
        baseline = _snapshot(connection)
        assert baseline['workspace.workspaces']
        assert all('origin' not in row for row in baseline['workspace.workspaces'])
        for table in ('society.lineages', 'society.residents'):
            assert baseline[table]
            assert all(set(json_value(row['directory_json'])) == {'owner_id'} for row in baseline[table])
        directories = [directory for (collection, _), document in baseline['registry'].items()
                       for directory in _directories(collection, document)]
        assert directories and all('origin' not in directory for directory in directories)
