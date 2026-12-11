"""Each deployment's socket, lock and signing key live in ``runtime/deployments/<deployment>/``.

:module: operations.deployment
:design: decision_d88306d0bd17
:profiles: local.fixture
:risk: no-external-side-effects
"""
from tests.support.security_http_support import session_request
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import os
import stat
from unittest.mock import patch

import pytest

from management_common import rpc_auth
from tests.support.instance_test_support import select_instance


@pytest.fixture
def paired(tmp_path, monkeypatch):
    for name in ("PORTAL_DEPLOYMENT", "PORTAL_RESOURCE_RPC_SIGNING_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return select_instance(monkeypatch, tmp_path / "site", dev=True)


@pytest.mark.parametrize("deployment", ["dev", "release"])
def test_a_web_process_serves_its_own_deployments_socket(paired, monkeypatch, deployment):
    """Web 进程的指令 socket 在自己部署的运行目录中，不取自环境变量"""
    from management_portal.hatg.socket_rpc import web_service_socket
    configure_runtime(web_deployment=deployment)
    monkeypatch.setenv("PORTAL_WEB_SERVICE_SOCKET", str(paired.root / "elsewhere.sock"))
    assert web_service_socket() == paired.root / "runtime/deployments" / deployment / "web-service.sock"


def test_shared_services_reach_the_web_that_runs_their_code(tmp_path, monkeypatch):
    """共享服务没有部署名，找有 Dev 时的 Dev Web，否则 Release Web"""
    from management_portal.hatg.socket_rpc import web_service_socket
    configure_runtime(web_deployment='')
    pair = select_instance(monkeypatch, tmp_path / "pair", dev=True)
    assert web_service_socket() == pair.root / "runtime/deployments/dev/web-service.sock"
    single = select_instance(monkeypatch, tmp_path / "single")
    assert web_service_socket() == single.root / "runtime/deployments/release/web-service.sock"


@pytest.mark.parametrize("deployment", ["dev", "release"])
def test_the_deployment_signing_key_is_regenerated_beside_its_socket(paired, deployment):
    """签名密钥与 socket 同目录；缺失时由服务重新生成，权限仅限所有者"""
    socket_path = paired.deployment_runtime(deployment) / "web-service.sock"
    key_path = rpc_auth.rpc_signing_key_file(socket_path=socket_path)
    assert key_path == paired.root / "runtime/deployments" / deployment / "resource-rpc-signing.key"
    assert not key_path.exists()
    first = rpc_auth.RpcAuthenticator(socket_path).key
    assert len(first) == 32 and stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert rpc_auth.RpcAuthenticator(socket_path).key == first
    key_path.unlink()
    assert rpc_auth.RpcAuthenticator(socket_path).key != first


def test_the_two_deployments_have_separate_operation_locks(paired):
    from scripts import portal_services
    assert portal_services._operation_lock_path("dev") == paired.root / "runtime/deployments/dev/portal-services.lock"
    assert portal_services._operation_lock_path("release") == paired.root / "runtime/deployments/release/portal-services.lock"
    with pytest.raises(ValueError, match="unknown Portal deployment"):
        portal_services._operation_lock_path("explore-1")


def test_restart_requests_name_the_deployment(paired):
    """RestartPortal 与 request-restart 的参数是 deployment，只接受 dev 与 release"""
    from management_common import paired_services as paired_runtime
    (paired.root / "runtime").mkdir(exist_ok=True)
    with patch.object(paired_runtime, "supervisor_environment", return_value={}), \
            patch.object(paired_runtime, "runtime_python", return_value=Path("/python")), \
            patch.object(paired_runtime.instance_services.adapter(), "launch_control_job") as launch:
        result = paired_runtime.request_restart(paired.root, "dev", ["web"])
    command = launch.call_args.args[2]
    assert command[command.index("--deployment") + 1] == "dev" and "--instance" not in command
    assert result["deployment"] == "dev" and "instance" not in result
    with pytest.raises(ValueError, match="Unknown Web deployment"):
        paired_runtime.request_restart(paired.root, "explore-1")
    assert paired_runtime.restart_components("release", ["web"]) == ["web"]
    assert paired_runtime.restart_components("dev", ["web"]) == ["dev-web"]


def test_status_reports_deployments(paired):
    from scripts import tfi_development_runtime as paired_runtime

    def unreachable(*args, **kwargs):
        raise OSError("not running")
    with patch.object(paired_runtime.urllib.request, "urlopen", unreachable):
        result = paired_runtime.status(paired.root)
    assert [row["deployment"] for row in result["deployments"]] == ["release", "dev"]
    assert "instances" not in result and result["ok"] is False


def test_state_reads_use_completed_health_and_instance_probes(paired, monkeypatch):
    from types import SimpleNamespace
    from management_common import paired_services, instance_control_jobs

    jobs = []
    def worker(*, target, args, **options):
        return SimpleNamespace(start=lambda: jobs.append(lambda: target(*args)))
    monkeypatch.setattr("management_common.background_observation.Thread", worker)
    monkeypatch.setattr(paired_services, "configured_root", lambda: paired.root)
    monkeypatch.setattr(paired_services, "status", lambda root, deployment: {"ok": True})
    monkeypatch.setattr(instance_control_jobs, "_controller_result", lambda *args: {"instances": [{"name": "fixture"}]})
    def instances():
        return instance_control_jobs.command("list", current=str(paired.root))
    assert paired_services.deployment_status("dev")["status"] == "loading"
    assert instances()["status"] == "loading"
    assert instances()["status"] == "loading"
    assert len(jobs) == 2
    for run in jobs:
        run()
    assert paired_services.deployment_status("dev") == {"ok": True}
    assert instances() == {"instances": [{"name": "fixture"}]}


def test_instance_operation_reads_the_record_without_waiting_for_its_service(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from management_common import instance_control_jobs as control

    assert control.read_operation(tmp_path) is None
    assert not (tmp_path / "runtime").exists()
    record = {"status": "running", "created_at": 1, "unit": "test"}
    control.control_path(tmp_path).write_text(json.dumps(record))
    jobs = []
    monkeypatch.setattr("management_common.background_observation.Thread",
                        lambda *, target, args, **_: SimpleNamespace(start=lambda: jobs.append(lambda: target(*args))))
    monkeypatch.setattr(control, "job_alive", lambda _: False)
    assert control.read_operation(tmp_path) == record
    jobs.pop()()
    assert control.read_operation(tmp_path)["status"] == "failed"


def test_the_deployment_menu_and_identity_use_deployment_names(paired, monkeypatch):
    """/api/me 与路由偏好接口返回 portal_deployment 与 deployments，不再有 instance 字段"""
    from management_portal.web.http_portal_session import PortalSessionHttp
    monkeypatch.setattr('management_portal.web.http_responses._serve_json', lambda request, status, payload: payload)
    monkeypatch.setattr('management_portal.web.http_instance.deployment', lambda: 'dev')
    monkeypatch.setattr('management_portal.web.http_instance.build_id', lambda: 'b1')
    http = PortalSessionHttp()
    route = http.router_preference(session_request('alice'), None, "alice")
    assert route["effective_deployment"] == route["default_deployment"] == "dev"
    assert [item["id"] for item in route["deployments"]] == ["dev"]
    assert not {"instances", "effective_instance", "default_instance"} & set(route)


def test_the_preference_cookie_is_named_for_the_deployment():
    from management_portal.runtime.portal_deployment_router import DEPLOYMENT_PREFERENCE_COOKIE
    assert DEPLOYMENT_PREFERENCE_COOKIE == "db_portal_deployment"


def test_health_and_setup_status_name_instance_and_deployment(paired, monkeypatch):
    """健康检查报告实例名（站点）和部署名（Dev 或 Release），两者分开"""
    from management_portal.web import http_instance, http_overview
    configure_runtime(web_deployment="dev")
    with patch.dict(os.environ, {}):
        payload = http_overview._portal_health_payload()
    assert payload["deployment"] == "dev" and payload["instance"] == "fixture"
