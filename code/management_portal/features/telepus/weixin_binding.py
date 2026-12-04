"""User-owned QR binding and administrator management, shared by Web ISA and Watchboard."""
from __future__ import annotations

import base64
import io
import re
import secrets

from .router_store import RouterStore
from .weixin_client import API, WeixinClient, WeixinError, trusted_url
from .weixin_store import WeixinStore


class WeixinBinding:
    def __init__(self, store=None, client_factory=WeixinClient, runtime=None):
        self.store = WeixinStore(store or RouterStore())
        self.client_factory = client_factory
        self._runtime = runtime

    @property
    def runtime(self):
        if self._runtime is None:
            from .runtime import TelepusRuntime
            self._runtime = TelepusRuntime()
        return self._runtime

    def service_error(self):
        from .runtime import WEIXIN_COMPONENTS
        state = self.runtime.status(WEIXIN_COMPONENTS)
        return '' if state['complete'] else '微信账号已绑定，但消息服务未就绪。请管理员在服务管理中启用 Telepus；无需重新扫码。'

    def account_view(self, account):
        result = self.public(account)
        if account and account['status'] == 'active':
            error = self.service_error()
            if error:
                result['service_error'] = error
        return result

    @staticmethod
    def user(actor):
        from management_common.principal.principal_core import actor_principal
        from management_portal.features.telepus.watchboard import _contact_user
        principal = actor_principal(actor)
        if principal.kind != 'user':
            raise ValueError('微信绑定需要认证 User 身份')
        return _contact_user(principal.id)

    @staticmethod
    def public(account):
        return {'status': account['status'], 'last_error': account['last_error']} if account else {'status': 'unbound'}

    @staticmethod
    def can_manage(actor, target):
        from management_common.actor_identity import same_actor
        from management_common.principal.principal_core import actor_principal
        from management_portal import permission_system

        return actor_principal(actor).kind == 'user' and (
            same_actor(actor, target) or permission_system.user_category(actor) == 'portal_admin')

    def target(self, caller, user_id='', *, require_active=True):
        from management_common.actor_identity import canonical_actor_id
        from management_portal.features.telepus.watchboard import _contact_user

        actor = self.user(caller)
        target = canonical_actor_id(user_id or actor)
        if not self.can_manage(actor, target):
            raise PermissionError('只有本人或 Portal 管理员可以操作微信绑定')
        return _contact_user(target, require_active=require_active)

    def catalog(self, caller):
        from management_common.actor_identity import canonical_actor_id, same_actor
        from management_common.principal.principal_core import actor_principal

        actor = canonical_actor_id(caller)
        from .notifications import Notifications
        notifications = Notifications(self.store.router)
        users = self.store.public_accounts()
        service_error = self.service_error() if any(u['status'] == 'active' for u in users) else ''
        if actor_principal(actor).kind == 'user' and not any(same_actor(actor, u['portal_actor']) for u in users):
            users.append({'portal_actor': actor, 'status': 'unbound'})
        return {'current_user': actor, 'users': [
            {**user, 'service_error': service_error if user['status'] == 'active' else '',
             'notifications': notifications.settings_view(user['portal_actor']),
             'current_actor': same_actor(actor, user['portal_actor']),
             'can_manage': self.can_manage(actor, user['portal_actor'])}
            for user in sorted(users, key=lambda u: u['portal_actor'].casefold())]}

    def _new_code(self, actor, session, attempt):
        result = self.client_factory().request('get_bot_qrcode', {'local_token_list': []}, query={'bot_type': 3}, auth=False, timeout=5)
        data = {'qrcode': result['qrcode'], 'content': result['qrcode_img_content'],
                'attempt': attempt, 'baseurl': API, 'status': 'wait'}
        self.store.save_binding(actor, session, data)
        return self._view(session, data)

    @staticmethod
    def _view(session, data):
        import qrcode
        import qrcode.image.svg
        buffer = io.BytesIO()
        qrcode.make(data['content'], image_factory=qrcode.image.svg.SvgPathImage).save(buffer)
        return {'session_id': session, 'status': data['status'], 'attempt': data['attempt'],
                'qr_image': 'data:image/svg+xml;base64,' + base64.b64encode(buffer.getvalue()).decode()}

    def start(self, actor):
        # Do not offer a QR code when the local receiver cannot be started.
        # A WeChat-only installation does not need Telegram credentials/services.
        self.runtime.ensure_weixin()
        with self.store.lock(actor):
            account = self.store.account(actor)
            if account and account['status'] == 'active':
                return self.account_view(account)
            return self._new_code(actor, secrets.token_hex(16), 1)

    def _poll_status(self, data, pin):
        query = {'qrcode': data['qrcode']}
        if pin:
            if not re.fullmatch(r'[0-9]{1,12}', pin):
                raise ValueError('请输入手机上显示的数字')
            query['verify_code'] = pin
        try:
            return self.client_factory().request(
                'get_qrcode_status', query=query, auth=False, base=data['baseurl'], timeout=5)
        except WeixinError as exc:
            if exc.code != 'network':
                raise
            return None

    def get(self, actor, session='', pin=''):
        with self.store.lock(actor):
            requested = self.store.binding(actor, session) if session else None
            if requested is None:
                account = self.store.account(actor)
        if requested is None:
            return self.account_view(account) if account or not session else {'status': 'expired'}

        result = self._poll_status(requested, pin)
        with self.store.lock(actor):
            data = self.store.binding(actor, session)
            if data is None:
                account = self.store.account(actor)
                return self.account_view(account) if account else {'status': 'expired'}
            if data != requested:
                # A newer observation wins. A confirmation still applies to the
                # same live QR, even if another poll observed an intermediate state.
                if not result or result.get('status') != 'confirmed' or any(
                    data[key] != requested[key] for key in ('qrcode', 'attempt', 'baseurl')
                ):
                    return self._view(session, data)
            if result is None:
                return {**self._view(session, data), 'retryable': True}
            status = str(result.get('status') or 'wait')
            data['status'] = status
            if status in {'expired', 'verify_code_blocked'}:
                if data['attempt'] >= 3:
                    self.store.delete_binding(actor)
                    return {'status': 'expired'}
                return self._new_code(actor, session, data['attempt'] + 1)
            if status == 'scaned_but_redirect':
                data['baseurl'] = trusted_url('https://' + result['redirect_host'])
            if status == 'confirmed':
                if not all(result.get(k) for k in ('bot_token', 'ilink_bot_id', 'ilink_user_id', 'baseurl')):
                    raise WeixinError('incomplete_binding', 'get_qrcode_status')
                result['baseurl'] = trusted_url(result['baseurl'])
                previous = self.store.account(actor)
                if previous:
                    self._stop(previous)
                    if previous['ilink_bot_id'] != result['ilink_bot_id']:
                        # Preserve pending work across replacement; identity remains this User.
                        self._move_chat(previous['ilink_bot_id'], result['ilink_bot_id'])
                self.store.save_account(actor, result)
                self.store.delete_binding(actor)
                # The remote binding is committed even if local startup fails.
                # Preserve it and report readiness separately; retry needs no QR.
                from management_common.operation.errors import OperationError
                try:
                    self.runtime.ensure_weixin()
                except OperationError:
                    return {'status': 'active', 'service_error':
                            '微信账号已绑定，但消息服务启动失败。请管理员在服务管理中重试启用 Telepus；无需重新扫码。'}
                return {'status': 'active'}
            if status == 'binded_redirect':
                self.store.delete_binding(actor)
                return self.account_view(self.store.account(actor))
            self.store.save_binding(actor, session, data)
            return self._view(session, data)

    def _move_chat(self, old, new):
        from .weixin_store import chat_key
        with self.store.router.connect() as c:
            for table in ('chat_state', 'inputs', 'delivered_messages', 'message_links', 'question_sessions',
                          'callback_tokens', 'attachment_deliveries', 'weixin_messages'):
                c.execute(f'UPDATE {table} SET chat_id=? WHERE chat_id=?', (chat_key(new), chat_key(old)))
            from . import outbound_tasks as outbound
            c.execute(f"UPDATE {outbound.table()} SET order_key=?,updated_at=clock_timestamp() "
                      f"WHERE kind=? AND order_key=? AND (state IN {outbound.OPEN} OR "
                      "(jsonb_exists(result_ref,'next_part') AND NOT jsonb_exists(progress,'more_claimed')))",
                      (chat_key(new), outbound.WEIXIN, chat_key(old)))
            for prefix in ('weixin-control:', 'weixin-counter:'):
                old_prefix = prefix + chat_key(old) + ':'
                for row in c.execute('SELECT key,value FROM meta WHERE starts_with(key, ?)', (old_prefix,)).fetchall():
                    key = prefix + chat_key(new) + ':' + row['key'][len(old_prefix):]
                    c.execute('INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                              (key, row['value']))

    def _stop(self, account):
        try:
            self.client_factory(account).request('msg/notifystop', timeout=5)
        except WeixinError:
            pass  # Remote expiry/outage must not prevent revoking local access.

    def unbind(self, actor):
        with self.store.lock(actor):
            from .notifications import Notifications
            Notifications(self.store.router).clear(actor)
            account = self.store.account(actor)
            if account:
                self._stop(account)
            with self.store.router.connect() as c:
                c.execute('DELETE FROM weixin_accounts WHERE portal_actor=?', (actor,))
            self.store.delete_binding(actor)
        return {'status': 'unbound'}
