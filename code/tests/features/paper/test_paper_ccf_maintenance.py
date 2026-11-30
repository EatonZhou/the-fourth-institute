"""RunScript cache maintenance must not consult Portal's registration database.

:module: spec.design-governance
:design: decision_8b510cbd9c58
"""
import json
from management_portal.features.paper import ccf as paper_ccf, chat_context as paper_chat_context, collection_jobs as paper_collection_jobs, dblp_metadata as paper_dblp_metadata, library as paper_library, search as paper_search


def test_refresh_cache_without_registration_database(monkeypatch, tmp_path):
    """读不到论文登记数据库时，CCF 缓存刷新仍能完成并写入论文列表

    :design-point:"""
    venue={'dblp_conf_key':'ppopp','dblp_section':'conf','rank':'A'}
    entry={'entry_id':'2025','year':2025}
    cache=tmp_path/'papers.json'
    monkeypatch.setattr(paper_ccf,'CCF_REFRESH_REPORT_PATH',tmp_path/'refresh.json')
    monkeypatch.setattr(paper_ccf,'_ccf_catalog',lambda **kwargs:[venue])
    monkeypatch.setattr(paper_ccf,'_ccf_venue_by_key',lambda key:venue)
    monkeypatch.setattr(paper_ccf,'_ccf_cache_path',lambda *args:cache)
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
    assert json.loads(cache.read_text())['papers'][0]['title']=='Fixture'
