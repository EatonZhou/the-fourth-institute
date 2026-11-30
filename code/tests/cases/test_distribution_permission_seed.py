"""Minimal seed contains no source-site grants; installed rules come from code.

:module: security.identity-access
:design: decision_b820faf42218
"""
import json
from pathlib import Path
from management_common.instance_seed import SQL
from management_portal.permission_system.scheme import repository
from tests.cases.fixtures.published_seed import published_seed


def test_minimal_seed_keeps_canonical_permissions_without_source_grants():
    with published_seed(Path(__file__).resolve().parents[3]) as seed:
        assert (seed / 'database/distribution.sql').read_text() == SQL
        manifest = json.loads((seed / 'manifest.json').read_text())['engineering']
        action, = [a for a in manifest['feature_resolution']['initialization']['actions']
                   if a['id'] == 'permission_system']
        assert action['adapter'] == 'permission_setting' and action['effective_enabled']
    builtin = json.loads((repository.BUILTIN_DIRECTORY / 'default.json').read_text())
    assert 'UpdateMailboxItem' in builtin['instructions']
    assert not {'PinMailboxItem', 'MarkMailboxItemRead'} & builtin['instructions'].keys()
