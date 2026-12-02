"""Retention of immutable runtime packages during account rollouts."""
import os

from management_portal.execution.providers.package_cleanup import candidates


def test_candidates_preserve_live_pending_pinned_fallback_and_sdk(tmp_path):
    for prefix in ("claude-provider", "claude-agent-sdk"):
        for edition in range(1, 9):
            package = tmp_path / f"{prefix}-1.0.{edition}"
            package.mkdir()
            os.utime(package, (edition, edition))
    selected = tmp_path / "claude-provider-1.0.4"
    (selected / "SDK_DIRECTORY").write_text("claude-agent-sdk-1.0.2\n")
    os.utime(selected, (4, 4))
    (tmp_path / "account-data").mkdir()
    (tmp_path / "codex-cli-1.0.0").symlink_to(selected)
    refs = [str(selected / "launcher"), str(tmp_path / "claude-provider-1.0.7")]
    names = {path.name for path in candidates(tmp_path, refs)}
    assert names == {
        "claude-provider-1.0.1", "claude-provider-1.0.2", "claude-provider-1.0.5",
        *{f"claude-agent-sdk-1.0.{n}" for n in (1, 3, 4, 5, 6)},
    }
