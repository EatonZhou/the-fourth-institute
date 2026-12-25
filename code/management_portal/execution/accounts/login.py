"""Subscription login sessions; Provider CLIs exclusively own credentials."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import selectors
import queue
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from management_common.clock import utc_now as now
from management_common.file.lock import try_lock_descriptor
from management_common.local_ipc import LocalListener, connect_local
from management_common.process.runtime import run_process, spawn_process, terminate_process_tree
from management_portal.hatg.contracts import InstructionError, invalid
from .login_hooks import finish_login_hook
from .hosting import account_home, ensure_account_home, start_codex_instance
from ..providers.account_operations import account_operation, unsupported, validate_fields
from ..providers.declarations import DECLARATIONS


from .login_store import ACTIVE, LOGIN_SECONDS as LOGIN_SECONDS, LoginSessionStore as LoginSessionStore, _login_store as _login_store, _session_paths, login_store

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def observed_login_state(registration, *, states=None):
    if registration.get("kind") != "subscription_login":
        return "not_applicable"
    key = registration["account_id"]
    if states is not None:
        return states.get(key, "unavailable")
    return login_store().login_state(key, default="unavailable")


def get_login_state(registration, *, states=None):
    from management_portal.execution.native.transport import NativeAgentUnavailable
    if registration.get("kind") != "subscription_login":
        return "not_applicable"
    store, account_id = login_store(), registration["account_id"]
    state = states.get(account_id) if states is not None else store.login_state(account_id, default=None)
    if state is not None:
        return state
    # Existing credentials can predate the observation table. Timestamp the read
    # before running the CLI so a concurrent login/monitor result remains newer.
    observed_at = now()
    try:
        logged_in = provider_logged_in(registration["provider"], account_id)
    except (OSError, ValueError, subprocess.TimeoutExpired, InstructionError, NativeAgentUnavailable):
        state = store.login_state(account_id, default=None)
        if state is not None:
            return state
        raise InstructionError("instruction.owner_unavailable", "暂时无法查询账号登录状态，请检查 Provider 安装和出口配置",
                               details={"reason": "account.login_unavailable"}, retryable=True) from None
    store.observe(account_id, "logged_in" if logged_in else "logged_out", observed_at=observed_at)
    return store.login_state(account_id)


from .login_environment import _login_profile, local_login_environment as local_login_environment, login_environment


def codex_runtime_binary() -> Path:
    from ..providers.updates import CodexRuntime, npm_binary

    entry = CodexRuntime().link()
    return npm_binary(entry, "codex") if sys.platform == "win32" else entry


def claude_runtime_binary() -> Path | None:
    from ..providers.updates import ClaudeRuntime

    root = ClaudeRuntime().link()
    candidates = [
        *root.glob("lib/python*/site-packages/claude_agent_sdk/_bundled/claude"),
        root / "Lib/site-packages/claude_agent_sdk/_bundled/claude.exe",
    ]
    return next((path for path in candidates if path.is_file()), None)


def reload_codex_after_login(account_id, store):
    from .hosting import codex_socket_path
    from management_portal.execution.providers.codex_app_server_client import client_for_socket

    start_codex_instance(account_id)
    # A running app-server needs to read the credentials written by the CLI.
    observed_at = now()
    client_for_socket(codex_socket_path(account_id)).request(
        "account/read", {"refreshToken": True}, timeout=30.0)
    store.observe(account_id, "logged_in", observed_at=observed_at)


def provider_binary(provider):
    """The installed CLI that logs a Provider account in."""
    profile = _login_profile(provider)
    if not profile.runtime_binary_hook:
        raise ValueError("Provider does not support subscription login")
    from management_common.site.config import read_site_config
    from management_common.portal.paths import resolve_directory
    configured = read_site_config().get("deployment", {}).get("providers", {}).get(f"{provider}_binary")
    # A Provider without a PATH lookup logs in with the program its own
    # runtime runs; that link already reuses one found on PATH.
    binary = (str(resolve_directory(configured)) if configured
              else shutil.which(provider) if profile.path_lookup else None)
    if binary and profile.npm_package and sys.platform == "win32" and Path(binary).is_dir():
        from ..providers.updates import npm_binary
        binary = str(npm_binary(Path(binary), profile.npm_package))
    if not binary:
        candidate = profile.hook("runtime_binary")()
        if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
            binary = str(candidate)
    if configured and (not Path(binary).is_file() or not os.access(binary, os.X_OK)):
        raise InstructionError("instruction.failed", "配置的 Provider 登录程序不可执行",
                               details={"reason": "account.runtime_missing"})
    if not binary:
        raise InstructionError("instruction.failed", "Provider 登录程序未安装", details={"reason": "account.runtime_missing"})
    return binary


def login_command(provider, *, status=False):
    if provider == "antigravity":
        from management_portal.execution.providers.antigravity_runtime import verified_binary
        verified_binary()  # Validate installation before creating a login session.
        if status:
            raise ValueError("Antigravity login status is queried over ACP")
        return [sys.executable, str((Path(__file__).resolve().parents[3] / 'scripts/antigravity_account.py'))]
    binary = provider_binary(provider)
    if provider == "codex":
        return [binary, "login", "status" if status else "--device-auth"]
    return [binary, "auth", "status", "--json"] if status else [binary, "auth", "login", "--claudeai"]


def provider_logged_in(provider, account_id):
    if provider == "antigravity":
        from management_portal.execution.providers.antigravity_accounts import logged_in
        return logged_in(account_id)
    if provider == "kimi":
        from ..providers.kimi.account_login import logged_in
        return logged_in(account_id)
    from .observation import active, login_status
    if active():
        result = login_status(login_command(provider, status=True), env=login_environment(provider, account_id))
    else:
        result = run_process(login_command(provider, status=True), env=login_environment(provider, account_id),
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if provider == "codex":
        return result.returncode == 0
    try:
        state = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise ValueError("Claude 登录状态查询未返回有效结果") from None
    if not isinstance(state, dict) or not isinstance(state.get("loggedIn"), bool):
        raise ValueError("Claude 登录状态查询未返回有效结果")
    if state["loggedIn"] and result.returncode:
        raise ValueError("Claude 登录状态查询未成功")
    return state["loggedIn"]


class LoginOutputParser:
    """Keep a bounded, ephemeral input window; persist only an auth URL/device code."""
    def __init__(self, provider):
        self.provider = provider
        self._pending = ""
        self.code = self.url = self.error = ""

    def feed(self, data, *, final=False):
        self._pending += data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
        lines = re.split(r"[\r\n]", self._pending)
        self._pending = "" if final else lines.pop()[-16384:]
        for raw in lines:
            line = ANSI.sub("", raw).strip()
            if self.provider == "antigravity" and line.startswith("ANTIGRAVITY_LOGIN_ERROR:"):
                from management_portal.execution.providers.antigravity_client import LOGIN_FAILURES
                self.error = LOGIN_FAILURES.get(line.partition(":")[2], "")
            for candidate in re.findall(r"https://[^\s\x1b<>]+", line):
                candidate = candidate.rstrip(".,;)")
                parts = urlsplit(candidate)
                allowed = ({"accounts.google.com"} if self.provider == "antigravity" else
                           {"auth.openai.com", "chatgpt.com"} if self.provider == "codex"
                           else {"claude.ai", "claude.com", "console.anthropic.com", "platform.claude.com"})
                if parts.hostname in allowed and ("oauth" in parts.path or "device" in parts.path):
                    # Never accept credential-bearing callback URLs as public login prompts.
                    if not re.search(r"(?:[?#&])(?:access_token|refresh_token|id_token)=", candidate):
                        self.url = candidate
            if self.provider == "codex":
                match = re.fullmatch(r"(?:Code:\s*)?([A-Z0-9]{4,6}-[A-Z0-9]{4,6})", line)
                if match:
                    self.code = match.group(1)
        return self.code, self.url


def _terminate(process):
    if process is not None:
        terminate_process_tree(process, timeout=9)


class LoginManager:
    def __init__(self, store=None):
        self.store = store or login_store()

    def start(self, registration):
        account_id, provider = registration["account_id"], registration["provider"]
        # Validate the login runtime before acquiring a persistent session.
        command, env = login_command(provider), login_environment(provider, account_id)
        ensure_account_home(provider, account_id)
        lock_path, socket_path = _session_paths(account_id)
        lock = lock_path.open("a+")
        try:
            if not try_lock_descriptor(lock.fileno()):
                raise BlockingIOError
        except BlockingIOError:
            lock.close()
            session = self.store.get(account_id)
            if session and session["state"] in ACTIVE:
                return session
            raise InstructionError("instruction.conflict", "上一次登录正在结束，请稍后重试",
                                   details={"reason": "account.login_busy"}, retryable=True) from None
        try:
            session = self.store.begin(account_id)
            thread = threading.Thread(target=self._run, args=(registration, session, command, env, lock, socket_path),
                                      name=f"account-login-{account_id}", daemon=True)
            thread.start()
            return session
        except BaseException:
            lock.close()
            raise

    def _run(self, registration, session, command, env, lock, socket_path):
        process = listener = None
        selector = selectors.DefaultSelector()
        provider = registration["provider"]
        authorization_kind = DECLARATIONS[provider].account_operations["login"].authorization_kind
        parser = LoginOutputParser(provider)
        observed = ("", "")
        chunks = queue.Queue(maxsize=64)
        output_done = threading.Event()
        output_thread = None
        def read_output():
            try:
                while not output_done.is_set():
                    chunk = process.stdout.read1(8192)
                    while not output_done.is_set():
                        try:
                            chunks.put(chunk, timeout=.1)
                            break
                        except queue.Full:
                            pass
                    if not chunk:
                        return
            except (OSError, ValueError):
                return
        try:
            listener = LocalListener(socket_path, backlog=4, replace=True)
            listener.settimeout(.5)
            selector.register(listener, selectors.EVENT_READ, "code")
            process = spawn_process(command, env=env, cwd=account_home(registration["provider"], session["account_id"]),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            # Windows selectors accept sockets, not anonymous subprocess pipes.
            output_thread = threading.Thread(target=read_output, name="login-output", daemon=True)
            output_thread.start()
            while True:
                current = self.store.get(session["account_id"])
                if not current or current["started_at"] != session["started_at"] or current["state"] not in ACTIVE:
                    return
                for key, _ in selector.select(timeout=0.5):
                    if key.data == "code":
                        try:
                            connection, _ = listener.accept()
                        except TimeoutError:
                            continue
                        with connection:
                            connection.settimeout(6)
                            submitted = b""
                            while b"\n" not in submitted and len(submitted) <= 4096:
                                chunk = connection.recv(4097 - len(submitted))
                                if not chunk:
                                    break
                                submitted += chunk
                            code = submitted.rstrip(b"\n")
                            if (authorization_kind and current["state"] == "awaiting_user"
                                    and 0 < len(code) <= 4096 and b"\n" not in code and b"\r" not in code
                                    and process.poll() is None):
                                process.stdin.write(code + b"\n")
                                process.stdin.flush()
                                connection.sendall(b"ok")
                            else:
                                connection.sendall(b"invalid")
                while True:
                    try:
                        data = chunks.get_nowait()
                    except queue.Empty:
                        break
                    parser.feed(data, final=not data)
                prompts = (parser.code, parser.url)
                if prompts != observed and parser.url:
                    self.store.transition(session, "awaiting_user", code=parser.code, url=parser.url)
                    observed = prompts
                if process.poll() is not None:
                    success = process.returncode == 0 and provider_logged_in(registration["provider"], session["account_id"])
                    provider = registration["provider"]
                    hook = success and registration.get("enabled", True) and _login_profile(provider).after_login_hook
                    changed = self.store.transition(session, "succeeded" if success else "failed",
                                                    error="" if success else parser.error or "Provider 未确认登录成功，请重试",
                                                    hook_provider=provider if hook else "")
                    if changed and hook:
                        try:
                            finish_login_hook(self.store, session, provider)
                        except Exception as exc:
                            logging.getLogger(__name__).warning("Account login hook deferred for %s (%s)",
                                                                session["account_id"], type(exc).__name__)
                    return
        except Exception as exc:
            # Neither command output nor exception strings cross the login boundary.
            logging.getLogger(__name__).warning("Account login process failed for %s (%s)",
                                                session["account_id"], type(exc).__name__)
            self.store.transition(session, "failed", error="登录进程无法完成，请检查 Provider 安装和出口配置后重试")
        finally:
            output_done.set()
            try:
                _terminate(process)
            finally:
                if output_thread is not None:
                    output_thread.join(5)
                if process:
                    process.stdin.close()
                    if output_thread is None or not output_thread.is_alive():
                        process.stdout.close()
                selector.close()
                if listener:
                    listener.close()
                lock.close()

    def submit_code(self, registration, code):
        session = self.store.get(registration["account_id"])
        authorization_kind = DECLARATIONS[registration["provider"]].account_operations["login"].authorization_kind
        if not authorization_kind or not session or session["state"] != "awaiting_user":
            raise InstructionError("instruction.conflict", "该账号当前没有等待授权码的登录会话",
                                   details={"reason": "account.login_not_awaiting"})
        if not isinstance(code, str) or not code.strip() or len(code.encode()) > 4096 or any(c in code for c in "\r\n\0"):
            raise invalid("授权码格式无效")
        _, socket_path = _session_paths(registration["account_id"])
        try:
            with connect_local(socket_path, timeout=9) as connection:
                connection.sendall(code.strip().encode() + b"\n")
                if connection.recv(16) != b"ok":
                    raise OSError("Login not accepting input")
        except OSError:
            raise InstructionError("instruction.conflict", "登录进程不可用，请取消后重新开始",
                                   details={"reason": "account.login_unavailable"}) from None
        return self.store.get(registration["account_id"])

    def cancel(self, account_id):
        session = self.store.get(account_id)
        if session:
            self.store.transition(session, "failed", error="登录已取消")
        return self.store.get(account_id)


def delete_login_data(account_id):
    """Stop the login writer before its owning account removes credentials."""
    manager = LoginManager()
    manager.cancel(account_id)
    lock_path, socket_path = _session_paths(account_id)
    deadline = time.monotonic() + 15
    with lock_path.open("a+") as lock:
        while True:
            try:
                if not try_lock_descriptor(lock.fileno()):
                    raise BlockingIOError
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise InstructionError("instruction.conflict", "登录进程正在结束，请稍后重试删除",
                                           details={"reason": "account.login_busy"}, retryable=True) from None
                time.sleep(0.05)
        manager.store.remove(account_id)
        socket_path.unlink(missing_ok=True)


def native_login(registration, action, *, options=None, authorization_code=None):
    """Adapt process-backed subscription login to the account operation."""
    if action == "open":
        try:
            return {"session": LoginManager().start(registration)}
        except (ValueError, OSError):
            raise InstructionError("instruction.failed", "无法启动登录，请检查账号目录、Provider 安装和出口配置",
                                   details={"reason": "account.login_unavailable"}) from None
    if action == "submit":
        return {"session": LoginManager().submit_code(registration, authorization_code)}
    account_id = registration["account_id"]
    if action == "cancel":
        return {"session": LoginManager().cancel(account_id)}
    return login_store().login_snapshot(account_id)


def _provider_login(inv, action):
    registration, operation = account_operation(inv.argument("account_id"), "login")
    arguments = {}
    if action == "open":
        options = inv.argument("options")
        arguments["options"] = validate_fields({} if options is None else options, operation.schema, argument="options")
    elif action == "submit":
        if not operation.authorization_kind:
            raise unsupported("login_authorization_material")
        arguments["authorization_code"] = inv.argument("authorization_code")
    result = dict(operation(registration, action, **arguments))
    if result.get("session"):
        kind, hint = operation.authorization_kind, operation.authorization_hint
        if operation.authorization_prompt:
            kind, hint = operation.authorization_prompt(result["session"].get("verification_url") or "")
        result["session"] = {
            **result["session"], "requires_code_input": bool(operation.authorization_kind),
            "input_kind": kind, "input_hint": hint,
        }
    option_values = result.pop("option_values", {})
    if operation.schema is not None and action in {"open", "get"}:
        result["login_options"] = {"schema": operation.schema, "values": option_values}
    return result


def open_provider_account_login(inv):
    return _provider_login(inv, "open")


def update_provider_account_login(inv):
    return _provider_login(inv, "submit")


def get_provider_account_login(inv):
    return _provider_login(inv, "get")


def cancel_provider_account_login(inv):
    return _provider_login(inv, "cancel")


HANDLERS = {
    "CreateProviderAccountLogin": open_provider_account_login,
    "UpdateProviderAccountLogin": update_provider_account_login,
    "GetProviderAccountLogin": get_provider_account_login,
    "CancelProviderAccountLogin": cancel_provider_account_login,
}
