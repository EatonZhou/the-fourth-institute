"""Weixin transport, per-user sequencing and durable budget-aware delivery."""
from __future__ import annotations
from management_common.tasks.kinds import declaration
from management_common.tasks.schema import wake_scanner

import logging

import hashlib
import secrets
import sys
import time
from pathlib import Path

from management_common.tasks.attempts import current_attempt
from management_common.tasks import runtime as business_tasks_runtime
from . import outbound_tasks as outbound
from management_common.portal.paths import path as portal_path
from .router_core import RouterCore
from .router_store import now_iso
from .configuration import setting
from .weixin_client import WeixinClient, WeixinError
from .weixin_format import WeixinPresentation, segment_text, split_text
from .weixin_http import repeated_stalled_upload
from .weixin_store import WeixinStore, chat_key


LOGGER = logging.getLogger(__name__)
UPLOAD_RETRY_DELAYS = (2, 4)



def failure_label(error):
    """What the binding status shows for a failure, named by where it happened; never a message text."""
    if isinstance(error, WeixinError):
        if error.code == -14:
            return '微信绑定已失效（iLink -14），请重新扫码绑定'
        return f'微信接口失败（iLink {error.code}）'
    code = getattr(error, 'code', '')
    if isinstance(code, str) and code.startswith('instruction.'):
        instruction = getattr(error, 'telepus_instruction', '')
        name = instruction + ' ' if isinstance(instruction, str) and instruction.isalnum() else ''
        return f'Portal {name}调用失败（{code}）'
    if isinstance(error, OSError):
        return '网络连接失败'
    return f'处理失败（{type(error).__name__}）'

class WeixinAdapter:
    def __init__(self, router=None, *, client_factory=WeixinClient):
        self.router = router or RouterCore(presentation=WeixinPresentation())
        self.router.presentation = WeixinPresentation()
        self.router.portal.channel = 'weixin'
        self.store = WeixinStore(self.router.store)
        from .notifications import Notifications
        self.notifications = Notifications(self.router.store, self.router.portal)
        self._client_factory = client_factory
        self.budget = max(2, int(setting('weixin_send_budget', 8)))
        from .weixin_quote import QuoteRecord
        self.quotes = QuoteRecord(self.router.store)

    def client_factory(self, account):
        """iLink client whose sends record message times for later quotes."""
        from .weixin_quote import TimedClient
        return TimedClient(self._client_factory(account), self.quotes, self.store, chat_key(account['ilink_bot_id']))

    def _failure(self, actor, error):
        code = error.code if isinstance(error, WeixinError) else None
        fields = {'last_error': failure_label(error)}
        if code == -14:
            fields['status'] = 'expired'
            self.notifications.clear(actor)
        self.store.update(actor, **fields)

    def poll_once(self, actor):
        account = self.store.account(actor)
        if not account or account['status'] != 'active':
            return
        try:
            result = self.client_factory(account).request('getupdates', {'get_updates_buf': account['get_updates_buf']})
            cursor = str(result.get('get_updates_buf') or account['get_updates_buf'])
            if not result.get('msgs'):
                self.store.finish_empty_poll(account, cursor)
                return
            with self.store.lock(actor):
                current = self.store.account(actor)
                if not current or current['bot_token'] != account['bot_token'] or current['status'] != 'active':
                    return
                for message in result.get('msgs') or []:
                    self._receive(current, message)
                # A successful poll means the binding works again; an earlier error is stale.
                cleared = {'last_error': ''} if (self.store.account(actor) or {}).get('last_error') else {}
                self.store.update(actor, get_updates_buf=cursor, **cleared)
        except Exception as exc:
            # Neither HTTP URLs nor raw responses enter logs/status.
            with self.store.lock(actor):
                current = self.store.account(actor)
                if current and current['bot_token'] == account['bot_token']:
                    self._failure(actor, exc)
            raise

    def _receive(self, account, message):
        actor = account['portal_actor']
        if message.get('from_user_id') != account['ilink_user_id'] or message.get('message_type') != 1:
            return
        external_id = message.get('message_id')
        if not external_id:
            return
        chat = chat_key(account['ilink_bot_id'])
        local_id = self.store.local_id(chat, external_id)
        with self.router.store.connect() as c:
            if c.execute('SELECT 1 FROM processed_updates WHERE update_id=?', (-local_id,)).fetchone():
                return
        started = time.time()
        self.router.store.upsert_chat_state(chat, telegram_user_id=account['ilink_user_id'], portal_actor=actor, chat_type='private')
        self.store.update(actor, context_token=str(message.get('context_token') or account['context_token']), context_at=now_iso())
        self.store.budget(chat, reset=True)
        self.store.wake(chat)
        self.router.waiting.received(chat, f'message:{local_id}')
        from .weixin_quote import message_text
        # Quotes may identify this message only by its time, and carry no text.
        self.quotes.remember(chat, local_id, message_text(message.get('item_list')), at_ms=message.get('create_time_ms'))
        from .mention_reply import reply
        match = next((found for item in message.get('item_list') or []
                      if (quote := item.get('ref_msg')) and (found := self._quoted_reminder(chat, actor, quote, local_id))), None)
        if match:
            if match['category'] == 'question':
                from .question_answer import reply as answer
                carry = {}
                text = answer(self, account, message, match, carry=carry)
                if carry.get('text'):
                    # Quoting the rejected text itself also brings its question along.
                    self.quotes.remember(chat, local_id, message_text(message.get('item_list')), carry['text'])
                self._private_receipt(actor, message['message_id'], text, carried=carry.get('text'))
                self.store.processed(local_id)
            else:
                self.respond(actor, {'messages': [{'text': reply(self, account, message, match)}]}, received_id=local_id)
            return
        text, reference, quote_block = self._content(account, message)
        local = text.strip().split(' ', 1)[0] in {'/help', '/start', '/where', '/home', '/notify'}
        if quote_block and text.strip() and not text.strip().startswith('/'):
            # An unmatched quote reaches the recipient as text; commands stay commands.
            text = quote_block + '\n\n' + text
        else:
            quote_block = ''
        dispatch_started = time.time()
        send_started = dispatch_started
        if text.strip() == '/more':
            with self.router.store.transaction():
                self.store.continue_next(chat)
                self.store.processed(local_id)
            self.flush(actor)
        elif text:
            response = self.router.dispatch_message(chat_id=chat, telegram_user_id=account['ilink_user_id'], portal_actor=actor,
                text=text, telegram_message_id=local_id, reply_to_telegram_message_id=reference,
                quote_text=bool(quote_block))
            send_started = time.time()
            self.respond(actor, response, received_id=local_id)
        else:
            send_started = time.time()
            self.store.processed(local_id)
        # Timing only, no content: how long Weixin held the message before getupdates
        # returned it, and how long Telepus took to handle it and send the replies.
        created = message.get('create_time_ms')
        waited = f'{started * 1000 - float(created):.0f}' if isinstance(created, (int, float)) and created else '?'
        print(f'Telepus weixin message actor={actor} weixin_wait_ms={waited} handle_ms={(time.time() - started) * 1000:.0f}'
              f' dispatch_ms={(send_started - dispatch_started) * 1000:.0f} send_ms={(time.time() - send_started) * 1000:.0f}',
              file=sys.stderr, flush=True)
        if not local:
            self.typing(actor)

    def _quoted_reminder(self, chat, actor, quote, current):
        """A sent reminder the quote refers to, by ID or excerpt, else by message time."""
        from .weixin_quote import quote_id, quote_time
        found = self.notifications.quoted(actor, quote)
        if found or quote_id(quote):
            return found
        hit = self.quotes.by_time(chat, quote_time(quote), exclude=current)
        external = self.store.external_id(chat, hit[0]) if hit else ''
        return self.notifications.quoted(actor, {'svr_id': external}) if external else None

    def _private_receipt(self, actor, incoming_id, text, carried=None):
        """Answer/option text must never enter the durable outbound queue.

        ``carried`` is what quoting this receipt hands on (the question and the
        user's text after a format failure); it is kept in memory only.
        """
        from .weixin_format import format_text
        account = self.store.account(actor)
        chat = chat_key(account['ilink_bot_id'])
        # A received message has just reset the budget and supplied its context.
        # Long format-error options can be read in Portal; keep one receipt.
        visible = format_text(text)
        if len(visible) > 3700:
            visible = visible[:3700] + '\n内容较长，请回 Portal 查看完整选项。'
        try:
            result = self.client_factory(account).send([{'type': 1, 'text_item': {'text': visible}}],
                account['context_token'], client_id=f'telepus-answer-receipt-{incoming_id}')
        except WeixinError as exc:
            raise WeixinError(exc.code, 'answer_receipt') from None
        except Exception:
            # HTTP exceptions may include the request body; never propagate it.
            raise RuntimeError('Weixin answer receipt unavailable') from None
        self.store.budget(chat, spent=True)
        server_id = (result or {}).get('message_id')
        if server_id:
            self.quotes.remember(chat, self.store.local_id(chat, server_id), visible, carried)

    def _content(self, account, message):
        """Return (text, quoted local id, quote block for an unmatched quote)."""
        from .weixin_quote import UNREADABLE, block, quote_excerpt, quote_id, quote_shape, quote_time
        text, reference, quote_block = [], 0, ''
        chat = chat_key(account['ilink_bot_id'])
        current = self.store.local_id(chat, message['message_id']) if message.get('message_id') else 0
        for index, item in enumerate(message.get('item_list') or []):
            quote = item.get('ref_msg') or {}
            if quote:
                external_id = quote_id(quote)
                reference = self.store.local_id(chat, external_id) if external_id else 0
                linked = self.router.store.linked_message(chat, reference)
                matched_by = 'id' if linked else 'none'
                excerpt = quote_excerpt(quote)
                if not linked:
                    linked = self.router.store.linked_message_by_text(chat, excerpt)
                    if linked:
                        reference = linked['telegram_message_id']
                        matched_by = 'text'
                carried = self.quotes.find(chat, reference, excerpt) if not linked else ''
                at, delta, time_source = quote_time(quote), None, ''
                if not linked and not carried and at:
                    # Some clients identify the quoted message only by its time.
                    hit = self.quotes.by_time(chat, at, exclude=current)
                    if hit:
                        reference, delta, time_source = hit
                        matched_by = 'time'
                        linked = self.router.store.linked_message(chat, reference)
                        carried = '' if linked else self.quotes.find(chat, reference)
                if not linked:
                    # Messages Telepus handled itself have no Portal counterpart;
                    # hand the quoted text on rather than dropping it.
                    source = 'record' if carried else 'quote' if excerpt else 'none'
                    quote_block = block(carried or excerpt or UNREADABLE)
                self.router.store.append_audit('quote_received', chat_id=chat, portal_actor=account['portal_actor'],
                    payload={'has_id': bool(external_id), 'id_valid': bool(external_id), 'matched_by': matched_by,
                             **({'time_delta_ms': delta, 'time_source': time_source} if delta is not None else {}),
                             **({'quote_time_ms': at} if at else {}),
                             **({} if linked else {'text_source': source}), 'shape': quote_shape(quote, excerpt)})
            kind = item.get('type')
            if kind == 1:
                text.append(str((item.get('text_item') or {}).get('text') or ''))
            elif kind == 3:
                transcript = (item.get('voice_item') or {}).get('text')
                if transcript:
                    text.append(str(transcript))
                else:
                    self.store.enqueue(chat, {'text': '没能识别这条语音'}, task_id=f'voice-{current}-{index}')
                    self.flush(account['portal_actor'])
            elif kind in (2, 4, 5):
                media = item.get({2: 'image_item', 4: 'file_item', 5: 'video_item'}[kind]) or {}
                try:
                    raw = self.client_factory(account).download(media)
                    suffix = Path(str(media.get('file_name') or '')).suffix[:16] or ('.jpg' if kind == 2 else '.mp4' if kind == 5 else '.bin')
                    root = portal_path('uploads') / 'resident_chat_images' / 'weixin'
                    root.mkdir(parents=True, exist_ok=True)
                    path = root / (secrets.token_hex(16) + suffix)
                    path.write_bytes(raw)
                    text.append(f"[{'image' if kind == 2 else 'file'}: {path}]")
                except Exception as exc:
                    LOGGER.warning("Weixin attachment download unavailable (%s)", type(exc).__name__)
                    text.append('[附件下载失败]')
        return '\n\n'.join(text), reference, quote_block

    def _render_controls(self, chat, item):
        item = dict(item)
        text = item.get('text') or ''
        attachments, controls = [], []
        for row in (item.pop('reply_markup', None) or {}).get('inline_keyboard') or []:
            for button in row:
                callback = button.get('callback_data') or ''
                payload = self.router.store.get_callback_payload(chat, callback[3:]) if callback.startswith('cb:') else {}
                kind = (payload or {}).get('kind')
                command = '/file' if callback.startswith('att:') else '/full' if kind == 'expand' else '/earlier' if kind == 'history_more' else '/action'
                counter_key = 'weixin-counter:' + chat + ':' + command
                number = int(self.router.store.get_meta(counter_key, '0')) + 1
                self.router.store.set_meta(counter_key, str(number))
                argument = '' if command == '/earlier' else str(number)
                self.router.store.set_meta('weixin-control:' + chat + ':' + command + ':' + argument, callback)
                retry_command = f"{command}{' ' + argument if argument else ''}"
                label = '重新发送 ' + button['text'] if command == '/file' else button['text']
                controls.append(f"- {retry_command}　{label}")
                if command == '/file':
                    state = self.router.store.get_chat_state(chat)
                    delivery = self.router.store.get_attachment_delivery(chat_id=chat, telegram_user_id=state['telegram_user_id'],
                        portal_actor=state['portal_actor'], token=callback[4:])
                    if delivery:
                        attachments.append({'attachment_token': callback[4:], 'retry_command': retry_command})
        if controls:
            # The button replacements form one list after the text, apart from it.
            item['controls'] = '\n\n' + '\n'.join(controls)
            text = text.rstrip() + item['controls']
        item['text'] = text
        return item, attachments

    def respond(self, actor, response, *, received_id=None):
        account = self.store.account(actor)
        if not account:
            return
        chat = chat_key(account['ilink_bot_id'])
        items = list(response.get('messages') or [])
        if response.get('edit'):
            items.append(response['edit'])  # Weixin has no edit operation.
        if response.get('attachment_delivery'):
            # Persist only the authorized delivery reference, never attachment bytes.
            delivery = response['attachment_delivery']
            items.append({'attachment_token': delivery['token'], 'retry_command': delivery.get('retry_command'),
                          'retry_failed_file': bool(delivery.get('retry_failed_file'))})
        with self.router.store.transaction():
            self.enqueue(chat, items)
            if received_id is not None:
                self.store.processed(received_id)
        self.flush(actor)

    def enqueue(self, chat, items):
        ids = []
        with self.router.store.transaction():
            for item in items:
                item, attachments = self._render_controls(chat, item)
                primary = self.store.enqueue(chat, item)
                if not primary:
                    continue
                ids.append(primary)
                for piece, attachment in enumerate(attachments, start=1):
                    task_id = None
                    if item.get("delivery"):
                        attachment.update(delivery=item["delivery"], generation=item["generation"])
                        task_id = outbound.delivery_id(chat, item, piece)
                    ids.append(self.store.enqueue(chat, attachment, task_id=task_id))
        return [task_id for task_id in ids if task_id]

    def flush(self, actor, *, manual=False):
        """Signal the outbound scanner after an inbound or ledger change."""
        if manual:
            account = self.store.account(actor)
            if account and account['status'] == 'active':
                self.store.continue_next(chat_key(account['ilink_bot_id']))
        with self.router.store.connect() as connection:
            wake_scanner(connection.raw, declaration(outbound.WEIXIN).owner_service)

    def _schedule(self, task_id):
        business_tasks_runtime.advance(outbound.WEIXIN, task_id)

    def _upload_failure(self, job, token, error):
        """Retry the original task or durably switch it to sending only a failure notice."""
        progress = job['progress']
        retries = progress.get('upload_retries', 0)
        progress = {**progress, 'upload_failures': [*progress.get('upload_failures', []), str(error)]}
        if error.metrics:
            sample = {'attempt': retries + 1, **error.metrics}
            progress['upload_diagnostics'] = [*progress.get('upload_diagnostics', []), sample]
        temporary = error.code in {'network', 'invalid_response', 'missing_upload_reference'}
        if (temporary and job['payload']['item'].get('retry_failed_file')
                and repeated_stalled_upload(progress.get('upload_diagnostics', []))):
            progress['retry_stop'] = 'repeated_cdn_write_500'
            temporary = False
        with self.router.store.transaction() as c:
            if temporary and retries < len(UPLOAD_RETRY_DELAYS):
                outbound.transition(c, job, state='queued', error=str(error), delay=UPLOAD_RETRY_DELAYS[retries],
                                    progress={**progress, 'upload_retries': retries + 1})
                return None
            # Fence the change before sending a notice. Losing its acknowledgement
            # must not send a file when retrying that same notice.
            if not outbound.tasks.update_progress(c.raw, job, {**progress, 'upload_error': str(error)}, force=True):
                raise RuntimeError("Telepus delivery lease expired")
            self.router.store.mark_attachment_failed(token, str(error))
        job['progress'] = progress
        return str(error)

    def _file_failure_notice(self, actor, chat, item, *, repeated=False):
        retry = item.get('retry_command')
        hint = f'请发送 {retry} 重试。' if retry else '请重新发送刚才的 /file 命令重试。'
        notice = '文件发送失败，' + hint
        if repeated and retry:
            notice = f'微信上传连续中断，附件未发出。请等网络恢复后再发送 {retry}。'
        state = self.router.store.get_chat_state(chat)
        delivery = self.router.store.get_attachment_delivery(
            chat_id=chat, telegram_user_id=state['telegram_user_id'], portal_actor=actor,
            token=item['attachment_token'])
        if not delivery or delivery['status'] != 'failed':
            return notice
        try:
            url = self.router.portal.attachment_download_url(actor, delivery['attachment'])
        except Exception as exc:  # noqa: BLE001 - a fallback cannot block the numbered retry notice
            LOGGER.warning("Weixin download link unavailable (%s)", type(exc).__name__)
            return notice
        if url:
            linked = notice + '\n也可先在浏览器登录 Portal，再打开以下链接下载：\n' + url
            if len(linked) <= self.router.presentation.capabilities.text_limit:
                return linked
        return notice

    def _advance(self, job):
        with self.router.store.connect() as c:
            live = outbound.tasks.owned_attempt(c.raw, job)
        if live is None:
            return
        job = live
        actor, chat = job['actor'], job['order_key']
        account = self.store.account(actor)

        def settle(state, **kwargs):
            with self.router.store.transaction() as c:
                outbound.transition(c, job, state=state, **kwargs)
                if state == 'queued' and (input_id := job['payload']['item'].get('input')):
                    self.router.store.reopen_input(input_id)
        if job['cancel_requested_at']:
            settle('cancelled')
            return
        if not account or chat_key(account['ilink_bot_id']) != chat:
            settle('failed', error='binding_changed')
            return
        if account['status'] != 'active':
            settle('queued', error='Waiting for a Weixin message', delay=86400)
            return
        client = self.client_factory(account)
        item = job['payload']['item']
        row = {'id': job['task_id'], 'item': item}
        try:
            if item.get('notification_actor'):
                self._send_reminder(account, job, client)
                return
            count, blocked = self.store.budget(chat)
            if count >= self.budget - 1 or blocked or not account['context_token']:
                if count == self.budget - 1 and not blocked and account['context_token']:
                    remaining = sum(not row['item'].get('notification_actor') for row in self.store.pending(chat))
                    client.send([{'type': 1, 'text_item': {'text': f'还有 {remaining} 条回复，回复任意消息继续接收'}}],
                                account['context_token'], client_id=f'telepus-notice-{row["id"]}')
                    self.store.budget(chat, spent=True)
                settle('queued', error='Waiting for a Weixin message', delay=86400)
                return
            item = outbound.restore_item(self.router, actor, item, chat)
            attachment = None
            upload_report = {}
            upload_error = job['progress'].get('upload_error')
            if item.get('attachment_token') and not upload_error:
                state = self.router.store.get_chat_state(chat)
                response = self.router._attachment(state, item['attachment_token'])
                attachment = response.get('attachment_delivery')
                if not attachment:
                    parts = [{'type': 1, 'text_item': {'text': '\n'.join(x['text'] for x in response['messages'])}}]
                else:
                    try:
                        retries = job['progress'].get('upload_retries', 0)
                        parts = [client.upload(attachment['data'], attachment['filename'], attachment['content_type'],
                                               retry=retries, scope=job['task_id'], report=upload_report,
                                               retry_failed_file=item.get('retry_failed_file', False),
                                               history=job['progress'].get('upload_diagnostics', ()))]
                    except WeixinError as exc:
                        if exc.code in {-14, -2}:
                            raise
                        upload_error = self._upload_failure(job, item['attachment_token'], exc)
                        if not upload_error:
                            return
            if item.get('attachment_token'):
                segments = []
                if upload_error:
                    repeated = job['progress'].get('retry_stop') == 'repeated_cdn_write_500'
                    notice = self._file_failure_notice(actor, chat, item, repeated=repeated)
                    parts = [{'type': 1, 'text_item': {'text': notice}}]
            else:
                all_segments = item.get('segments') or split_text(item.get('text') or '（无文字）')
                offset = int(item.get('part', 0)) - int(item.get('base_part', 0))
                segments = all_segments[offset:]
                total = int(item.get('segment_total') or len(all_segments))
                parts = [{'type': 1, 'text_item': {'text': segment_text(segments, total)}}]
            client_id = f'telepus-{item.get("send_id", row["id"])}-{item.get("part", 0)}'
            notice_error = upload_error
            if item.get('attachment_token') and not attachment and not upload_error:
                notice_error = 'attachment_unavailable'
            result = client.send(parts, account['context_token'], client_id=client_id + '-error' if notice_error else client_id)
            with self.router.store.transaction() as conn:
                self.store.budget(chat, spent=True)
                if item.get('question_session'):
                    self.notifications.card_sent(actor, item.get('question_source') or item.get('link') or {})
                if item.get('delivery') or item.get('input'):
                    self.router.waiting.replied(chat)
                server_id = result.get('message_id')
                if server_id:
                    local = self.store.local_id(chat, server_id)
                    link = item.get('link') or {}
                    shown = '\n'.join(p.get('text_item', {}).get('text', '') for p in parts)
                    if link:
                        self.router.store.link_message(chat, local, link['resident_id'], link['message_id'], excerpt=shown)
                    else:
                        # Local replies (commands, receipts) have no Portal source.
                        self.quotes.remember(chat, local, shown)
                    if item.get('question_session'):
                        self.router.store.update_question_session(item['question_session'], telegram_message_id=local)
                if notice_error:
                    outbound.transition(conn, job, state='failed', error=notice_error,
                                        result={'notice_message_id': str(server_id or '')})
                    return
                if item.get('attachment_token') and attachment:
                    self.router.store.mark_attachment_sent(item['attachment_token'], str(server_id or ''))
                receipt = {"message_id": str(server_id or "")}
                if len(segments) > 1:
                    receipt.update(next_part=item.get('part', 0) + 1, send_id=item.get('send_id', row['id']))
                progress = {**job['progress'], 'upload_success': upload_report} if upload_report else None
                outbound.transition(conn, job, state='succeeded', result=receipt, progress=progress)
                if item.get('input'):
                    self.router.store.close_input(item['input'])
                self.store.update(actor, last_error='')
        except WeixinError as exc:
            self._failure(actor, exc)
            if exc.code == -2:
                self.store.budget(chat, blocked=True)
                settle('queued', error='Waiting for a Weixin message', delay=86400)
            elif exc.code == -14:
                settle('failed', error='Weixin binding expired')
            else:
                error = failure_label(exc)
                if item.get('attachment_token') and exc.operation == 'sendmessage':
                    error = str(exc)
                settle('queued', error=error, delay=min(300, 2 ** min(job['attempts'], 8)))

    PAUSE_NOTICE = '⏸ 微信提醒已暂停：机器人连续发送已达上限。回复任意消息即可继续接收，期间的提醒会合并补发。'

    def _send_reminder(self, account, job, client):
        actor = account['portal_actor']
        chat = job['order_key']
        count, blocked = self.store.budget(chat)
        try:
            available = self.budget - count - 1
            if blocked or not account['context_token'] or available <= 0:
                if available == 0 and not blocked and account['context_token'] and self.notifications.has_ready(actor):
                    client.send([{'type': 1, 'text_item': {'text': self.PAUSE_NOTICE}}], account['context_token'],
                                client_id=f"telepus-pause-{job['task_id']}")
                    self.store.budget(chat, spent=True)
                prepared = None if self.notifications.pending(actor) else []
            else:
                prepared = self.notifications.prepare(actor, available)
            pending_receipt = job['progress'].get('sending_keys')
            if pending_receipt and prepared is not None:
                matching = next((group for group in prepared if group['keys'] == pending_receipt), None)
                if matching is None:
                    # A lost receipt and a changed grouping cannot share a client_id.
                    # Retire precisely the uncertain keys, leaving new events eligible.
                    reason = 'Weixin reminder receipt unavailable after group changed'
                    with self.router.store.transaction() as c:
                        c.execute("UPDATE notification_deliveries SET status='invalid',invalid_reason='receipt_unknown' "
                                  "WHERE portal_actor=? AND key=ANY(?) AND status='pending'", (actor, pending_receipt))
                        outbound.transition(c, job, state='failed', error=reason)
                    return
                prepared = [matching] + [group for group in prepared if group is not matching]
            for group in prepared or ():
                with self.router.store.transaction() as c:
                    if not outbound.tasks.owned_attempt(c.raw, job):
                        return
                    outbound.tasks.update_progress(c.raw, job, {'sending_keys': group['keys']}, force=True)
                identity = hashlib.sha256('\n'.join(group['keys']).encode()).hexdigest()[:24]
                result = client.send([{'type': 1, 'text_item': {'text': group['text']}}], account['context_token'],
                                     client_id=f'telepus-reminder-{identity}')
                with self.router.store.transaction():
                    self.store.budget(chat, spent=True)
                    self.notifications.sent(group, result.get('message_id') or result.get('msg_id'))
                    if not outbound.tasks.update_progress(c.raw, job, {}, force=True):
                        raise RuntimeError("Weixin reminder receipt lease expired")
        except WeixinError as exc:
            if isinstance(exc.code, int):
                # A negative API receipt confirms that iLink rejected this request.
                with self.router.store.transaction() as c:
                    outbound.tasks.update_progress(c.raw, job, {}, force=True)
            raise
        except Exception as exc:
            if job['attempts'] == 1:
                self.notifications.diagnostic(actor, exc)
            with self.router.store.transaction() as c:
                outbound.transition(c, job, state='queued', error=type(exc).__name__,
                                    delay=min(300, 2 ** min(job['attempts'], 8)))
            return
        with self.router.store.transaction() as c:
            if prepared is None:
                waiting = blocked or not account['context_token'] or available <= 0
                outbound.transition(c, job, state='queued', delay=86400 if waiting else 5,
                                    error='Waiting for a Weixin message' if waiting else 'Waiting for reminder digest')
                return
            outbound.transition(c, job, state='succeeded')
            if account.get('last_error'):
                self.store.update(actor, last_error='')
            if prepared and self.notifications.pending(actor):
                self.store.enqueue(chat, {'notification_actor': actor})

    def refresh(self, actor):
        with self.store.lock(actor, blocking=False) as acquired:
            if not acquired:
                return
            account = self.store.account(actor)
            if not account or account['status'] != 'active':
                return
            chat = chat_key(account['ilink_bot_id'])
            try:
                state = self.router.store.get_chat_state(chat)
                if any(r['item'].get('input') for r in self.store.pending(chat)):
                    # The durable send owns these open input markers. Observing
                    # them again would close them before the recipient saw a reply.
                    self.typing(actor)
                    return
                observation = self.router.observe_chat(state)
                with self.router.store.transaction():
                    ids = self.enqueue(chat, self.router.apply_chat_observation(state, observation))
                self.router.record_chat_check(state, observation)
                for task_id in ids:
                    self._schedule(task_id)
                self.router.waiting.send_if_due(chat, lambda text, generation: self._waiting_notice(actor, text, generation))
                self.typing(actor)
            except Exception as exc:
                self._failure(actor, exc)

    def _waiting_notice(self, actor, text, generation):
        account = self.store.account(actor)
        chat = chat_key(account['ilink_bot_id'])
        count, blocked = self.store.budget(chat)
        if blocked or count >= self.budget - 1 or not account['context_token'] or self.store.pending(chat):
            return False
        notice_id = hashlib.sha256(f'{chat}:{generation}'.encode()).hexdigest()[:32]
        try:
            self.client_factory(account).send([{'type': 1, 'text_item': {'text': text}}], account['context_token'],
                                             client_id=f'telepus-wait-{notice_id}')
        except WeixinError as exc:
            if exc.code == -2:
                self.store.budget(chat, blocked=True)
            self._failure(actor, exc)
            return False
        self.store.budget(chat, spent=True)
        return True

    def typing(self, actor):
        account = self.store.account(actor)
        if not account or account['status'] != 'active' or not account['context_token']:
            return
        try:
            client = self.client_factory(account)
            ticket = account['typing_ticket']
            if not ticket:
                ticket = client.request('getconfig', {'ilink_user_id': account['ilink_user_id'],
                    'context_token': account['context_token']}).get('typing_ticket') or ''
                self.store.update(actor, typing_ticket=ticket)
            client.request('sendtyping', {'ilink_user_id': account['ilink_user_id'], 'typing_ticket': ticket,
                'status': 1 if self.router.store.open_inputs(chat_key(account['ilink_bot_id'])) else 2})
        except WeixinError as exc:
            self._failure(actor, exc)


def deliver(task_id, payload):
    from .configuration import permitted
    if not permitted("weixin"):
        return 60
    adapter = WeixinAdapter()
    job = current_attempt()
    if job:
        with adapter.store.lock(job['actor'], blocking=False) as acquired:
            if not acquired:
                return 1
            return adapter._advance(job)


def expire(task_id, payload, reason):
    adapter = WeixinAdapter()
    job = current_attempt()
    if not job:
        return
    with adapter.store.lock(job['actor'], blocking=False) as acquired:
        if not acquired:
            raise RuntimeError("Weixin send is completing")
        with adapter.router.store.transaction() as c:
            if payload.get('item', {}).get('notification_actor'):
                c.execute("UPDATE notification_deliveries SET status='invalid',invalid_reason=CASE "
                          "WHEN key=ANY(?) THEN 'receipt_unknown' ELSE 'send_deadline' END "
                          "WHERE portal_actor=? AND status='pending' AND discovered_at<=?",
                          (job['progress'].get('sending_keys', []), job['actor'], job['deadline_at'].timestamp()))
            outbound.transition(c, job, state='failed', error=job['last_error'] or 'Weixin send deadline exceeded')
