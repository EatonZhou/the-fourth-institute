"""Published role history uses the Resident target access path.

:module: workbench.panels
"""
import json
from uuid import uuid4

from management_common.portal.database import portal_database
from management_portal.workbench.store import Store


def test_install_indexes_existing_targets_and_keeps_published_history(monkeypatch, record_property):
    store = Store()
    store.database = portal_database(schema='bindings_' + uuid4().hex[:12])
    store.install()
    with store.database.transaction() as db:
        db.execute('DROP INDEX binding_targets_resident_idx')
        db.execute("INSERT INTO apps VALUES ('page','alice','paper',3,2,now(),now(),'')")
        db.execute("INSERT INTO native_entrypoints VALUES ('paper','page')")
        db.execute("INSERT INTO versions SELECT 'page',rev,'','','','',now() FROM generate_series(1,3) rev")
        db.execute("INSERT INTO bindings SELECT 'page',rev,'main','lineage' FROM generate_series(1,3) rev")
        db.execute("""
            INSERT INTO binding_targets
            SELECT 'page',1,'main','residents','role-' || n,'other-' || n FROM generate_series(1,12000) n
        """)
        db.execute("""INSERT INTO binding_targets VALUES
            ('page',1,'main','residents','history','requested'),
            ('page',2,'main','residents','current','requested'),
            ('page',2,'main','events','event','requested'),
            ('page',2,'main','residents','surface-chat:alice:paper:private','requested'),
            ('page',3,'main','residents','draft','requested')""")
        db.execute('ANALYZE binding_targets')
    with store.database.read_current() as db:
        connection_class = type(db)
    execute = connection_class.execute
    plans = []

    def observed(connection, statement, *args, **kwargs):
        if isinstance(statement, str) and statement.startswith('SELECT DISTINCT t.target_id'):
            plan = execute(connection, 'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + statement, *args).fetchone()[0]
            plans.append(plan[0]['Plan'])
        return execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(connection_class, 'execute', observed)
    def roles():
        return sorted(row['name'] for row in store.registered_role_targets(['requested']))

    assert roles() == ['current', 'history']
    store.install()
    store.install()
    assert roles() == ['current', 'history']
    assert 'binding_targets_resident_idx' in json.dumps(plans[-1])
    record_property('fixture_target_count', 12005)
    for label, plan in zip(('before', 'after'), plans):
        record_property(label + '_shared_buffers', plan['Shared Hit Blocks'] + plan['Shared Read Blocks'])
