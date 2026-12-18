""":importance: P1

:module: workflow.paper
"""
from management_portal.features.paper import metadata
import json

import pytest

from management_portal.features.paper import ccf as paper_ccf, ccf_enrichment as paper_ccf_enrichment, dblp_metadata as paper_dblp_metadata


@pytest.mark.parametrize("section", ["conf", "journals"])
def test_ccf_challenge_does_not_erase_catalog_cache_or_retry(monkeypatch, tmp_path, section):
    """DBLP 返回访问验证页时报错且不重试，已有的年份目录缓存保持不变"""
    cache = tmp_path / "years.json"
    original = {"years": [{"year": 2025, "entry_id": "2025"}]}
    metadata.cache_put(cache, original)
    requests = []

    def fetch(query, limit):
        requests.append(query)
        raise paper_dblp_metadata.DblpMetadataError("DBLP 返回了访问验证页面")

    monkeypatch.setattr(paper_dblp_metadata, "_query", fetch)
    monkeypatch.setattr(paper_ccf, "_ccf_cache_key", lambda *args: cache)
    venue = {"dblp_conf_key": "fixture", "dblp_section": section}

    with pytest.raises(RuntimeError, match="DBLP 返回了访问验证页面"):
        paper_ccf._dblp_entries_for_venue(venue, force=True)

    assert len(requests) == 1
    assert metadata.cache_get(cache, None) == original
    assert paper_ccf._dblp_entries_for_venue(venue, allow_network=False) == original["years"]
    assert len(requests) == 1


def test_ccf_valid_catalog_still_loads_and_caches(monkeypatch, tmp_path):
    """DBLP 返回正常的会议年份目录时解析出年份和链接并写入缓存"""
    cache = tmp_path / "years.json"
    monkeypatch.setattr(paper_ccf, "_ccf_cache_key", lambda *args: cache)
    monkeypatch.setattr(paper_dblp_metadata, "_query", lambda *args, **kwargs: [{
        "toc": {"value": "https://dblp.org/db/conf/ppopp/ppopp2025"},
        "year": {"value": "2025"}, "count": {"value": "50"},
    }])

    entries = paper_ccf._dblp_entries_for_venue({"dblp_conf_key": "ppopp"}, force=True)

    assert [entry["year"] for entry in entries] == [2025]
    assert entries[0]["html_url"] == "https://dblp.org/db/conf/ppopp/ppopp2025"
    assert metadata.cache_get(cache, None)["years"] == entries


def test_ccf_paper_refresh_keeps_previous_results_on_source_failure(monkeypatch, tmp_path):
    """CCF 论文刷新时数据源失败，保留之前缓存的论文列表"""
    venue = {"dblp_conf_key": "ppopp", "dblp_section": "conf"}
    entry = {"entry_id": "2025", "year": 2025, "html_url": "https://dblp.org/db/conf/ppopp/ppopp2025"}
    cache = tmp_path / "papers.json"
    original = {"papers": [{"dblp_key": "conf/ppopp/Existing25", "title": "Existing paper"}], "entry": entry}
    metadata.cache_put(cache, original)
    monkeypatch.setattr(paper_ccf, "_ccf_venue_by_key", lambda key: venue)
    monkeypatch.setattr(paper_ccf, "_ccf_cache_key", lambda *args: cache)
    monkeypatch.setattr(paper_ccf, "_dblp_entries_for_venue", lambda *args, **kwargs: [entry])

    def fail(*args):
        raise paper_dblp_metadata.DblpMetadataError("source unavailable")

    monkeypatch.setattr(paper_dblp_metadata, "papers_for_entry", fail)
    with pytest.raises(paper_dblp_metadata.DblpMetadataError, match="source unavailable"):
        paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025", "refresh": "1"}, actor="alice")
    assert metadata.cache_get(cache, None) == original


def test_ccf_papers_keep_registered_order_and_serve_cache_without_network(monkeypatch, tmp_path):
    """CCF 论文列表标出已登记的论文，之后的读取直接用缓存不访问网络"""
    venue = {"dblp_conf_key": "ppopp", "dblp_section": "conf"}
    entry = {"entry_id": "2025", "year": 2025, "html_url": "https://dblp.org/db/conf/ppopp/ppopp2025"}
    cache = tmp_path / "papers.json"
    monkeypatch.setattr(paper_ccf_enrichment, "CCF_ENRICHMENT_CACHE_ROOT", tmp_path / "enrichment")
    monkeypatch.setattr(paper_ccf, "_ccf_venue_by_key", lambda key: venue)
    monkeypatch.setattr(paper_ccf, "_ccf_cache_key", lambda *args: cache)
    monkeypatch.setattr(paper_ccf, "_dblp_entries_for_venue", lambda *args, **kwargs: [entry])
    monkeypatch.setattr(paper_ccf, "resource_index_registrations",
                        lambda items, *, actor: ["", "paper-existing"] if actor == "alice" else ["", ""])
    papers = [{"dblp_key": "conf/ppopp/New25", "title": "New paper", "year": 2025}, {"dblp_key": "conf/ppopp/Existing25", "title": "Existing paper", "year": 2025}]
    monkeypatch.setattr(paper_dblp_metadata, "papers_for_entry", lambda *args: papers)
    loaded = paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025", "refresh": "1"}, actor="alice")
    assert loaded["papers"][0]["registered_paper_id"] == "paper-existing"
    assert not loaded["papers"][1]["registered"]
    monkeypatch.setattr(paper_dblp_metadata, "papers_for_entry", lambda *args: pytest.fail("cached read must not fetch"))
    assert paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025"}, actor="alice") == loaded
    other = paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025"}, actor="bob")
    assert [item["title"] for item in other["papers"]] == ["New paper", "Existing paper"]
    assert not any(item["registered_paper_id"] or item["registered"] for item in other["papers"])


@pytest.mark.parametrize("status", ["pending", "running", "done", "error", "web_pending"])
def test_ccf_catalog_projects_current_enrichment_without_restarting_work(monkeypatch, tmp_path, status):
    """CCF 论文列表读取时显示当前的补全结果，不重新抓取元数据也不提交新任务

    :importance: P2"""
    venue = {"dblp_conf_key": "ppopp", "dblp_section": "conf"}
    entry = {"entry_id": "2025", "year": 2025}
    paper = {"dblp_key": "conf/ppopp/Fixture25", "title": "Fixture paper"}
    untouched = {"dblp_key": "conf/ppopp/Untouched25", "title": "Untouched paper"}
    cache = tmp_path / "papers.json"
    original = {"papers": [{**paper, "enrichment": {"status": "done", "summary": "outdated"}}, untouched], "entry": entry}
    metadata.cache_put(cache, original)
    monkeypatch.setattr(paper_ccf, "_ccf_venue_by_key", lambda key: venue)
    monkeypatch.setattr(paper_ccf, "_ccf_cache_key", lambda *args: cache)
    monkeypatch.setattr(paper_ccf_enrichment, "CCF_ENRICHMENT_CACHE_ROOT", tmp_path / "enrichment")
    monkeypatch.setattr(paper_ccf, "resource_index_registrations", lambda items, *, actor: [""] * len(items))
    monkeypatch.setattr(paper_dblp_metadata, "papers_for_entry", lambda *args: pytest.fail("read must not fetch metadata"))
    monkeypatch.setattr(paper_ccf_enrichment, "_start_ccf_enrichment_task", lambda *args, **kwargs: pytest.fail("read must not submit work"))
    result_path = paper_ccf_enrichment._ccf_enrichment_cache_key(paper)
    result = {"status": status, "summary": "current output", "message_id": "msg_original"}
    metadata.cache_put(result_path, result)

    loaded = paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025"}, actor="alice")

    assert loaded["papers"][0]["enrichment"] == result
    assert loaded["papers"][1]["enrichment"] == {}
    assert metadata.cache_get(cache, None) == original
    result["summary"] = "updated through the domain, not a page button"
    metadata.cache_put(result_path, result)
    reloaded = paper_ccf.ccf_papers({"venue": "ppopp", "year": "2025"}, actor="alice")
    assert reloaded["papers"][0]["enrichment"] == result
    assert metadata.cache_get(result_path, None) == result


@pytest.mark.parametrize(("short", "long", "match"), [
    (39, 40, False), (40, 53, True), (40, 54, False), (42, 56, True), (42, 57, False),
])
def test_ccf_title_containment_both_directions(short, long, match):
    """短标题下限、长度比例、标点与双向包含仍按完整规范化标题判断。"""
    from management_portal.features.paper.ccf_matching import registration_candidates

    text = "".join(chr(0x4e00 + i) for i in range(long))
    for offset in range(long - short + 1):
        part = " ".join(text[offset:offset + short])
        for local, remote in ((text, part), (part, text)):
            assert registration_candidates([{"title": remote}], [{"id": "p", "title": local}]) == (
                [["p"]] if match else [[]]
            )


def test_ccf_candidate_precedence_and_collisions():
    """同一条目保留精确标识、完整标题和近似标题的有序备选。"""
    from management_portal.features.paper.ccf_matching import registration_candidates

    title = "Straße " + "原" * 42
    rows = [
        {"id": "partial", "title": title + "附录"},
        {"id": "collision", "title": "Other" + "原" * 42},
        {"id": "title", "title": title},
        {"id": "url", "analysis_path": "https://DBLP.org/x"},
        {"id": "key", "slug": "conf/a"},
        {"id": "doi2", "identifiers": {"doi": "https://doi.org/10.Test/A"}, "title": "Beta"},
        {"id": "doi1", "pdf_path": "10.test/a", "title": "alpha"},
    ]
    entry = {"title": "STRASSE-" + "原" * 42, "doi": "10.test/a",
             "dblp_key": "conf/A", "dblp_url": "https://dblp.org/x"}
    expected = ["doi1", "doi2", "key", "url", "title", "partial"]
    assert registration_candidates([entry, {}, entry], rows) == [expected, [], expected]
