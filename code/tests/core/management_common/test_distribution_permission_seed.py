"""Minimal seed contains no source-site grants; installed rules come from code.

:module: security.identity-access
:design: decision_b820faf42218
"""
import json
from pathlib import Path
from management_common.instance_seed import SQL
from management_portal.permission_system.scheme import repository
from tests.fixtures.published_seed import published_seed


def test_minimal_seed_keeps_canonical_permissions_without_source_grants():
    with published_seed(Path(__file__).resolve().parents[4]) as seed:
        assert (seed / 'database/distribution.sql').read_text() == SQL
        manifest = json.loads((seed / 'manifest.json').read_text())['engineering']
        resolution = manifest['feature_resolution']
        assert 'permission_system' in resolution['included_features']
        support = resolution['states']['permission_system']
        assert support['included'] and support['readiness'] == 'ready'
        assert support['kind'] == 'code_support' and support['default_enabled'] is True
        # The seed ships permission support. The running instance owns its switch.
        assert all(action['id'] != 'permission_system' for action in resolution['initialization']['actions'])
    builtin = json.loads((repository.BUILTIN_DIRECTORY / 'default.json').read_text())
    assert 'UpdateMailboxItem' in builtin['instructions']
    assert not {'PinMailboxItem', 'MarkMailboxItemRead'} & builtin['instructions'].keys()
