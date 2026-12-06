"""Published snapshot/engineering content with real isolated PostgreSQL writes.

:module: platform.core
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from management_portal.resources import tool_store
from management_portal.resources.providers.tool import install_portal_tools, module_definitions
from scripts.portal_content_install import install_published_content, install_engineering_content
from tests.support.published_tool_test_support import engineering_tool_bundle, published_content_child_database


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, text=True, capture_output=True).stdout.strip()


def test_committed_source_ignores_dirty_tree_and_retry_preserves_identity(engineering_tool_bundle, published_content_child_database):
    root = engineering_tool_bundle.parent
    git(root, 'init', '-b', 'main')
    git(root, 'config', 'user.email', 'fixture@localhost')
    git(root, 'config', 'user.name', 'Fixture')
    git(root, 'add', 'code')
    git(root, 'commit', '-m', 'published fixture')
    commit = git(root, 'rev-parse', 'HEAD')
    gateway = root / 'code/management_portal/resources/tool_gateway.py'
    original = gateway.read_text()
    # A genuinely dirty declaration module would fail if the live checkout were imported.
    gateway.write_text("raise AssertionError('unpublished source executed')\n")
    def install(reference):
        return install_published_content(root, reference, instance_root=os.environ['PORTAL_INSTANCE_ROOT'], python=sys.executable)
    first = install(commit)
    assert first['source']['commit'] == commit
    original_tools = first['owners']['tools']
    assert original_tools['tools']['builtin:hatg_instruction'].startswith('tool_')
    before = tool_store.get_tool_store().documents('tool')
    assert install(commit) == first
    assert tool_store.get_tool_store().documents('tool') == before
    gateway.write_text(original + '\n_original = builtin_tool_definitions\ndef builtin_tool_definitions():\n'
                       '    values = _original()\n    values["builtin:pulse"]["description"] = "Published update"\n    return values\n')
    git(root, 'add', 'code'); git(root, 'commit', '-m', 'published update')
    updated = install(git(root, 'rev-parse', 'HEAD'))
    updated_tools = updated['owners']['tools']
    assert updated_tools['tools'] == original_tools['tools']
    assert updated_tools['versions']['builtin:pulse'] == original_tools['versions']['builtin:pulse'] + 1
    assert tool_store.get_tool_by_key('builtin:pulse')['description'] == 'Published update'
    with pytest.raises(ValueError, match='current Release HEAD'):
        install(commit)
    assert install(git(root, 'rev-parse', 'HEAD')) == updated


def test_engineering_tampering_refused_before_database_write(engineering_tool_bundle):
    code = engineering_tool_bundle.parent / 'code/management_portal/resources/tool_gateway.py'
    code.write_text(code.read_text() + '\n# tampered\n')
    with pytest.raises(ValueError, match='checksum mismatch'):
        install_engineering_content(engineering_tool_bundle, os.environ['PORTAL_INSTANCE_ROOT'])
    assert tool_store.list_tools() == []


def test_owner_write_failure_rolls_back_and_retry(monkeypatch):
    definitions = module_definitions()
    from management_portal.resources.tool_storage import ToolWriter
    original = ToolWriter.put
    count = 0
    def fail(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            raise RuntimeError('second tool write failed')
        return original(*args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(ToolWriter, 'put', fail)
        with pytest.raises(RuntimeError, match='second tool write'):
            install_portal_tools(definitions)
    assert tool_store.list_tools() == []
    assert tool_store.get_tool_store().documents('tool') == {}
    installed = install_portal_tools(definitions)
    assert installed and all(row['version'] == 1 for row in installed.values())
    assert install_portal_tools(definitions) == installed


def test_publication_keeps_user_edits_and_does_not_restore_deleted_tool():
    from tests.support.tool_resource_test_support import FIELDS
    identity = 'tool_0123456789ab'
    tool_store.register_tool(FIELDS, resource_id=identity, actor='alice')
    edited = tool_store.update_tool(identity, {'description': 'user edit', 'expected_version': '1'}, actor='alice')
    install_portal_tools(module_definitions())
    assert tool_store.get_tool(identity) == edited
    tool_store.unregister_tool(identity, actor='alice')
    before = tool_store.get_tool_store().documents('tool')
    install_portal_tools(module_definitions())
    with pytest.raises(KeyError):
        tool_store.get_tool(identity)
    assert tool_store.get_tool_store().documents('tool') == before
