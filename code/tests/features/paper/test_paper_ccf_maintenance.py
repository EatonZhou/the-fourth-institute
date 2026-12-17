"""RunScript cache maintenance must not consult Portal's registration database.

:module: spec.design-governance
:design: decision_8b510cbd9c58
"""
from management_portal.features.paper import metadata
import json
from management_portal.features.paper import ccf as paper_ccf, chat_context as paper_chat_context, collection_jobs as paper_collection_jobs, dblp_metadata as paper_dblp_metadata, library as paper_library, search as paper_search


def test_refresh_cache_without_registration_database(monkeypatch, tmp_path):
    """读不到论文登记数据库时，CCF 缓存刷新仍能完成并写入论文列表

    :design-point:"""
    venue={'dblp_conf_key':'ppopp','dblp_section':'conf','rank':'A'}
    entry={'entry_id':'2025','year':2025}
    cache=tmp_path/'papers.json'
    monkeypatch.setattr(paper_ccf,'CCF_REFRESH_REPORT_KEY',tmp_path/'refresh.json')
    monkeypatch.setattr(paper_ccf,'_ccf_catalog',lambda **kwargs:[venue])
    monkeypatch.setattr(paper_ccf,'_ccf_venue_by_key',lambda key:venue)
    monkeypatch.setattr(paper_ccf,'_ccf_cache_key',lambda *args:cache)
    monkeypatch.setattr(paper_ccf,'_dblp_entries_for_venue',lambda *args,**kwargs:[entry])
    monkeypatch.setattr(paper_dblp_metadata,'papers_for_entry',lambda *args:[{'title':'Fixture','dblp_key':'fixture/2025'}])
    def no_database():
        raise RuntimeError('database credentials unavailable in sandbox')
    monkeypatch.setattr(paper_search,'resource_index_papers',no_database)
    monkeypatch.setattr(paper_ccf,'resource_index_papers',paper_search.resource_index_papers)
    monkeypatch.setattr(paper_collection_jobs,'resource_index_papers',paper_search.resource_index_papers)
    monkeypatch.setattr(paper_library,'resource_index_papers',paper_search.resource_index_papers)
    monkeypatch.setattr(paper_chat_context,'resource_index_papers',paper_search.resource_index_papers)
    result=paper_ccf.refresh_ccf_cache()
    assert result['errors']==[]
    assert result['paper_count']==1
    assert metadata.cache_get(cache, None)['papers'][0]['title']=='Fixture'


def test_progress_report_ignores_directory_lock(monkeypatch, tmp_path):
    import psycopg
    from management_common.directory.cleanup_store import get_directory_cleanup_store

    path = tmp_path / 'ccf' / 'refresh.json'
    venue = {'dblp_conf_key': 'fixture', 'rank': 'A'}
    fetches = []

    def papers(params):
        if params.get('refresh'):
            fetches.append(params['year'])
        return {'count': 7}

    queue = get_directory_cleanup_store()
    write_cache = paper_ccf._write_cache
    lock = queue.lock
    timeouts = []

    def contended_write(target, report):
        if report['paper_count'] == 7 and not timeouts:
            with psycopg.connect(queue.database.dsn) as blocker:
                lock(blocker)
                def short_wait(connection):
                    connection.execute("SET LOCAL lock_timeout = '100ms'")
                    lock(connection)
                with monkeypatch.context() as patch:
                    patch.setattr(queue, 'lock', short_wait)
                    try:
                        write_cache(target, report)
                    except psycopg.errors.LockNotAvailable as exc:
                        timeouts.append(exc.sqlstate)
                        raise
        else:
            write_cache(target, report)

    monkeypatch.setattr(paper_ccf, 'CCF_REFRESH_REPORT_KEY', path)
    monkeypatch.setattr(paper_ccf, '_ccf_catalog', lambda **kwargs: [venue])
    monkeypatch.setattr(paper_ccf, '_dblp_entries_for_venue', lambda *a, **kw: [{'year': 2025}])
    monkeypatch.setattr(paper_ccf, 'ccf_papers_cache', papers)
    monkeypatch.setattr(paper_ccf, '_write_cache', contended_write)
    result = paper_ccf.refresh_ccf_cache()
    assert not timeouts
    assert fetches == ['2025']
    assert result['finished_at'] and result['paper_count'] == 7 and result['errors'] == []
    assert metadata.cache_get(path, None) == result


def test_refresh_report_propagates_persistent_lock_timeout(monkeypatch):
    import pytest
    from psycopg.errors import LockNotAvailable

    def locked(path, report):
        raise LockNotAvailable("busy")

    delays = []
    monkeypatch.setattr(paper_ccf, '_write_cache', locked)
    monkeypatch.setattr(paper_ccf.time, 'sleep', delays.append)
    with pytest.raises(LockNotAvailable):
        paper_ccf._write_refresh_report({})
    assert delays == [1, 2]
