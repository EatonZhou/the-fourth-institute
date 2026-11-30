"""Shared test fixtures for paper search batches."""

from __future__ import annotations
import json
import pytest
from management_portal.society_service.runtime import shared_search_adapter as adapter
from tests.support.shared_search_adapter_test_support import make_surface_jobs


ACTOR = 'test-actor'


def catalog(count, summary_size=500):
    return [{'paper_id': f'paper_{index:012x}', 'title': f'Paper {index}: multi-agent collaboration',
             'abstract': '多智能体协作与任务规划。' * (summary_size // 12),
             'tags': ['planning', 'collaboration']} for index in range(count)]


def prompt_rows(prompt):
    return json.loads(prompt.split('\n', 1)[1])['candidates']


@pytest.fixture
def paper_jobs(tmp_path, monkeypatch):
    jobs = make_surface_jobs('paper', tmp_path, monkeypatch)
    jobs.candidates[ACTOR] = catalog(6)
    # Simulate inputs frozen by the old planner to exercise batch recovery.
    # New searches use the complete-input planner tested separately below.
    monkeypatch.setattr(adapter, 'candidate_prompts', lambda job, rows: [
        adapter.candidate_prompt(job, rows[index:index + 2])
        for index in range(0, len(rows), 2)
    ] or [adapter.candidate_prompt(job, [])])

    def complete(**kwargs):
        result = jobs.completion(**kwargs)
        rows = prompt_rows(kwargs['prompt'])
        result['message'] = json.dumps({'results': [
            {'paper_id': row['paper_id'], 'score': 70 + int(row['paper_id'][-2:], 16) % 30,
             'reason': row['title']} for row in rows
        ], 'query_interpretation': 'multi-agent collaboration', 'notes': 'batch evaluated'})
        return result

    jobs.complete = complete
    jobs.invoke.side_effect = complete
    return jobs
