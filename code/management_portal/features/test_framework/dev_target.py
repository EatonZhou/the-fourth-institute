from __future__ import annotations

import json
import re
import subprocess
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from management_portal.runtime.portal_deployment_registry import PortalDeployment, load_portal_deployments
from management_portal.features.test_framework.catalog import ROOT


EXPECTED_DEPLOYMENT = "dev"
from management_portal.features.test_framework.compatibility import test_actor, test_identity

EXPECTED_ACTOR = test_actor()

# Share only an in-flight observation, never a previously verified identity.
# Twelve module starts must not each abandon and repeat the same page render.
_PREFLIGHT_LOCK = threading.Lock()
_PREFLIGHTS: dict[tuple, Future] = {}


class DevTargetError(RuntimeError):
    """The canonical DEV cannot prove it is the source and session under test."""

    def __init__(self, message: str, *, details: dict[str, str] | None = None):
        super().__init__(message)
        self.details = dict(details or {})

    @property
    def temporarily_unavailable(self) -> bool:
        return any(
            self.details.get(f"{stage}_error_type") in {
                "TimeoutError", "URLError", "ConnectionError",
                "ConnectionRefusedError", "ConnectionResetError",
            }
            or self.details.get(f"{stage}_http_status") in {"502", "503", "504"}
            for stage in ("health", "page", "identity")
        )


def _transport_error(message: str, stage: str, error: Exception, observed: dict[str, str]) -> DevTargetError:
    # Keep categories only; URLs, cookies and response bodies may contain secrets.
    details = {**observed, f"{stage}_error_type": type(error).__name__}
    if getattr(error, "code", None) is not None:
        details[f"{stage}_http_status"] = str(error.code)
    if getattr(error, "reason", None) is not None:
        details[f"{stage}_reason_type"] = type(error.reason).__name__
    return DevTargetError(message, details=details)


class DevBuildMismatch(DevTargetError):
    """The same DEV is serving a different build; recheck within a bounded window."""


@dataclass(frozen=True)
class VerifiedDevTarget:
    deployment_id: str
    origin: str
    expected_build_id: str
    actual_build_id: str
    page_fingerprint: str
    actor: str
    browser_origin: str = ""
    user_category: str = ""

    def result_details(self) -> dict[str, str]:
        return {
            "deployment": self.deployment_id,
            "browser_origin": self.browser_origin or self.origin,
            "expected_build_id": self.expected_build_id,
            "actual_build_id": self.actual_build_id,
            "page_fingerprint": self.page_fingerprint,
            "actor": self.actor,
            **({"user_category": self.user_category} if self.user_category else {}),
        }


def test_target_file() -> Path:
    from management_portal.features.test_framework.paths import state_root
    return state_root() / "target.json"


def resolve_test_target(target_file: Path | None = None) -> PortalDeployment:
    """An explicitly selected local instance, independent of worktree names."""
    path = Path(target_file) if target_file is not None else test_target_file()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("expected a test target object")
        deployment = PortalDeployment.from_payload(payload.get("deployment"))
        if not deployment.build_id:
            raise ValueError("target requires the expected running build_id")
        return deployment
    except (OSError, ValueError, TypeError) as exc:
        raise DevTargetError("TAU 尚未配置有效的实例测试目标。", details={"target_file": str(path)}) from exc


def resolve_unique_dev(
    registry_path: Path | None = None,
) -> PortalDeployment:
    # A manifest path names the instance whose Dev deployment is under test.
    # Without one, only the explicit test target file selects it; a shared-code
    # installation never discovers a Dev site implicitly.
    if registry_path is None:
        return resolve_test_target()
    matches = [
        item
        for item in load_portal_deployments(Path(registry_path))
        if item.deployment_id == EXPECTED_DEPLOYMENT and item.kind == EXPECTED_DEPLOYMENT
    ]
    if len(matches) != 1:
        raise DevTargetError(
            "Portal 部署注册表必须且只能包含一个已启用的 DEV 部署。",
            details={"expected_deployment": EXPECTED_DEPLOYMENT, "matches": str(len(matches))},
        )
    return matches[0]


HttpGet = Callable[[str, dict[str, str]], bytes]


def expected_build_id(deployment: PortalDeployment, source_root: Path) -> str:
    # The explicitly selected development target follows the same local HEAD
    # identity as service_runtime.build_identity. Never learn an expectation
    # from the remote health response; pinned candidate/release builds stay pinned.
    if deployment.kind == 'dev' and deployment.build_id == 'development':
        try:
            commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source_root,
                                             text=True, stderr=subprocess.DEVNULL, timeout=10).strip()
            if re.fullmatch(r'[0-9a-f]{40,64}', commit):
                activated = _published_web_build(source_root, commit) or _static_successor_build(source_root)
                if activated:
                    return 'dev-' + activated[:12]
                return 'dev-' + commit[:12]
        except (OSError, subprocess.SubprocessError):
            pass
        raise DevTargetError('无法核对所选 Dev 源码版本。')
    return deployment.build_id


def _published_web_build(source_root: Path, head: str) -> str:
    """Use the last Web activation proved by the current publication's receipts."""
    from management_common.instance.manifest import load

    try:
        instance = load()
        code = instance.code_root('dev').resolve()
        if source_root.resolve() not in {code, code.parent}:
            return ''
        receipts = [path for path in (instance.root / 'runtime').glob('tfi-pair-publish-*-result.json')
                    if re.fullmatch(r'tfi-pair-publish-[0-9a-f]{32}-result\.json', path.name)
                    and path.is_file() and not path.is_symlink()]
        receipts.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        if not receipts:
            return ''
        current = json.loads(receipts[0].read_text())
        if current.get('commit') != head:
            return ''  # Never bless an unpublished HEAD.
        for path in receipts:
            receipt = current if path == receipts[0] else json.loads(path.read_text())
            if receipt.get('ok') is not True or receipt.get('health', {}).get('dev', {}).get('ok') is not True:
                return ''
            if 'dev-web' not in receipt.get('components', []):
                continue
            commit = receipt.get('commit', '')
            if not re.fullmatch(r'[0-9a-f]{40,64}', commit):
                return ''
            subprocess.check_output(['git', 'merge-base', '--is-ancestor', commit, head],
                                    cwd=source_root, stderr=subprocess.DEVNULL, timeout=10)
            return commit
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return ''


def _static_successor_build(source_root: Path) -> str:
    """A no-activate static publication does not change a process's build ID."""
    from management_common.instance.manifest import load
    try:
        instance=load()
        code=instance.code_root('dev').resolve()
        if source_root.resolve() not in {code,code.parent}:
            return ''
        record=json.loads((instance.root/'runtime/development-activation.json').read_text())
        commit=record.get('commit','')
        if not record.get('ok') or 'dev-web' not in record.get('components',[]) or not re.fullmatch(r'[0-9a-f]{40,64}',commit):
            return ''
        subprocess.check_output(['git','merge-base','--is-ancestor',commit,'HEAD'],cwd=source_root,stderr=subprocess.DEVNULL,timeout=10)
        changed=subprocess.check_output(['git','diff','--name-only','-z',commit,'HEAD'],cwd=source_root,text=True,stderr=subprocess.DEVNULL,timeout=10)
        paths=list(filter(None,changed.split('\0')))
        if all(path.startswith(('code/management_portal/static/','code/tests/','instance/example_instance/seed/')) or path.endswith('.md') for path in paths):
            return commit
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        pass
    return ''


def _http_get(url: str, headers: dict[str, str]) -> bytes:
    request = Request(url, headers={"Accept": "application/json, text/html", **headers})
    with urlopen(request, timeout=60) as response:
        return response.read()


def _json_payload(raw: bytes, label: str) -> dict:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DevTargetError(f"所选测试实例 返回的 {label} 响应无效。") from exc
    if not isinstance(payload, dict):
        raise DevTargetError(f"所选测试实例 返回的 {label} 响应无效。")
    return payload


def _cookie_header(storage_state: Path, deployment: PortalDeployment) -> str:
    try:
        payload = json.loads(storage_state.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DevTargetError("test-actor 浏览器存储状态无法读取。") from exc
    cookies = payload.get("cookies") if isinstance(payload, dict) else None
    if not isinstance(cookies, list):
        raise DevTargetError("test-actor 浏览器存储状态中没有 Cookie。")
    hostname = (urlsplit(deployment.origin).hostname or "").casefold()
    values: list[str] = []
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lstrip(".").casefold()
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "")
        if name and value and (domain == hostname or hostname.endswith(f".{domain}")):
            values.append(f"{name}={value}")
    if not values:
        raise DevTargetError("test-actor 浏览器存储状态不适用于所选测试实例。")
    return "; ".join(values)


class DevTargetVerifier:
    """Verify the selected instance, running build and actor before dispatch."""

    def __init__(
        self,
        *,
        registry_path: Path | None = None,
        source_root: Path = ROOT,
        http_get: HttpGet = _http_get,
        build_id: Callable[[Path], str] | None = None,
    ) -> None:
        self.registry_path = Path(registry_path) if registry_path is not None else None
        self.source_root = Path(source_root)
        self.http_get = http_get
        self.build_id = build_id

    def verify(self, storage_state: Path, *, require_expected_build: bool = True) -> VerifiedDevTarget:
        expected_identity = test_identity()
        deployment = resolve_unique_dev(self.registry_path)
        expected_build = self.build_id(self.source_root) if self.build_id else expected_build_id(deployment,self.source_root)
        storage_state = Path(storage_state)
        try:
            state = storage_state.stat()
            identity = (state.st_dev, state.st_ino, state.st_mtime_ns, state.st_size)
        except OSError:
            identity = None  # The normal verifier supplies the diagnostic.
        key = (deployment.origin, deployment.deployment_id, expected_build, require_expected_build,
               str(storage_state.resolve()), identity, expected_identity, self.http_get)
        with _PREFLIGHT_LOCK:
            pending = _PREFLIGHTS.get(key)
            owner = pending is None
            if owner:
                pending = _PREFLIGHTS[key] = Future()
        if not owner:
            return pending.result()
        try:
            result = self._verify(
                storage_state, deployment, expected_build, expected_identity,
                require_expected_build=require_expected_build,
            )
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        else:
            pending.set_result(result)
            return result
        finally:
            with _PREFLIGHT_LOCK:
                del _PREFLIGHTS[key]

    def _verify(self, storage_state: Path, deployment: PortalDeployment,
                expected_build: str, expected_identity: tuple[str, str | None], *,
                require_expected_build: bool) -> VerifiedDevTarget:
        observed: dict[str, str] = {
            "deployment": deployment.deployment_id,
            "expected_build_id": expected_build,
        }

        try:
            health = _json_payload(
                self.http_get(f"{deployment.origin}/api/health", {}),
                "health",
            )
        except DevTargetError:
            raise
        except Exception as exc:
            raise _transport_error(
                "AI 真实使用开始前，所选测试实例 的健康检查失败。", "health", exc, observed
            ) from exc
        actual_deployment = str(health.get("deployment") or "")
        actual_build = str(health.get("build_id") or "")
        observed.update({"actual_deployment": actual_deployment, "actual_build_id": actual_build})
        if actual_deployment != deployment.deployment_id:
            raise DevTargetError(
                "所选测试实例 的部署身份与部署注册表不一致。",
                details=observed,
            )
        if not actual_build or not expected_build:
            raise DevTargetError(
                "所选测试实例 没有运行已激活的 实例构建。", details=observed
            )
        # Postflight observes the running build. The checkout can move without
        # activating it, while the authenticated session must still match health.
        if require_expected_build and actual_build != expected_build:
            raise DevBuildMismatch(
                "所选测试实例 没有运行已激活的 实例构建。", details=observed
            )

        cookie = _cookie_header(Path(storage_state), deployment)
        authenticated = {"Cookie": cookie}
        try:
            self.http_get(f"{deployment.origin}/development?view=test", authenticated)
            # The development projection loads the Test component on demand.
            # Verify the same authenticated template source used by the browser.
            native_views = self.http_get(f"{deployment.origin}/development/native-views?view=test", authenticated)
        except Exception as exc:
            raise _transport_error(
                "无法使用 test-actor 加载所选测试实例 的测试页面。", "page", exc, observed
            ) from exc
        html = str(_json_payload(native_views, "test components").get("html") or "")
        match = re.search(r'data-test-workbench-version=["\']([^"\']+)["\']', html)
        fingerprint = match.group(1) if match else ""
        observed["page_fingerprint"] = fingerprint
        if not re.search(r"""<section\b[^>]*\s+id\s*=\s*(["'])wallTestView\1""", html):
            raise DevTargetError(
                "所选测试实例的测试页面缺少 Test 组件。",
                details=observed,
            )

        try:
            identity = _json_payload(
                self.http_get(f"{deployment.origin}/api/me", authenticated),
                "identity",
            )
        except DevTargetError:
            raise
        except Exception as exc:
            raise _transport_error(
                "所选测试实例 无法验证 test-actor 会话。", "identity", exc, observed
            ) from exc
        actor = str(identity.get("username") or "")
        observed["actor"] = actor
        if actor != expected_identity[0]:
            raise DevTargetError(
                "所选测试实例 的会话用户不是 test-actor。", details=observed
            )
        access = identity.get("access")
        access = access if isinstance(access, dict) else {}
        category = access.get("user_category")
        category = category if isinstance(category, str) else ""
        observed["user_category"] = category
        if expected_identity[1] is not None:
            observed["expected_user_category"] = expected_identity[1]
            if category != expected_identity[1]:
                raise DevTargetError("所选测试实例 的会话用户类别与测试配置不符。", details=observed)
            if access.get("status") != "active":
                raise DevTargetError("所选测试实例 的测试用户未处于启用状态。", details=observed)
        identity_deployment = str(identity.get("portal_deployment") or deployment.deployment_id)
        identity_build = str(identity.get("build_id") or actual_build)
        if identity_deployment != deployment.deployment_id or identity_build != actual_build:
            observed.update(
                {"identity_deployment": identity_deployment, "identity_build_id": identity_build}
            )
            error_type = DevTargetError if identity_deployment != deployment.deployment_id else DevBuildMismatch
            raise error_type(
                "test-actor 身份来自另一个 Portal 构建。", details=observed
            )

        return VerifiedDevTarget(
            deployment_id=deployment.deployment_id,
            origin=deployment.origin,
            browser_origin=deployment.browser_origin or deployment.origin,
            expected_build_id=expected_build,
            actual_build_id=actual_build,
            page_fingerprint=fingerprint,
            actor=actor,
            user_category=category,
        )
