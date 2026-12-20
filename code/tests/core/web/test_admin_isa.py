"""Administrative operations at the browser/ISA boundary.

:module: platform.core
"""
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.web import admin_isa, asgi, http_auth, web_accounts, web_isa
from tests.support.instance_test_support import write_instance


PATH = "/api/instructions/execute"


class Browser:
    def __init__(self, client):
        self.client = client

    def __call__(self, name, args=None, *, session="admin", origin="http://testserver",
                 bearer=None, key=None):
        headers = {"Origin": origin}
        if session:
            headers["Cookie"] = f"{http_auth._SESSION_COOKIE}={session}-session"
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        payload = {"instruction": name, "arguments": args or {}}
        if key:
            payload["idempotency_key"] = key
        return self.client.post(PATH, json=payload, headers=headers)


@pytest.fixture
def portal(tmp_path, monkeypatch):
    from management_portal.hatg import routing

    root = write_instance(tmp_path / "instance")
    (root / "secrets/host").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PORTAL_INSTANCE_ROOT", str(root))
    for key in admin_isa.network.PROXY_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(web_accounts._PORTAL_ACCESS, "user",
                        lambda actor: {"category": "portal_admin" if actor == "admin" else "member"})
    def authorize(declaration, arguments, context, **kwargs):
        if context.caller != "admin" and not admin_isa.permission_system.allows(context.caller, declaration.name, arguments):
            raise admin_isa.InstructionError("instruction.forbidden", "PAR denied")
    monkeypatch.setattr(admin_isa.permission_system, "allows", lambda *args: False)
    monkeypatch.setattr(admin_isa.permission_system, "authorize_instruction", authorize)
    kernel = web_isa.build_kernel()
    monkeypatch.setattr(routing, "kernel_for", lambda owner: kernel if owner == "web" else None)
    app = Starlette(routes=[Route(PATH, asgi.instruction_execute, methods=["POST"])])
    app.state.resolve_browser_session = {"admin-session": "admin", "member-session": "member"}.get
    with TestClient(app) as client:
        yield Browser(client), kernel, root


def output(response):
    assert response.status_code == 200, response.text
    return response.json()["result"]["administration"]


def test_transport_and_network_compare_and_swap(portal, monkeypatch):
    browser, kernel, root = portal
    monkeypatch.setattr(web_accounts._USER_ENROLLMENT, "authenticate", lambda _: "admin")
    monkeypatch.setattr(web_accounts, "_portal_user_allowed", lambda _: True)
    proxy_path = admin_isa.network.config_path()
    assert proxy_path.is_relative_to(root)
    initial = output(browser("GetPortalNetworkSettings"))
    proxy = dict(http="http://fixture:secret@proxy.invalid:3128", https="", all="", no_proxy="")
    args = {"proxy": proxy, "expected_revision": initial["revision"]}
    operation = "UpdatePortalNetworkProxy"
    assert browser(operation, args, session=None, bearer="dbu_fixture").status_code == 403
    assert browser(operation, args, session="member").status_code == 403
    assert browser(operation, args, session=None).status_code == 401
    assert browser(operation, args, origin="http://foreign.invalid").status_code == 403
    forged = kernel.execute(InstructionCall(operation, args), InstructionContext("admin", "web"))
    assert forged.error["code"] == "instruction.forbidden"
    from management_portal.hatg import page_admission
    read = InstructionCall("GetPortalNetworkSettings", {})
    admission = page_admission.PageAdmission(read, "admin", "web", "session")
    with page_admission.bind(admission):
        unrelated = kernel.execute(InstructionCall(operation, args), InstructionContext("admin", "web"))
    assert unrelated.error["code"] == "instruction.forbidden"
    assert browser(operation, {**args, "actor": "admin"}).status_code == 400
    assert not proxy_path.exists()
    saved = browser(operation, args, key="proxy-once")
    assert output(saved)["proxy"] == proxy
    receipt = kernel.store.get(saved.json()["instruction_id"])
    assert "secret" not in repr(receipt)
    replay = browser(operation, args, key="proxy-once")
    assert replay.json()["replayed"]
    assert "secret" not in replay.text
    assert browser(operation, args).status_code == 409
    bad = browser(operation, {"proxy": {**proxy, "http": "invalid-secret"},
                              "expected_revision": output(saved)["revision"]})
    assert bad.status_code == 400 and "invalid-secret" not in bad.text
    reset = output(browser(operation, {"proxy": None, "expected_revision": output(saved)["revision"]}))
    assert reset["proxy_source"] == "environment"


def test_instance_and_area_calls_use_the_existing_job_owner(portal, monkeypatch):
    browser, _, root = portal
    calls = []
    job = {"operation": {"status": "queued", "id": "job-1"}}

    def command(action, **arguments):
        calls.append((action, arguments))
        return {"instances": []} if action == "list" else job

    def move(name, area, target):
        calls.append(("move", {"name": name, "area": area, "target": target}))
        return job

    monkeypatch.setattr(admin_isa.instance_control_jobs, "command", command)
    monkeypatch.setattr(admin_isa.instance_control_jobs, "submit_area_move", move)
    monkeypatch.setattr(admin_isa.instance_control_jobs, "read_operation", lambda path: {"root": str(path)})
    assert output(browser("ListPortalInstances")) == {"instances": []}
    for _ in range(2):
        assert output(browser("SubmitPortalInstanceAction", {"name": "test", "action": "start"})) == job
    assert browser("SubmitPortalInstanceAction", {"name": "test", "action": "restart"}).status_code == 400
    assert output(browser("GetPortalDataDirectories"))
    name = next(iter(admin_isa.manifest.AREAS))
    assert output(browser("MeasurePortalDataDirectory", {"name": name}))["name"] == name
    assert browser("MeasurePortalDataDirectory", {"name": str(root)}).status_code == 400
    target = str(root.parent / "moved-area")
    assert output(browser("SubmitPortalDataAreaMove", {"area": name, "target": target})) == job
    assert output(browser("GetPortalInstanceOperation")) == {"operation": {"root": str(root)}}
    assert calls == [("list", {"current": str(root)}),
                     ("start", {"name": "test"}), ("start", {"name": "test"}),
                     ("move", {"name": admin_isa.manifest.load().name, "area": name, "target": target})]


def test_switches_use_the_installation_contributions_and_actor(portal, monkeypatch):
    browser, _, _ = portal
    owners = {"web.wall_scheduling_status": lambda: {"enabled": True}}
    monkeypatch.setattr(admin_isa, "contribution", owners.get)
    switch = admin_isa.portal_feature_switches
    monkeypatch.setattr(switch, "status", lambda name, actor: {"name": name, "actor": actor})
    monkeypatch.setattr(switch, "set_enabled", lambda name, enabled, actor: {"name": name, "enabled": enabled, "actor": actor})
    assert output(browser("GetPortalWallScheduling")) == {"enabled": True}
    assert "SetPortalWallScheduling" not in admin_isa.HANDLERS
    owners.clear()
    assert browser("GetPortalWallScheduling").status_code == 404
    assert output(browser("GetPortalFeatureSwitch", {"name": "pulse"})) == {"name": "pulse", "actor": "admin"}
    assert output(browser("SetPortalFeatureSwitch", {"name": "pulse", "enabled": False})) == {
        "name": "pulse", "enabled": False, "actor": "admin",
    }


def test_existing_grants_and_fixed_binding(portal, monkeypatch):
    browser, _, root = portal
    permission = admin_isa.permission_system
    grants = set()
    monkeypatch.setattr(permission, "allows", lambda actor, name, arguments: (actor, name) in grants)
    monkeypatch.setattr(permission, "allows_roles", lambda actor, roles: (actor, *roles[0]) in grants)
    monkeypatch.setattr(web_accounts, "_admin_access_payload",
                        lambda actor: {"users": [], "audit": [], "password_reset": {"email_configured": False}})
    assert output(browser("GetPortalAccessControl"))["audit"] == []
    assert browser("GetPortalAccessControl", session="member").status_code == 403
    assert browser("BrowseProviderAccountDirectories", {"path": str(root)}, session="member").status_code == 403
    assert browser("GetKnowledgeTagsBinding", session="member").status_code == 403
    grants.add(("member", "GetPortalAccessControl"))
    assert output(browser("GetPortalAccessControl", session="member"))["audit"] == []
    assert browser("GetPortalNetworkSettings", session="member").status_code == 403
    assert browser("BrowseProviderAccountDirectories", {"path": str(root)}, session="member").status_code == 403
    grants.update({("member", "DiscoverProviderAccountDirectories"), ("member", "BrowseProviderAccountDirectories"),
                   ("member", "GetKnowledgeTagsBinding")})
    from management_portal.web import http_account_directories
    monkeypatch.setattr(http_account_directories, "discover", lambda provider: {"provider": provider})
    assert output(browser("DiscoverProviderAccountDirectories", {"provider": "codex"}, session="member")) == {
        "provider": "codex",
    }
    (root / "fixture-directory").mkdir()
    result = output(browser("BrowseProviderAccountDirectories", {"path": str(root)}, session="member"))
    assert "fixture-directory" in repr(result)
    assert browser("BrowseProviderAccountDirectories", {"path": str(root / "missing")}, session="member").status_code == 404
    assert output(browser("GetKnowledgeTagsBinding", session="member")) == {
        "resource_id": admin_isa.KNOWLEDGE_TAGS_ID, "can_update": False,
    }
