"""Read-only owner diagnostics enumerate gaps without repairing history.

:module: resident.fork-handoff
"""
import pytest
from tests.cases.test_resident_fork_migration import migration_database
from tests.cases.resident_execution_test_support import resident_record
from management_portal.society_service.resident_fork_migration import inspect_fork_records


def test_read_only_diagnostics_enumerates_every_gap_without_schema_upgrade(migration_database):
    db, rid = migration_database
    with db.transaction() as connection:
        connection.execute("ALTER TABLE resident_derivations DROP COLUMN recent_rounds")
        connection.execute("UPDATE resident_derivations SET fork_mode='historical_selected' WHERE resident_id=%s", (rid,))
        connection.execute("INSERT INTO resident_derivations VALUES ('other', 'historical_selected', NULL), ('known', 'historical_selected', 'msg_boundary'), ('recent', 'recent-13', NULL), ('unknown', 'invented', NULL)")
    with db.transaction() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        before = [dict(row) for row in connection.execute("SELECT * FROM resident_derivations ORDER BY resident_id").fetchall()]
        result = inspect_fork_records(connection)
        assert result['recent_rounds_column_present'] is False
        records = {item['resident_id']: item for item in result['records']}
        assert records[rid]['convertible'] is False
        assert records['other']['evidence_required'] == records[rid]['evidence_required']
        assert records['known']['target_fork_mode'] == 'message'
        assert records['known']['source_message_id'] == 'msg_boundary'
        assert records['recent']['target_recent_rounds'] == 13
        assert records['unknown']['convertible'] is False
        assert [dict(row) for row in connection.execute("SELECT * FROM resident_derivations ORDER BY resident_id").fetchall()] == before
        assert not connection.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='resident_derivations' AND column_name='recent_rounds'").fetchone()


def test_diagnostic_preserves_provenance_and_reports_conflict(migration_database):
    db, rid = migration_database
    with db.transaction() as connection:
        connection.execute("ALTER TABLE resident_derivations ADD COLUMN source_resident_id TEXT, ADD COLUMN context_source_resident_id TEXT, ADD COLUMN forked_from_at TEXT")
        connection.execute("UPDATE resident_derivations SET fork_mode='recent-5',recent_rounds=7,source_resident_id='source',context_source_resident_id='context',forked_from_at='historical-time'")
    with db.read() as connection:
        item = inspect_fork_records(connection)['records'][0]
    assert item['resident_id'] == rid
    assert item['source_resident_id'] == 'source'
    assert item['context_source_resident_id'] == 'context'
    assert item['forked_from_at'] == 'historical-time'
    assert item['convertible'] is False and 'conflict' in item['reason']


@pytest.mark.parametrize('extra', [['--apply'], ['--intent-id', 'one'], ['--list-intents']])
def test_cli_diagnostics_cannot_be_combined_with_conversion(monkeypatch, extra):
    from scripts import migrate_resident_fork_modes as cli
    monkeypatch.setattr('sys.argv', ['migrate_resident_fork_modes.py', '--list-records', *extra])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
