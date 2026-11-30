"""Independent replay and provenance records retain raw history in their owner.

:module: resource.service
"""
import pytest
from psycopg.types.json import Jsonb
from management_portal.resources import tombstone_store
from management_portal.resources.registry_store import RegistryStore
from management_portal.resources.domain_projection_evidence import SOURCE_COLLECTION as S, EVIDENCE_COLLECTION as E
from tests.support.directory_fixture_support import directory_owners  # noqa: F401

RID = 'resident_123456abcdef'


@pytest.mark.usefixtures('directory_owners')
def test_source_only_change_does_not_rewrite_provenance_and_exact_retries_are_noops():
    store = RegistryStore()
    source = {'schema':'legacy', 'resource_id':RID, 'source_fingerprint':'unverifiable', 'extra':[None,True]}
    evidence = {'resource_id':RID, 'domain_identity':'', 'incoming_descriptor':{'unknown':'original'}}
    with store.writer(S,E) as w:
        w.put(S,RID,source); w.put(E,RID,evidence)
    def versions():
        with store.database.read() as c:
            return {r['collection']:(r['revision'],r['xmin']) for r in c.execute(
                'SELECT collection,revision,xmin::text AS xmin FROM domain_tombstone_records')}
    before = versions()
    with store.writer(S,E) as w:
        w.put(S,RID,source); w.put(E,RID,evidence)
    assert versions() == before
    with store.writer(S) as w: w.put(S,RID,{**source,'extra':[None,False]})
    after = versions()
    assert after[E] == before[E] and after[S] != before[S]
    with store.writer(S) as w: w.delete(S,RID)
    assert store.get(S,RID) is None and store.get(E,RID) == evidence


@pytest.mark.isolated_storage_shape
@pytest.mark.usefixtures('directory_owners')
def test_formal_offline_install_preserves_missing_independent_facts_and_refuses_conflicts():
    from scripts.tfi_release_initialization import initialize_directory_dependencies
    store = RegistryStore(); db=store.database
    source = {'resource_id':RID, 'source_fingerprint':'old-invalid', 'future_top':{'keep':True}}
    other = 'lineage_123456abcdef'
    evidence = {'schema':None, 'domain_identity':'lineage-service', 'resource_id':other, 'unknown':['retain']}
    with db.transaction() as c:
        for kind,rid,revision,doc in [(S,RID,7,source),(E,other,11,evidence)]:
            c.execute('INSERT INTO registry_documents VALUES(%s,%s,%s,%s)',(kind,rid,revision,Jsonb(doc)))
            c.execute('INSERT INTO registry_collections VALUES(%s,%s)',(kind,revision))
    with pytest.raises(RuntimeError,match='owner transfer'): RegistryStore().install()
    with db.transaction() as c: initialize_directory_dependencies(c.raw)
    assert store.get(S,RID)==source and store.get(E,other)==evidence
    assert store.get(E,RID) is None and store.get(S,other) is None
    with db.read() as c:
        assert sorted(r[0] for r in c.execute('SELECT revision FROM domain_tombstone_records')) == [7,11]
        assert not c.execute('SELECT 1 FROM registry_documents WHERE collection=ANY(%s)',(list(tombstone_store.KINDS),)).fetchone()
    with db.transaction() as c:
        assert tombstone_store.import_restored(c,db.schema)==0
        c.execute('INSERT INTO registry_documents VALUES(%s,%s,%s,%s)',(S,RID,8,Jsonb(source)))
    with pytest.raises(ValueError,match='authorities disagree'):
        with db.transaction() as c: tombstone_store.import_restored(c,db.schema)
    with db.read() as c:
        assert c.execute('SELECT revision FROM registry_documents WHERE collection=%s',(S,)).fetchone()[0] == 8
        assert c.execute('SELECT revision FROM domain_tombstone_records WHERE collection=%s',(S,)).fetchone()[0] == 7
