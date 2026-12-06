"""First use of account usage after restoring the default Distribution archive.

:module: operations.deployment
"""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import json
import os
import time

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

from management_common.portal.database import _database_schema
from management_common.runtime_configuration import configuration
from management_portal.distribution import database as distribution_database
from management_portal.distribution.history import freeze
from management_portal.execution.accounts.monitor import AccountMonitor
from management_portal.execution.accounts.usage_store import AccountUsageStore
from management_portal.society_service.lineage import lifecycle
from scripts import tfi_release_install as installer
from tests.support.lineage_primitives_test_support import ACTOR, WORK_A, WORK_B, _worker, primitive_store
from tests.support.runtime_configuration_support import configured_runtime


@pytest.mark.parametrize('source_layout', ['current', 'without-usage-schema'])
def test_default_archive_reinstalls_first_account_usage(primitive_store, tmp_path, monkeypatch, source_layout):
    from management_portal.execution.schema import install_execution_schema

    source = AccountUsageStore()
    source.install()
    private = 'fixture-source-private-account'
    sample = {'status': 'ok', 'daily_buckets': [{'date': '2026-09-02', 'tokens': 3141592657}]}
    source.save('codex', private, sample, observed_at=time.time())
    assert source.read('codex', private)['daily_buckets'] == sample['daily_buckets']
    chosen = lifecycle.create_lineage({'title': 'Chosen', 'nodes': [_worker(WORK_A)], 'edges': []}, ACTOR)['lineage_id']
    omitted = lifecycle.create_lineage({'title': 'Omitted', 'nodes': [_worker(WORK_B)], 'edges': []}, ACTOR)['lineage_id']
    if source_layout == 'without-usage-schema':
        # Reproduce older archive policy: the old monitor schema was not a
        # default DDL export. Restore must still install it from scratch.
        monkeypatch.setattr(distribution_database, 'SCHEMAS', tuple(
            name for name in distribution_database.SCHEMAS if name != 'execution_account_usage'))
    with distribution_database.read_snapshot() as source_snapshot:
        selected = source_snapshot.definition_rows({chosen})
        workspace_ids = {row['owned_workspace_id'] for row in selected['society', 'residents']}
        selected['workspace', 'workspaces'] = source_snapshot.rows(
            'workspace', 'workspaces', predicates={'workspace_id': workspace_ids})
        rows, frozen, _ = freeze(selected)
        source_snapshot.prepare_references(rows, frozen)
        archive = source_snapshot.dump(rows, frozen_history=frozen)
    seed = tmp_path / 'seed.sql'
    seed.write_text(archive, encoding='utf-8')
    evidence_root = os.environ.get('F5_EVIDENCE')
    if evidence_root:
        out = Path(evidence_root)
        out.mkdir(parents=True, exist_ok=True)
        (out / f'{source_layout}.archive.sql').write_text(archive, encoding='utf-8')
    assert chosen in archive and omitted not in archive
    assert private not in archive and '3141592657' not in archive
    assert _database_schema('execution_account_usage') not in archive

    target_sql = tmp_path / 'target.sql'
    installer.materialize_database_sql(tmp_path, {'database': {'path': seed.name}}, target_sql)
    source_dsn = configuration().database_url
    endpoint = conninfo_to_dict(source_dsn)
    target_name = 'usage_restore_' + uuid4().hex
    target_dsn = make_conninfo(source_dsn, dbname=target_name)
    from tests.core.management_common.postgres_test_database import _binary, _postgres_environment
    monkeypatch.setattr(installer, 'DATABASE_NAME', target_name)
    monkeypatch.setattr(installer, 'postgres_environment', lambda _: _postgres_environment())
    monkeypatch.setattr(installer, 'database_command', lambda _, tool, *args: [
        str(_binary(installer.native_tool(tool))), '-h', endpoint['host'], '-p', endpoint['port'],
        '-U', endpoint['user'], *args,
    ])
    instance = SimpleNamespace(directory=lambda _: tmp_path)
    try:
        installer.import_database(instance, target_sql)
        with configured_runtime(database_url=target_dsn, database_namespace=''):
            with psycopg.connect(target_dsn) as target:
                installed = target.execute("SELECT to_regclass('execution_account_usage.daily_usage')").fetchone()[0]
                assert bool(installed) is (source_layout == 'current')
            install_execution_schema()
            with psycopg.connect(target_dsn) as target:
                assert target.execute('SELECT lineage_id FROM society.lineages').fetchall() == [(chosen,)]
                assert target.execute("SELECT count(*) FROM execution_account_usage.daily_usage").fetchone() == (0,)
            target_store = AccountUsageStore()
            assert target_store.read('codex', private) == {}
            now = time.time()
            returned = {'status': 'ok', 'daily_buckets': [{'date': '2026-09-02', 'tokens': 73}]}

            def monitor_first_write(name):
                account = SimpleNamespace(provider='codex', account_id=name, kind='subscription_login')
                accounts = SimpleNamespace(accounts=lambda: [account],
                    adapters={'codex': SimpleNamespace(usage=lambda _: returned)})
                monitor = AccountMonitor(accounts, None)
                assert target_store.read('codex', name) == {}
                monitor.refresh_usage(account)
                assert target_store.read('codex', name)['daily_buckets'] == returned['daily_buckets']

            monitor_first_write('target-first-monitor')
            target_store.save('codex', 'target-first-monitor', {
                'status':'ok','daily_buckets':[{'date':'2026-09-01','tokens':91}]}, observed_at=now+10)
            assert target_store.read('codex', 'target-first-monitor')['daily_buckets'] == [
                {'date':'2026-09-01','tokens':91}, {'date':'2026-09-02','tokens':73}]
    finally:
        with psycopg.connect(source_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(target_name)))


def test_usage_rows_are_excluded_even_if_supplied_to_default_dump():
    source = AccountUsageStore()
    source.install()
    identity = 'fixture-explicitly-selected-private-usage'
    reading = {'status': 'ok', 'daily_buckets': [{'date': '2026-10-01', 'tokens': 2718281828}]}
    source.save('codex', identity, reading, observed_at=time.time())
    with distribution_database.read_snapshot() as snapshot:
        key = ('execution_account_usage', 'daily_usage')
        supplied = {key: snapshot.rows(*key)}
        assert supplied[key]
        frozen = [{'source_schema': schema, 'source_table': table, 'row': row}
                  for (schema, table), rows in supplied.items() for row in rows]
        archive = snapshot.dump(supplied, frozen_history=frozen)
    assert identity not in archive and '2718281828' not in archive
    assert 'INSERT INTO "distribution_history"."records"' not in archive
