"""Historical TEXT checkpoint storage is not a capability schema version."""
import json

import pytest

from management_common.portal_database import portal_database
from management_portal.execution.tool_migration_preflight import check


@pytest.mark.parametrize('column,checkpoint,legacy,reason', [
    ('TEXT', '', False, None),
    ('TEXT', '', True, 'legacy_tool_selection'),
    ('TEXT', '  ', False, None),
    ('TEXT', None, False, None),
    ('TEXT', 'null', False, None),
    ('TEXT', '{}', False, None),
    ('TEXT', '{broken', False, 'invalid_snapshot'),
    ('TEXT', '[]', False, 'invalid_snapshot'),
    ('JSONB', None, False, None),
    ('JSONB', '{}', True, 'legacy_tool_selection'),
])
def test_history_checkpoint_decoding_is_readonly(column, checkpoint, legacy, reason):
    db = portal_database(schema='tool_preflight_history')
    request = json.dumps({'runtime_options': {'runtime_settings': {'capability_config': {
        'tools': [{'ref': 'application:read'}] if legacy else [], 'skills': []}}}})
    try:
        with db.transaction() as c:
            c.execute(f'CREATE TABLE executions(execution_id TEXT,status TEXT,request_json {column},checkpoint_json {column})')
            c.execute('INSERT INTO executions VALUES (%s,%s,%s,%s)', ('active', 'running', request, checkpoint))
            c.execute('INSERT INTO executions VALUES (%s,%s,%s,%s)', ('done', 'completed', request, checkpoint))
            before = c.execute('SELECT * FROM executions ORDER BY execution_id').fetchall()
        report = check(db)
        assert report['blocked_count'] == int(reason is not None)
        if reason:
            assert report['blockers'][0]['reason'] == reason
            assert report['blockers'][0]['execution_id'] == 'active'
        with db.read_current() as c:
            assert c.execute('SELECT * FROM executions ORDER BY execution_id').fetchall() == before
    finally:
        with db.transaction() as c:
            c.execute('DROP TABLE IF EXISTS executions')


@pytest.mark.parametrize('request_json', ['', '{}'], ids=['empty-text', 'empty-object'])
def test_empty_request_is_missing_evidence_not_an_empty_selection(request_json):
    db = portal_database(schema='tool_preflight_history')
    try:
        with db.transaction() as c:
            c.execute('CREATE TABLE executions(execution_id TEXT,status TEXT,request_json TEXT,checkpoint_json TEXT)')
            c.execute("INSERT INTO executions VALUES ('active','queued',%s,'')", (request_json,))
        assert check(db)['blockers'] == [{'kind': 'execution_snapshot', 'execution_id': 'active',
            'status': 'queued', 'reason': 'invalid_snapshot', 'field': 'request_json'}]
    finally:
        with db.transaction() as c:
            c.execute('DROP TABLE IF EXISTS executions')
