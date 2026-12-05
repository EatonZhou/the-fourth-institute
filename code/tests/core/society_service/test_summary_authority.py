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
    return result


def write(store, rid=A):
    return store.write_work_summary(rid, rid, {'current_focus': 'retain actual facts'}, ['input'], {}, temporal=True)


def test_layer_only_projection_and_coverage(store):
    saved = write(store)
    with store.read() as c:
        assert not c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='work_summaries' AND column_name='summary_json'").fetchone()
        state = json_value(c.execute("SELECT maintenance FROM work_summaries").fetchone()['maintenance'])
        assert 'phase_rounds' not in state and 'long_term_rounds' not in state
    store.write_work_summary(A, A, None, ['input'], {}, temporal=True)
    assert store.work_summary(A)['maintenance']['phase_rounds'] == 1
    assert store.work_summary(A)['summary'] == summary_layers.project(saved['layers'])
    assert store.missing_work_round(A, 'input') is False


def test_metadata_only_reads_refuse_missing_layers(store):
    write(store)
    with store.transaction() as c:
        c.execute('UPDATE work_summaries SET layers=NULL,maintenance=NULL')
    with pytest.raises(ValueError, match='owner maintenance'):
        store.work_summary(A)


def test_runtime_purge_removes_layers(store):
    write(store)
    store.upsert_catalog([{'resident_id': A, 'title': 'a'}])
    store.upsert_catalog([])
    assert store.purge([A]) == 1
    with store.read() as c:
        for table in ('work_summaries', 'work_summary_rounds'):
            assert not c.execute(f'SELECT 1 FROM {table} WHERE resident_id=%s', (A,)).fetchone()


def test_seed_tables_match_live_owner_contract(store):
    import os
    from pathlib import Path
    from tests.fixtures.distribution_contract import sql_text
    seed = Path(os.environ['STEP6_SEED_SQL']).read_text() if os.environ.get('STEP6_SEED_SQL') else sql_text()
    with store.transaction() as c:
        for table in ('resident_context.work_summaries', 'resident_context.residents', 'society.residents'):
            assert 'CREATE TABLE ' + table + ' (' in seed, table
            start = seed.index('CREATE TABLE ' + table + ' (')
            end = seed.index('\n);', start) + 3
            name = 'seed_' + table.replace('.', '_')
            c.execute(seed[start:end].replace('CREATE TABLE '+table, 'CREATE TEMP TABLE '+name))
            columns = {r['attname'] for r in c.execute('SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped', (name,))}
            if table.startswith('resident_context'):
                assert columns.isdisjoint({'summary_json', 'summary_text', 'last_checked_at'})
            else:
                assert 'reporting_json' in columns
                actual = c.execute(f"SELECT (jsonb_populate_record(NULL::{name}, %s::jsonb)).reporting_json",
                                   ('{"reporting_json":{"initiative":"high","quality":"medium"}}',)).fetchone()
                assert json_value(actual['reporting_json'])['initiative'] == 'high'
