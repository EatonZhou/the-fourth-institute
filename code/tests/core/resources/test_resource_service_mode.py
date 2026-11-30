"""Only the instance's resource service keeps a resource index.

Processes that do not configure a ResourceService mode are clients of their
instance's service; a process that runs it locally must name the index schema,
so no process silently builds a second index of its own.


:module: resource.service
"""
from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path

import pytest

from management_portal.resources import runtime
from management_portal.resources.config import resource_database_schema, resource_service_mode
from management_portal.resources.transport import ResourceServiceClient


def test_unconfigured_process_is_a_client_of_its_instance_service(monkeypatch, tmp_path):
    """未配置模式的进程是 ResourceService 客户端

    未设置 PORTAL_RESOURCE_SERVICE_MODE 的进程通过实例的 resource-service.sock 访问 ResourceService，不在本进程建立资源索引。
    """
    configure_service_mode('resource', 'client')
    configure_socket('resource', str(tmp_path / 'resource-service.sock'))
    monkeypatch.setattr(runtime, "_SERVICE", None)
    assert resource_service_mode() == "client"
    service = runtime.get_resource_service()
    assert isinstance(service, ResourceServiceClient)
    assert service.socket_path == tmp_path / "resource-service.sock"


def test_index_schema_is_explicit_process_configuration():
    configure_runtime(resource_schema='resource_release', database_namespace='')
    assert resource_database_schema() == 'resource_release'
    configure_runtime(resource_schema='resources', database_namespace='pytest_probe')
    assert resource_database_schema() == 'resources'



def test_export_reads_the_configured_shared_index(monkeypatch):
    from management_portal.distribution.database import DatabaseSnapshot

    class Connection:
        def execute(self, statement, values):
            self.values = values
            return self

        def fetchone(self):
            return {"name": None}

    source = object.__new__(DatabaseSnapshot)
    source.connection = Connection()
    configure_runtime(database_namespace='')
    configure_runtime(resource_schema='resource_release')
    assert source.read_index() == {}
    assert source.connection.values == ("resource_release.resource_index_records",)
    configure_runtime(resource_schema='site_resources')
    assert source.read_index() == {}
    assert source.connection.values == ("site_resources.resource_index_records",)


def test_only_the_installed_resource_component_runs_the_index_locally(monkeypatch, tmp_path):
    """只有资源服务组件在本地运行索引

    实例服务的启动命令中，只有 resource 组件以 local 模式运行 ResourceService，其余进程都是它的客户端。
    """
    from management_portal.execution.shared import service_runtime as instance_runtime
    from management_common.instance.manifest import load
    from tests.support.instance_test_support import write_instance

    instance = load(write_instance(tmp_path / "instance"))
    monkeypatch.setattr(instance_runtime.code_environment, "runtime_python", lambda code: "python")
    monkeypatch.setattr(instance_runtime.code_environment, "native_binary", lambda code, name: tmp_path / name)
    local = [component for component in instance.document["services"]["components"]
             if component not in {"postgres", "nats"}
             and instance_runtime.component_command(instance, component)[1]["PORTAL_PROCESS_COMPONENT"] == "resource"]
    assert local == ["resource"]
