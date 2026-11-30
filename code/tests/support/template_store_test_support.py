"""Shared test fixtures for template store."""

import pytest
from tests.support.permission_test_support import permissions as permissions  # noqa: F401


@pytest.fixture
def users(permissions):
    # The shipped default grants everyone public admin. Exercise the narrower
    # contributor policy too, without changing the site's existing scheme.
    from copy import deepcopy
    from tests.support.permission_test_support import ACTIVE_COPY
    rules = deepcopy(permissions.implementation.schemes.get(ACTIVE_COPY)['rules'])
    next(row for row in rules['entries'] if row.get('id') == 'everyone_manages_public')['a'] = '@contributor'
    permissions.implementation.manage('UpdatePermissionScheme', {'scheme_id':ACTIVE_COPY,'rules':rules}, actor='portal', enforce=False, collect_facts=lambda: [])
    permissions.users('store-author','store-reader','store-admin')
    permissions.administrator('store-admin')
