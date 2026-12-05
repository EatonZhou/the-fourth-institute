"""Transient receipts end on authenticated completion of the matching turn."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
import psycopg
import pytest
from management_common.portal.database import portal_database_url
from management_portal.resources.content_changes import ContentChangeStore
from management_portal.resources import content_retention as policy
from tests.support.feature_storage_installation_support import configured, runtime

ACTOR='resident_0123456789ab'


@pytest.fixture
def store(configured):
    result=ContentChangeStore();result.install();return result


def probe(identity):return {'status':'completed','agent_id':ACTOR}


def add(store,*,version=None,refs=None):
    identity=uuid4().hex
    payload={'change_id':identity,'resource_id':'skill_example','execution_id':'e','actor':ACTOR,
             'address':'skill_example/file/main.txt','path':'/synthetic/main.txt',
             'created_at':datetime.now(timezone.utc).isoformat(),
             'before':{'text':'a','sha256':'a','version':version or {}},
             'after':{'text':'b','sha256':'b','version':version or {}}}
    if refs:payload['version_recovery_change_ids']=refs
    store.append('e',ACTOR,payload)
    return identity


def acknowledge(store,ids):return policy.acknowledge(store,'e',ACTOR,ids,'msg_card',probe)


@pytest.mark.parametrize("truncated", [False, True])
def test_card_confirmation_requires_committed_message_and_artifact(store,monkeypatch,truncated):
    from management_common.resource.turn_artifacts import segment_id
    from management_portal.society_service.resident import resource_changes
    identity=add(store)
    segment=segment_id('e',ACTOR);message='msg_'+segment.removeprefix('segment_')
    schema=store.database.schema
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'CREATE TABLE {schema}.f4_test_consumer(kind text PRIMARY KEY,payload jsonb)')
    def read(kind):
        with psycopg.connect(portal_database_url()) as c:
            row=c.execute(f'SELECT payload FROM {schema}.f4_test_consumer WHERE kind=%s',(kind,)).fetchone()
            return row[0] if row else None
    repository=SimpleNamespace(agent_data=SimpleNamespace(chat_message=lambda *_:read('message'),operation_record=lambda _:read('artifact')))
    def commit_receipt(execution,actor,message_id,ids):return policy.acknowledge(store,execution,actor,ids,message_id,probe)
    monkeypatch.setattr(resource_changes,'get_resource_service',lambda:SimpleNamespace(content_changes_committed=commit_receipt))
    part={'type':'resource_changes','segment_id':segment,'execution_id':'e','changes':[{'change_id':identity}]}
    if truncated:
        part["diff_truncated"] = True
        part["changes"] = []
    data={'message_id':message,'execution_id':'e','content_parts':[part]}
    with psycopg.connect(portal_database_url()) as writer:
        writer.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('message',json.dumps(data)))
        # Intent/another connection's uncommitted append cannot release receipts.
        resource_changes.confirm_committed(repository,ACTOR,'e')
        writer.rollback()
    with psycopg.connect(portal_database_url()) as c:
        c.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('artifact',json.dumps({'content':part})))
    resource_changes.confirm_committed(repository,ACTOR,'e')
    assert len(store.for_execution("e",ACTOR)) == 1
    with psycopg.connect(portal_database_url()) as c:c.execute(f'INSERT INTO {schema}.f4_test_consumer VALUES(%s,%s)',('message',json.dumps(data)))
    resource_changes.confirm_committed(repository,ACTOR,'e')
    assert store.for_execution("e", ACTOR) == []
    # Idempotent retry does not move the operation boundary or manufacture extra rows.
    resource_changes.confirm_committed(repository,ACTOR,'e');assert store.for_execution("e", ACTOR) == []


def test_authenticated_society_only_and_owner_acknowledgement(store,monkeypatch):
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.service import ResourceService
    from management_portal.resources import service_ports
    server=object.__new__(ResourceServiceServer)
    server.service=object.__new__(ResourceService)
    monkeypatch.setattr(service_ports,'service_ports',lambda:SimpleNamespace(execution_owner_state=probe))
    identity=add(store)
    params={'execution_id':'e','resident_id':ACTOR,'message_id':'msg_card','change_ids':[identity]}
    with pytest.raises(PermissionError):server.dispatch('resource.content_changes.committed',params,actor=ACTOR)
    with pytest.raises(PermissionError):server.dispatch('resource.content_changes.committed',params,actor='')
    assert server.dispatch('resource.content_changes.committed',params,actor='society-service') == {'confirmed': 1}
    assert store.for_execution("e", ACTOR) == []



@pytest.mark.parametrize("facts", [{"status":"running","agent_id":ACTOR},
                                   {"status":"completed","agent_id":"someone_else"}])
def test_mismatched_terminal_evidence_preserves_original(store, facts):
    change = add(store)
    with pytest.raises(ValueError):
        policy.acknowledge(store,"e",ACTOR,[change],"msg_card",lambda _: facts)
    assert [item["change_id"] for item in store.for_execution("e",ACTOR)] == [change]
