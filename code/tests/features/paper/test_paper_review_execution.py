""":importance: P1

:module: workflow.paper
"""
from __future__ import annotations

import os
from pathlib import Path
from management_portal.features.paper import job_records, task_admission
from unittest import mock

import pytest

from management_portal.features.paper import ccf_enrichment as paper_ccf_enrichment, reviews as paper_reviews, state_store as paper_state_store, store as paper_store, summaries as paper_summaries


def test_status_checks_stored_subject_once_even_with_both_selectors(monkeypatch):
    from management_portal.features.paper import page_tools
    from management_portal.web import web_resources

    lookup = mock.Mock(return_value={"paper_id": "paper_hidden", "job_id": "selected"})
    monkeypatch.setattr(paper_reviews, "_review_job_by_id", lookup)
    require = mock.Mock(side_effect=PermissionError("hidden"))
    monkeypatch.setattr(web_resources, "_require_resource", require)
    with pytest.raises(PermissionError, match="hidden"):
        page_tools.get_paper_review_status({"paper_id": "paper_visible", "job_id": "selected"}, "alice")
    lookup.assert_called_once_with("selected")
    require.assert_called_once_with("paper_hidden", "alice")
    require.reset_mock()
    lookup.reset_mock()
    require.side_effect = None
    page_tools.get_paper_review_status({"job_id": "selected"}, "alice")
    lookup.assert_called_once_with("selected")
    require.assert_called_once_with("paper_hidden", "alice")


def test_review_status_summarizes_quota_failure_without_rewriting_diagnostics():
    """公开评审状态解释余额前提，持久原错误仍可用于诊断。"""
    raw = 'Provider kimi_primary HTTP 429: insufficient balance for upstream-account-example'
    job = {'job_id': 'quota-error', 'paper_id': 'paper_one', 'created_by': 'alice',
           'status': 'error', 'error': raw}
    paper_state_store.append('review_jobs', job)
    public = paper_reviews.get_review_status(job_id=job['job_id'], actor='alice')['job']
    assert public['error'] == '模型服务余额或额度不足，本次评审未完成。任务记录已保留。'
    assert public['job_id'] == job['job_id'] and public['status'] == 'error'
    assert paper_state_store.get('review_jobs', job['job_id'])['error'] == raw


@pytest.mark.parametrize("saved_result", [False, True])
def test_review_settles_dead_owner_without_regenerating(tmp_path, saved_result):
    """评审状态读取保留旧进程任务及已有结果，不触发恢复或重生成

    :importance: P2"""
    from management_common.process import observation

    owner = observation.process_identity()
    owner["start_ticks"] = "-1"  # Same PID after reuse must not be considered alive.
    job = {"job_id": "interrupted", "paper_id": "paper_one", "created_by": "alice",
           "review_id": "review_one", "status": "running", "process_owner": owner}
    review = {"review_id": "review_one", "summary": "Already generated", "status": "done"}
    paper_state_store.append("review_jobs", job)
    with paper_state_store.database().transaction() as db:
        assert job_records.claim_now(db, "paper-review", job["job_id"], 30)
    if saved_result:
        paper_state_store.append("reviews", review)
    with (mock.patch.object(paper_reviews, "_notify_paper_projection"),
          mock.patch.object(paper_reviews, "_generate_ai_review") as generate):
        settled = paper_reviews.get_review_status(job_id="interrupted", actor="alice")["job"]
        assert settled["status"] == "running"
        assert settled["result"] == (review if saved_result else {})
        assert paper_reviews.get_review_status(job_id="interrupted", actor="alice")["job"] == settled
        assert paper_state_store.get("review_jobs", "interrupted")["status"] == "running"
        generate.assert_not_called()


def test_review_does_not_settle_live_or_unproven_owner():
    """评审任务持有进程存活或无法确认时保持运行

    :importance: P2"""
    from management_common.process import observation

    owner = observation.process_identity()
    assert owner["pid"] == os.getpid()
    assert observation.process_is_alive(owner)
    assert observation.process_is_alive({**owner, "host": "another-host"})
    assert observation.process_is_alive({**owner, "pid_namespace": "another-namespace"})
    assert not observation.process_is_alive({**owner, "boot_id": "prior-boot", "pid_namespace": "prior-namespace"})


def test_review_recovery_preserves_concurrent_completion():
    """评审恢复保留并发完成结果且不覆盖存储

    :importance: P2"""
    job = {"job_id": "race", "paper_id": "paper_one", "status": "running", "process_owner": {"pid": 1}}
    review = {"review_id": "review_one"}
    paper_state_store.append("reviews", review)
    completed = {**job, "status": "done", "review_id": "review_one"}
    paper_state_store.append("review_jobs", completed)
    completed["result"] = review
    with (mock.patch('management_common.process.observation.process_is_alive', return_value=False),
          mock.patch.object(paper_state_store, "merge") as write):
        observed = paper_reviews.get_review_status(job_id="race", actor="alice")["job"]
        assert {key: observed[key] for key in completed} == completed
        write.assert_not_called()


def test_review_status_recovers_latest_current_actor_job_contracts(subtests, isolated_portal_case):
    """评审状态按当前用户选择最新任务且未知任务报错"""
    with subtests.test(contract='test_review_status_recovers_latest_current_actor_job'), isolated_portal_case() as case_path:
        older = {'job_id': 'older', 'paper_id': 'paper_one', 'created_by': 'alice', 'status': 'done', 'created_at': 1}
        current = {'job_id': 'current', 'paper_id': 'paper_one', 'created_by': 'alice', 'status': 'queued', 'created_at': 2}
        other = {'job_id': 'other', 'paper_id': 'paper_one', 'created_by': 'bob', 'status': 'queued', 'created_at': 3}
        for job in (older, current, other):
            paper_state_store.append('review_jobs', job)
        with mock.patch.object(paper_state_store, "records", side_effect=AssertionError("full history")):
            public = paper_reviews.get_review_status(paper_id='paper_one', actor='alice')['job']
        assert {key: public[key] for key in current} == current
        assert public['can_retry'] is False and public['diagnostics'] == {'error': '', 'step': ''}
        assert paper_reviews.get_review_status(paper_id='paper_two', actor='alice') == {'job': None}
    with subtests.test(contract='test_review_status_rejects_unknown_job_without_starting_work'), isolated_portal_case() as case_path:
        with mock.patch.object(paper_reviews, '_review_job_by_id', return_value=None), pytest.raises(KeyError):
            paper_reviews.get_review_status(job_id='missing', actor='alice')


def test_review_status_checks_actor_and_paper(subtests, isolated_portal_case):
    """评审状态查询校验身份与关联论文"""
    scenarios = (
        ("alice", "paper_one", None),
        ("bob", "paper_one", None),
        ("Alice", "paper_one", None),
        ("alice", "paper_two", ValueError),
        ("bob", "paper_two", ValueError),
        ("", "paper_one", PermissionError),
        ("resident_invalid", "paper_one", ValueError),
    )
    for actor, paper_id, error in scenarios:
        with subtests.test(actor=actor, paper_id=paper_id), isolated_portal_case():
            job = {"job_id": "current", "paper_id": "paper_one", "created_by": "alice", "status": "running"}
            with mock.patch.object(paper_reviews, "_review_job_by_id", return_value=job):
                if error is None:
                    public = paper_reviews.get_review_status(job_id="current", paper_id=paper_id, actor=actor)['job']
                    assert {key: public[key] for key in job} == job
                    assert public['can_retry'] is False
                else:
                    with pytest.raises(error):
                        paper_reviews.get_review_status(job_id="current", paper_id=paper_id, actor=actor)


def test_paper_summary_and_ccf_send_one_task_to_their_role_residents(subtests, isolated_portal_case):
    """论文摘要与 CCF 补全各向自己的角色 Resident 投递一次任务

    简短摘要只投递给 paper:summary，CCF 补全只投递给 paper:ccf；调用只带发起者和角色，由角色 Resident 按自己的设置执行。

    :aspects: functional, behavior
    :design: decision_e37f240e186d
    """
    for feature, scope in [("summary", "paper:summary"), ("ccf", "paper:ccf")]:
        with subtests.test(feature=feature), isolated_portal_case() as case_path:
            paper = {"id": "paper_0123456789ab", "title": "Test fixture", "abstract": "Synthetic material"}
            if feature == "summary":
                job = {"actor": "alice", "paper_id": paper["id"], "kind": "summary", "summary_input": {"phase": "new"}}
                with mock.patch.object(paper_summaries, "_paper_run_record_by_job_id", return_value=job), mock.patch.object(
                    paper_summaries.paper_summary_input, "require_paper_read"
                ), mock.patch.object(paper_summaries.paper_summary_input, "reply", return_value=("受控测试摘要。", {})) as complete:
                    paper_summaries._generate_paper_summary(paper, actor="alice", job_id="summary-1")
                options = complete.call_args.kwargs
                assert options["job_id"] == "summary-1" and options["paper_id"] == paper["id"]
                assert len(options["metadata"]["material_version"]) == 64
            else:
                with mock.patch.object(paper_ccf_enrichment, "_resident_reply", return_value=("受控测试摘要。", {})) as complete:
                    paper_ccf_enrichment._generate_ccf_enrichment_summary(paper, [], actor="alice")
                options = complete.call_args.kwargs
                assert options["resident_scope"] == scope
            complete.assert_called_once()
            assert options["actor"] == "alice" and options["metadata"]["source_identity"]


def test_a_failed_paper_summary_is_an_error_and_is_not_delivered_again():
    """论文摘要失败时直接报错且不重新投递

    paper:summary 返回错误时，摘要生成直接报错，只投递一次；任务文本保留摘要材料对证据性质的限定。

    :aspects: functional, behavior
    :design: decision_e37f240e186d
    """
    paper = {
        "id": "paper_0123456789ab",
        "title": "Failure fixture",
        "abstract": "Synthetic material",
    }
    job = {"actor": "alice", "paper_id": paper["id"], "kind": "summary", "summary_input": {"phase": "new"}}
    with mock.patch.object(paper_summaries, "_paper_run_record_by_job_id", return_value=job), mock.patch.object(
        paper_summaries.paper_summary_input, "require_paper_read"
    ), mock.patch.object(paper_summaries.paper_summary_input, "reply",
        side_effect=RuntimeError("paper:summary returned an empty reply"),
    ) as complete, pytest.raises(RuntimeError, match="empty reply"):
        paper_summaries._generate_paper_summary(paper, actor="alice", job_id="summary-1")

    complete.assert_called_once()
    # The request keeps the source's own qualifiers (synthetic, example, unverified) instead of promoting them.
    assert "如实保留摘要材料对证据性质的限定" in complete.call_args.kwargs["prompt"]


def test_paper_review_runs_as_portal_business_task(
    tmp_path: Path,
) -> None:
    """论文评审作为后台业务任务运行并保存结果与索引通知

    :importance: P2"""
    paper = {
        "id": "paper_0123456789ab",
        "title": "Durable Review Paper",
    }
    review = {
        "review_id": "review_abcdef012345",
        "paper_id": paper["id"],
        "title": "Review",
        "summary": "Shared result",
        "created_by": "sample_admin",
    }
    with (
        mock.patch.object(paper_store, "DATA_ROOT", tmp_path),
        mock.patch.object(
            paper_reviews,
            "_all_papers",
            side_effect=AssertionError('Review start must not enumerate the library'),
        ) as library,
        mock.patch.object(paper_reviews, '_paper_by_id', return_value=paper) as lookup,
        mock.patch.object(
            paper_reviews,
            "get_resource_service",
        ) as resource_service,
        mock.patch(
            'management_portal.features.paper.task_admission.enqueue',
            wraps=task_admission.enqueue,
        ) as start,
    ):
        resource_service.return_value.new_id.return_value = review["review_id"]
        job = paper_reviews.start_review(
            {"paper_id": paper["id"]},
            "sample_admin",
        )

        assert job["status"] == "queued"
        assert "runner" not in job
        assert "execution_id" not in job or not job["execution_id"]
        start.assert_called_once()
        assert paper_reviews.start_review({'paper_id': paper['id']}, 'sample_admin')['job_id'] == job['job_id']
        start.assert_called_once()
        assert all(call.args == (paper['id'],) for call in lookup.call_args_list)
        library.assert_not_called()
        # Background generation may read related papers; HTTP admission cannot.
        library.side_effect = None
        library.return_value = [paper]

        with (
            mock.patch.object(
                paper_reviews,
                "_generate_ai_review",
                return_value=review,
            ),
            mock.patch.object(
                paper_reviews,
                "_review_markdown_path",
                return_value=tmp_path / "review.md",
            ),
            mock.patch.object(
                paper_reviews,
                "_write_review_markdown",
            ),
        ):
            owner = paper_reviews.paper_job_ownership
            results = []
            assert owner.run(job['job_id'], lambda identity: results.append(paper_reviews._run_review_job(identity)), adapter=owner.TableAdapter('review_jobs'))
            result = results[0]

        assert result == review
        stored_job = paper_reviews._review_job_by_id(job["job_id"])
        assert stored_job["status"] == "done"
        assert stored_job["result"] == review
        assert paper_reviews.list_reviews(paper["id"]) == {"reviews": [review]}
        resource_service.return_value.notify_source_changed.assert_called_once_with(
            path=str(tmp_path / "review.md"), resource_type="review",
            resource_id=review["review_id"], kind="updated",
        )


def test_review_status_by_job_checks_the_job_paper(isolated_portal_case):
    """按 job_id 查询评审状态时，对这个任务所属的论文做读取判定"""
    from management_portal.features.paper.http import PaperHttp

    with isolated_portal_case():
        paper_state_store.append("review_jobs", {"job_id": "job_one", "paper_id": "paper_one",
                                                 "created_by": "alice", "status": "running"})
        respond, require = mock.Mock(), mock.Mock(side_effect=PermissionError("hidden"))
        http = PaperHttp(respond=respond, exception_response=None, media_file=None, get_auth=None, authorize=None,
                         read_json=None, read_multipart=None, multipart_limit=0, body_too_large=None,
                         require_resource=require, require_active_actor=None,
                         project_ids=None, notify_index=None)
        with pytest.raises(PermissionError):
            http.review_status(None, {"job_id": ["job_one"]}, "bob")
        require.assert_called_once_with("paper_one", "bob")
        respond.assert_not_called()
        require.side_effect = None
        http.review_status(None, {"job_id": ["job_one"]}, "alice")
        assert respond.call_args.args[2]["job"]["job_id"] == "job_one"
