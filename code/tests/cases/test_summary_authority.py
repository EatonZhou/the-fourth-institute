"""Summary owner transition, actual PostgreSQL; no deployed database access."""
import pytest
from management_common.json_columns import json_value
from management_portal.society_service.resident_context.store import ResidentContextStore
from management_portal.society_service.resident_context import summary_layers

A = 'resident_000000000001'

@pytest.fixture
def store():
    result = ResidentContextStore()
    result.install()
    yield result
    with result.database.transaction() as c:
        c.execute('ALTER TABLE work_summaries DROP COLUMN IF EXISTS summary_json')
        c.execute('ALTER TABLE snapshots DROP COLUMN IF EXISTS summary_json, DROP COLUMN IF EXISTS summary_text')


def write(store, rid=A):
    return store.write_work_summary(rid, rid, {'current_focus': 'retain actual facts'}, ['input'], {}, temporal=True)


def legacy_column(connection):
    connection.execute("ALTER TABLE work_summaries ADD COLUMN summary_json JSONB NOT NULL DEFAULT '{}'::jsonb")


def test_layer_only_projection_and_coverage(store):
    saved = write(store)
    with store.read() as c:
        assert not c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='work_summaries' AND column_name='summary_json'").fetchone()
        state = json_value(c.execute("SELECT maintenance FROM work_summary_layers").fetchone()['maintenance'])
        assert 'phase_rounds' not in state and 'long_term_rounds' not in state
    store.write_work_summary(A, A, None, ['input'], {}, temporal=True)
    assert store.work_summary(A)['maintenance']['phase_rounds'] == 1
    assert store.work_summary(A)['summary'] == summary_layers.project(saved['layers'])
    assert store.missing_work_round(A, 'input') is False


def test_metadata_only_reads_refuse_missing_layers(store):
    write(store)
    with store.transaction() as c:
        c.execute('DELETE FROM work_summary_layers')
    with pytest.raises(ValueError, match='owner maintenance'):
        store.work_summary(A)


def test_runtime_purge_removes_layers(store):
    write(store)
    store.upsert_catalog([{'resident_id': A, 'title': 'a'}])
    store.upsert_catalog([])
    assert store.purge([A]) == 1
    with store.read() as c:
        for table in ('work_summaries', 'work_summary_layers', 'work_summary_rounds'):
            assert not c.execute(f'SELECT 1 FROM {table} WHERE resident_id=%s', (A,)).fetchone()


def test_runtime_old_schema_requires_maintenance_and_does_not_alter(store):
    with store.transaction() as c:
        legacy_column(c)
    with pytest.raises(ValueError, match='explicit owner maintenance'):
        ResidentContextStore(database=store.database).install()
    with store.database.read() as c:
        assert c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='work_summaries' AND column_name='summary_json'").fetchone()


def test_seed_tables_match_live_owner_contract(store):
    import os
    from pathlib import Path
    from tests.cases.fixtures.distribution_contract import sql_text
    seed = Path(os.environ['STEP6_SEED_SQL']).read_text() if os.environ.get('STEP6_SEED_SQL') else sql_text()
    with store.transaction() as c:
        for table in ('resident_context.work_summaries', 'resident_context.snapshots', 'lineage.resident_execution_configuration'):
            start = seed.index('CREATE TABLE ' + table + ' (')
            end = seed.index('\n);', start) + 3
            name = 'seed_' + table.split('.')[1]
            c.execute(seed[start:end].replace('CREATE TABLE '+table, 'CREATE TEMP TABLE '+name))
            columns = {r['attname'] for r in c.execute('SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped', (name,))}
            if table.startswith('resident_context'):
                assert 'summary_json' not in columns and 'summary_text' not in columns
            else:
                assert 'reporting_json' in columns
                c.execute(f"INSERT INTO {name}(resident_id,reporting_json) VALUES ('probe',%s)", ('{\"initiative\":\"high\",\"quality\":\"medium\"}',))
                assert json_value(c.execute(f'SELECT reporting_json FROM {name}').fetchone()['reporting_json'])['initiative'] == 'high'
