"""Permission tests never touch the Portal's own database.

:module: spec.design-governance
"""
from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path


from tests.core.management_common.postgres_test_database import server_address


def test_database_is_a_disposable_namespace_off_the_portal_server(production_database_addresses):
    """权限测试使用一次性的 pytest_ 命名空间，不连接 Portal 生产数据库服务器"""
    assert configuration().database_namespace.startswith("pytest_")
    assert server_address(configuration().database_url) not in production_database_addresses
