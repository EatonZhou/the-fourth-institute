"""Telepus binding semantics and permission admission, isolated from real contacts.

:module: platform.core
"""
from types import SimpleNamespace

import pytest

from management_common.operation.errors import OperationError
from management_portal import resources; from management_portal.web import web_isa
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.features.telepus import watchboard as telepus
from tests.support.permission_test_support import permissions  # noqa: F401
from tests.support.telepus_binding_and_failure_notifications_test_support import contacts  # noqa: F401

D = "article_111111111111"
R = "resident_111111111111"
ADMINISTRATION = ("BindTelepusContact", "UnbindTelepusContact")


@pytest.fixture
def runtime(contacts, monkeypatch):
    monkeypatch.setattr(resources, "get_resource_service", lambda: contacts.service)
    return web_isa.build_kernel()


@pytest.fixture
def enabled_runtime(contacts, runtime, permissions):
    permissions.administrator("alice")
    return runtime


def call(runtime, name, actor="alice", key="", **args):
    return runtime.execute(InstructionCall(name, args, idempotency_key=key), InstructionContext(caller=actor, entry="web"))


@pytest.mark.parametrize("name", ["BindTelepusContactForUser", "UnbindTelepusContactForUser"])
def test_old_contact_tool_names_are_not_aliases(enabled_runtime, contacts, name):
    before = contacts.read()
    result = call(enabled_runtime, name, user_id="bob", id_token="123456")
    assert result.error["code"] == "instruction.unknown"
    assert contacts.read() == before


def test_telepus_switch_requires_admin_and_uses_feature_runtime(enabled_runtime, permissions, monkeypatch, tmp_path):
    from management_portal.features.telepus.runtime import TelepusRuntime
    import json
    from tests.support.instance_test_support import select_instance
    instance = select_instance(monkeypatch, tmp_path / 'instance')
    document = instance.document
    document['services']['components'] += ['telepus-portal-refresh', 'telepus-telegram-router', 'telepus-weixin-router']
    (instance.root / 'instance.json').write_text(json.dumps(document))

    observed = []
    status = {"available": True, "enabled": False, "running": False, "complete": False,
              "missing": [], "units": [], "error": ""}
    monkeypatch.setattr(TelepusRuntime, "status", lambda self: status)
    monkeypatch.setattr(TelepusRuntime, "set_enabled", lambda self, enabled: observed.append(enabled) or {**status, "enabled": enabled})
    permissions.users("bob")
    assert call(enabled_runtime, "GetTelepusStatus", "bob").error["code"] == "instruction.not_found"
    assert call(enabled_runtime, "SetTelepusEnabled", "bob", enabled=False).error["code"] == "instruction.forbidden"
    assert not observed
    assert call(enabled_runtime, "GetTelepusStatus").raise_for_error()["status"] == status
    result = call(enabled_runtime, "SetTelepusEnabled", key="telepus-on", enabled=True).raise_for_error()
    assert result["status"]["enabled"] is True and observed == [True]


def test_weixin_instructions_allow_par_authorized_target(enabled_runtime, permissions, monkeypatch):
    from management_portal.features.telepus.weixin_binding import WeixinBinding
    permissions.users('bob')
    observed = []
    monkeypatch.setattr(WeixinBinding, 'start', lambda self, actor: observed.append(actor) or {'status': 'wait'})
    result = call(enabled_runtime, 'StartTelepusWeixinBinding', 'bob').raise_for_error()
    assert result['binding']['status'] == 'wait' and observed == ['bob']
    call(enabled_runtime, 'StartTelepusWeixinBinding', 'bob', user_id='alice').raise_for_error()
    assert call(enabled_runtime, 'StartTelepusWeixinBinding', R).status == 'failed'
    assert observed == ['bob', 'alice']


def test_weixin_public_list_and_par_operations(enabled_runtime, contacts, permissions, monkeypatch):
    from management_portal import permission_system
    from management_portal.features.telepus.weixin_binding import WeixinBinding

    delegated = {'alice'}
    monkeypatch.setattr(permission_system, 'allows',
                        lambda actor, name, args: actor in delegated or actor == args.get('user_id'))
    permissions.users('bob', 'carol')
    contacts.users.append(dict(username='carol', configured=True, status='active'))
    binding = WeixinBinding()
    binding.store.router.init_schema()
    for actor in ('alice', 'bob'):
        binding.store.save_account(actor, dict(ilink_bot_id=f'bot-{actor}', ilink_user_id=f'scanner-{actor}',
            baseurl='https://ilinkai.weixin.qq.com', bot_token=f'private-{actor}'))
    binding.store.update('bob', status='expired', context_token='private-context')
    rows = {row['portal_actor']: row for row in binding.catalog('carol')['users']}
    assert set(rows) == {'alice', 'bob', 'carol'}
    assert rows['alice']['status'] == 'active' and rows['bob']['status'] == 'expired'
    assert not rows['alice']['can_manage'] and not rows['bob']['can_manage']
    assert rows['carol']['can_manage'] and rows['carol']['status'] == 'unbound'
    assert all(set(row) == {'portal_actor', 'status', 'notifications', 'current_actor', 'can_manage', 'service_error'} for row in rows.values())
    assert all(row['can_manage'] for row in binding.catalog('alice')['users'])
    assert not any(row['can_manage'] for row in binding.catalog(R)['users'])

    observed = []
    monkeypatch.setattr(WeixinBinding, 'start', lambda self, actor: observed.append(('start', actor)) or {'status': 'wait'})
    monkeypatch.setattr(WeixinBinding, 'get', lambda self, actor, session='', pin='':
                        observed.append(('get', actor, session, pin)) or {'status': 'wait'})
    monkeypatch.setattr(WeixinBinding, '_stop', lambda *_: None)
    pairs = [
        ('StartTelepusWeixinBinding', 'weixin-start', {}),
        ('GetTelepusWeixinBinding', 'weixin-get', {'session_id': 'session'}),
        ('SubmitTelepusWeixinPin', 'weixin-get', {'session_id': 'session', 'pin': '1234'}),
        ('UnbindTelepusWeixin', 'weixin-unbind', {}),
    ]
    for name, operation, arguments in pairs:
        denied = call(enabled_runtime, name, 'carol', user_id='bob', **arguments)
        assert denied.status == 'failed'
        with pytest.raises(PermissionError, match='PAR'):
            telepus.act(SimpleNamespace(actor='carol'), operation, {'user_id': 'bob', **arguments})
    assert observed == [] and binding.store.account('bob')

    for name, operation, arguments in pairs[:-1]:
        call(enabled_runtime, name, 'alice', user_id='bob', **arguments).raise_for_error()
        telepus.act(SimpleNamespace(actor='alice'), operation, {'user_id': 'bob', **arguments})
    assert observed == [('start', 'bob'), ('start', 'bob'), ('get', 'bob', 'session', ''),
                        ('get', 'bob', 'session', ''), ('get', 'bob', 'session', '1234'),
                        ('get', 'bob', 'session', '1234')]
    delegated.clear()
    assert call(enabled_runtime, 'UnbindTelepusWeixin', 'alice', user_id='bob').status == 'failed'
    with pytest.raises(PermissionError):
        telepus.act(SimpleNamespace(actor='alice'), 'weixin-unbind', {'user_id': 'bob'})
    assert binding.store.account('bob')
    delegated.add('alice')
    telepus.act(SimpleNamespace(actor='alice'), 'weixin-unbind', {'user_id': 'bob'})
    assert not binding.store.account('bob') and binding.store.account('alice')
    call(enabled_runtime, 'UnbindTelepusWeixin', 'alice').raise_for_error()
    assert not binding.store.account('alice')


@pytest.mark.parametrize("name", ADMINISTRATION)
def test_administration_instruction_requires_an_administrator_even_for_own_target(enabled_runtime, contacts, permissions, name):
    """Telepus 管理指令即使操作自己的联系人也要求管理员"""
    contacts.execute("bob", id_token="123456")
    permissions.grant("bob", D, "@admin")
    before = contacts.read()
    denied = call(enabled_runtime, name, "bob", user_id="bob", id_token="123456")
    assert denied.error["code"] == "instruction.forbidden"
    assert contacts.read() == before


def test_admin_can_bind_replace_unbind_and_replay_without_account_creation(enabled_runtime, contacts):
    """管理员可为用户绑定、更换、解绑 Telegram 联系人，重放不重复执行且不建账号"""
    result = call(enabled_runtime, "BindTelepusContact", key="bind-bob", user_id="BOB", id_token="123456").raise_for_error()
    assert result["contact"]["portal_actor"] == "bob"
    saved = contacts.read()
    again = call(enabled_runtime, "BindTelepusContact", key="bind-bob", user_id="BOB", id_token="123456")
    # The Tool declares this contact object replayable.
    assert again.replayed and again.result == {"contact": result["contact"]}
    assert contacts.read() == saved
    changed = call(enabled_runtime, "BindTelepusContact", user_id="bob", id_token="654321", previous_id_token="123456").raise_for_error()
    assert telepus._read_telepus_telegram_user_contacts() == {"654321": changed["contact"]}
    contacts.users[1]["status"] = "disabled"
    removed = call(enabled_runtime, "UnbindTelepusContact", user_id="bob", id_token="654321").raise_for_error()
    assert removed == {"user_id": "bob", "telegram_user_id": "654321", "removed": True}
    assert call(enabled_runtime, "UnbindTelepusContact", user_id="bob", id_token="654321").raise_for_error()["removed"] is False
    assert [u["username"] for u in contacts.users] == ["alice", "bob"]


@pytest.mark.parametrize("username,status", [("missing", None), ("bob", "disabled"), ("bob", "deleted")])
def test_bind_never_creates_or_reactivates_target(enabled_runtime, contacts, username, status):
    """目标用户不存在、已停用或已删除时 BindTelepusContact 拒绝绑定"""
    if status:
        contacts.users[1]["status"] = status
    result = call(enabled_runtime, "BindTelepusContact", user_id=username, id_token="123456")
    assert result.error["code"] == "instruction.invalid_arguments"
    assert contacts.read() == {}
    assert [u["username"] for u in contacts.users] == ["alice", "bob"]


def test_admin_binding_cannot_silently_overwrite_other_user_or_stale_binding(enabled_runtime, contacts):
    """管理员绑定不能覆盖他人的 Telegram 联系人或过期的原绑定，失败时联系人不变"""
    contacts.execute("alice", id_token="123456")
    contacts.execute("bob", id_token="654321")
    before = contacts.read()
    attempts = [
        ("BindTelepusContact", dict(user_id="bob", id_token="777777", previous_id_token="123456")),
        ("BindTelepusContact", dict(user_id="bob", id_token="123456", previous_id_token="654321")),
        ("BindTelepusContact", dict(user_id="bob", id_token="777777", previous_id_token="999999")),
        ("BindTelepusContact", dict(user_id="bob", id_token="777777")),
        ("UnbindTelepusContact", dict(user_id="bob", id_token="123456")),
    ]
    for name, args in attempts:
        result = call(enabled_runtime, name, **args)
        assert result.error
        assert contacts.read() == before


def test_revoking_admin_takes_effect_before_next_contact_mutation(enabled_runtime, contacts, permissions):
    """撤销管理员后，下一次联系人修改立即被拒绝"""
    permissions.administrator("bob")
    call(enabled_runtime, "BindTelepusContact", "bob", user_id="alice", id_token="123456").raise_for_error()
    permissions.administrator("bob", False)
    denied = call(enabled_runtime, "UnbindTelepusContact", "bob", user_id="alice", id_token="123456")
    assert denied.error["code"] == "instruction.forbidden"
    assert "123456" in telepus._read_telepus_telegram_user_contacts()


def test_self_delete_uses_authenticated_user_and_checks_binding_owner(contacts):
    """用户自行解绑只能删除本人的联系人，不能指定他人，Resident 不能操作"""
    contacts.execute("bob", id_token="123456")
    before = contacts.read()
    with pytest.raises(OperationError) as conflict:
        telepus.act(SimpleNamespace(actor="alice"), "delete", {"id_token": "123456"})
    assert conflict.value.code == "telepus.binding_conflict" and conflict.value.http_status == 409
    with pytest.raises(ValueError, match="Unsupported"):
        telepus.act(SimpleNamespace(actor="alice"), "delete", {"id_token": "123456", "username": "bob"})
    with pytest.raises(ValueError, match="User"):
        telepus.act(SimpleNamespace(actor=R), "delete", {"id_token": "123456"})
    assert contacts.read() == before
    assert telepus.act(SimpleNamespace(actor="bob"), "delete", {"id_token": "123456"})["removed"]


def test_stale_delete_cannot_remove_a_reassigned_telegram_id(contacts):
    """Telegram ID 已转给他人后，原用户的过期解绑请求被拒绝"""
    contacts.execute("alice", id_token="123456")
    telepus.unbind_contact("alice", "123456")
    contacts.execute("bob", id_token="123456")
    with pytest.raises(OperationError, match="原联系人"):
        telepus.unbind_contact("alice", "123456")
    assert telepus._read_telepus_telegram_user_contacts()["123456"]["portal_actor"] == "bob"


def test_site_secret_never_read_for_unauthorized_browser(monkeypatch):
    from management_portal.features.telepus import http
    request = SimpleNamespace(headers={'X-Telepus': '1'})
    monkeypatch.setattr(http.http_auth, '_get_session_username', lambda req: 'bob')
    monkeypatch.setattr(http.permission_system, 'allows', lambda actor, name, args: False)
    monkeypatch.setattr(http.http_request_body, '_read_bounded_json_object', lambda *a, **k: pytest.fail('read body'))
    monkeypatch.setattr(http.http_responses, '_serve_json', lambda request, code, payload: code)
    for caller in ('bob', 'alice', R):
        assert http.endpoint(http.manage)(request, None, caller) == 403
    request.headers['Sec-Fetch-Site'] = 'cross-site'
    assert http.endpoint(http.personal)(request, None, 'bob') == 403
