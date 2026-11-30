"""
:module: workflow.repository
"""
from __future__ import annotations

from tests.support.repo_credentials_backend_test_support import _paths, exercise_encrypted_repository_credentials
import json
import os
import subprocess
from pathlib import Path
import pytest

from management_portal.resources.git import credentials_backend as repo_credentials_backend




def test_repo_credentials_are_encrypted_and_isolated_by_portal_user(
    tmp_path: Path,
) -> None:
    '仓库凭证加密保存并按 Portal 用户隔离，可标为失效、替换和删除'
    return exercise_encrypted_repository_credentials(tmp_path)




def test_git_credential_helper_reads_only_private_matching_material(
    tmp_path: Path,
) -> None:
    """git 凭证助手只对主机匹配且权限为 600 的凭证文件给出账号密码"""
    material = tmp_path / "material.json"
    material.write_text(
        json.dumps(
            {
                "protocol": "https",
                "host": "github.com",
                "username": "octocat",
                "secret": "fixture-token",
            }
        ),
        encoding="utf-8",
    )
    material.chmod(0o600)
    helper = (
        (Path(__file__).resolve().parents[3] / 'management_portal/resources/git/git_credential_portal.py')
    )
    environment = {
        **os.environ,
        "PORTAL_GIT_CREDENTIAL_FILE": str(material),
    }

    matched = subprocess.run(
        [str(helper), "get"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=True,
        env=environment,
    )
    assert "username=octocat" in matched.stdout
    assert "password=fixture-token" in matched.stdout

    mismatched = subprocess.run(
        [str(helper), "get"],
        input="protocol=https\nhost=gitee.com\n\n",
        text=True,
        capture_output=True,
        check=True,
        env=environment,
    )
    assert mismatched.stdout.strip() == "quit=true"

    material.chmod(0o644)
    insecure = subprocess.run(
        [str(helper), "get"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=True,
        env=environment,
    )
    assert insecure.stdout.strip() == "quit=true"


@pytest.mark.parametrize("tag", [None, "archive.git-credential.v9"])
def test_authenticated_credential_read_does_not_depend_on_label(tmp_path, tag):
    backend = repo_credentials_backend
    root, key_path = _paths(tmp_path)
    context = {"protocol": "https", "host": "example.test", "username": "fixture"}
    saved = backend.save_credential("alice", context, username="fixture", secret="synthetic-token", root=root, key_path=key_path)
    path = backend._record_path("alice", saved["credential_id"], root)
    cipher = backend._fernet(key_path, create=False)
    record = json.loads(cipher.decrypt(path.read_bytes()))
    record.pop("schema")
    if tag is not None:
        record["schema"] = tag
    backend._write_record(path, record, cipher)
    frozen = path.read_bytes()
    assert backend.find_credential("alice", context, root=root, key_path=key_path) == record
    assert backend.find_credential("bob", context, root=root, key_path=key_path) is None
    assert path.read_bytes() == frozen

    backend._write_record(path, {**record, "secret": {"unexpected": True}}, cipher)
    with pytest.raises(backend.RepoCredentialStoreError, match="structure"):
        backend.find_credential("alice", context, root=root, key_path=key_path)
