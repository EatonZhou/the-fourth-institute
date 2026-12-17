"""One atomic, owner-only site snapshot. Legacy settings remain read-only."""
from contextlib import contextmanager
import json
import re
from typing import Any

from management_common.file.lock import lock_stream, try_lock_descriptor, unlock_descriptor
from management_common.file.permissions import atomic_write_private_bytes, read_private_bytes
from management_common.instance.manifest import current_instance


class SetupError(ValueError):
    """Only locally authored, public diagnostics belong here."""


def path(instance):
    return instance.directory('secrets') / 'telepus.json'


def revision():
    instance = current_instance()
    try:
        stat = path(instance).stat()
        return stat.st_ino, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def snapshot(instance=None):
    instance = instance or current_instance()
    try:
        state = json.loads(read_private_bytes(path(instance)))
    except FileNotFoundError:
        return {}
    if state.get('format') != 1:
        raise SetupError('无法读取本站 Telepus 配置，请恢复备份')
    return state


@contextmanager
def edit(instance):
    with (instance.root / '.telepus.lock').open('a+b') as stream, lock_stream(stream):
        yield snapshot(instance)


def save(instance, state):
    state['format'] = 1
    atomic_write_private_bytes(path(instance), json.dumps(state, ensure_ascii=False).encode())


def legacy(instance):
    return instance.site_settings().get('deployment', {}).get('telepus', {}).get('telegram_group_support') or {}


def token(instance, state):
    if 'token' in state:
        return state['token']
    try:
        return (instance.directory('secrets') / 'telepus_telegram_bot.key').read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        return ''


def groups(instance, state):
    return state['groups'] if 'groups' in state else legacy(instance)


def permitted(channel, instance=None):
    return snapshot(instance).get(channel) is not False


def prefix():
    return snapshot().get('prefix', '')


def private_chat(chat):
    return prefix() + str(chat) if chat else ''


def current_chat(chat):
    scope = prefix()
    return chat.startswith(scope) if scope else not chat.startswith('tg:')


def remote_chat(chat):
    if str(chat).startswith('tg:'):
        if not current_chat(chat):
            raise SetupError('原 Bot 的会话已隔离')
        return chat.rsplit(':', 1)[1]
    return str(chat)


def bot_number(value):
    match = re.fullmatch(r'([1-9][0-9]{0,18}):[a-zA-Z0-9_-]{20,128}', value)
    if not match:
        raise SetupError('Token 格式无效，请从 BotFather 重新复制')
    return int(match[1])


@contextmanager
def receiver():
    # Both the manual single poll and long-running service take this lease.
    with (current_instance().root / '.telepus-receiver.lock').open('a+b') as stream:
        if not try_lock_descriptor(stream.fileno()):
            raise SetupError('已有 Telegram 接收器，请先停止重复进程')
        try:
            yield
        finally:
            unlock_descriptor(stream.fileno())


def setting(name: str, default: Any = None) -> Any:
    if name == 'telegram_group_support':
        instance = current_instance()
        state = snapshot(instance)
        if state.get("telegram") is False:
            return {}
        return groups(instance, state)
    return current_instance().site_settings().get('deployment', {}).get('telepus', {}).get(name, default)
