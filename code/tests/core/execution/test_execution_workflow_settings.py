"""Workflow projections govern evidence without entering model transport.

:module: execution.service
"""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from management_portal.execution.request_timing import observed_timing
from management_portal.execution.service_settings import RETENTION_DAYS, ExecutionSettings
from tests.support.database_test_support import connect

TIMING = 'system:request-timing:enabled'
DEFAULT_RETENTION = {name: default for name, (_minimum, _maximum, default) in RETENTION_DAYS.items()}
# Settings these tests leave alone keep their defaults.
UNTOUCHED = DEFAULT_RETENTION


def test_reopen_settings_while_backup_holds_read_lock():
    """备份持有读锁时仍可重新加载执行设置"""
    from contextlib import contextmanager

    settings = ExecutionSettings()
    settings.project_workflow_switch(TIMING, False)

    class BoundedDatabase:
        @contextmanager
        def transaction(self):
            with settings.database.transaction() as connection:
                connection.execute("SET LOCAL lock_timeout = '150ms'")
                yield connection

    with settings.database.transaction() as backup:
        backup.execute('LOCK TABLE service_settings IN ACCESS SHARE MODE')
        reopened = ExecutionSettings(database=BoundedDatabase())
        assert reopened.get()['model_request_timing_enabled'] is False
        assert reopened.managed_workflow_keys() == {RECORDING}






def test_harness_retention_is_validated_and_never_claims_a_workflow_key():
    """Harness保留期独立校验并更新；不产生工作流开关或认领工作流key。"""
    settings = ExecutionSettings()
    assert settings.update_retention({'harness_retention_days': 60}) == {
        'model_request_timing_enabled': True, 'harness_retention_days': 60,
    }
    for invalid in ({'harness_retention_days': 20}, {'harness_retention_days': 366}, {'harness_retention_days': 30.5},
                    {'harness_retention_days': True}, {'harness_retention_days': 30, 'typo': 3}, {}):
        with pytest.raises(ValueError):
            settings.update_retention(invalid)
    assert ExecutionSettings().get()['harness_retention_days'] == 60
    assert settings.managed_workflow_keys() == set()




def test_timing_projection_controls_persistence_without_changing_response():
    """计时投影控制记录持久化且保留响应内容"""
    settings = ExecutionSettings()
    response = {'started_at': '2026-10-15T00:00:00Z', 'finished_at': '2026-10-15T00:00:02Z', 'content': 'answer'}
    settings.project_workflow_switch(TIMING, False)
    assert observed_timing(response) == {}
    assert response['content'] == 'answer'
    settings.project_workflow_switch(TIMING, True)
    assert observed_timing(response) == {key: response[key] for key in ('started_at', 'finished_at')}
