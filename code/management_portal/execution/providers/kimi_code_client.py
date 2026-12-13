"""Select the Kimi client matching the installed account runtime."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .kimi_settings import DEFAULT_HOME, DEFAULT_MODEL as DEFAULT_MODEL, settings
from .kimi_http_client import (
    DEFAULT_POLL_SECONDS,
    SNAPSHOT_RECOVERY_SECONDS as SNAPSHOT_RECOVERY_SECONDS,
    KimiCodeClient,
    KimiCodeDetached as KimiCodeDetached,
    KimiCodeError as KimiCodeError,
    KimiCodeObservationLost as KimiCodeObservationLost,
    KimiCodeTurnFailed as KimiCodeTurnFailed,
    KimiCodeTurnResult as KimiCodeTurnResult,
    KimiCodeUnavailable as KimiCodeUnavailable,
    credential_paths as credential_paths,
    default_base_url,
)


def runtime_client(runtime_root, *args, **kwargs):
    """Select the wire client for the executable serving this account or probe."""
    from .kimi.runtime_patch import package_directory

    manifest = package_directory(runtime_root) / "package.json"
    if manifest.is_file():
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        if version == "2.5.3":
            from .kimi_transcript_client import KimiTranscriptClient
            from .session_features import MARKER
            return KimiTranscriptClient(*args, native_questions=(Path(runtime_root) / MARKER).is_file(), **kwargs)
    return KimiCodeClient(*args, **kwargs)


_CLIENT: KimiCodeClient | None = None
_CLIENT_ROOT: Path | None = None
_CLIENT_LOCK = threading.Lock()


def shared_client() -> KimiCodeClient:
    from management_common.code_environment import provider_entry
    global _CLIENT, _CLIENT_ROOT
    with _CLIENT_LOCK:
        root = provider_entry("kimi_runtime_current").resolve()
        if _CLIENT is None or _CLIENT_ROOT != root:
            _CLIENT = runtime_client(
                root,
                default_base_url(),
                float(settings().get("poll_seconds", DEFAULT_POLL_SECONDS)),
                DEFAULT_HOME / "server" / "events",
            )
            _CLIENT_ROOT = root
        return _CLIENT
