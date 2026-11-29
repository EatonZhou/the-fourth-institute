"""Install the public permission seed through the current owner, preserving its grants.

:module: security.identity-access
:design: decision_b820faf42218
"""
import json
from pathlib import Path

from management_portal.permission_system.engine.store import Store
from management_portal.permission_system.scheme import repository
from management_portal.permission_system.scheme.compiler import rules_digest


def test_full_permission_seed_has_a_canonical_mailbox_basis():
    seed = Path(__file__).resolve().parents[3] / "instance/example_instance/seed/database/distribution.sql"
    store = Store()
    statements = [line.replace('INSERT INTO "permission".', f'INSERT INTO "{store.schema}".', 1)
                  for line in seed.read_text().splitlines()
                  if line.startswith('INSERT INTO "permission".')]
    assert len(statements) > 1
    with store.transaction() as connection:
        connection.executescript("\n".join(statements))
    before = store.instance()
    builtin = json.loads((repository.BUILTIN_DIRECTORY / 'default.json').read_text())
    basis = store.basis()
    assert basis['instructions']['UpdateMailboxItem'] == builtin['instructions']['UpdateMailboxItem']
    assert not {'PinMailboxItem', 'MarkMailboxItemRead'} & basis['instructions'].keys()
    original_entries = basis['entries']
    original_trees = basis['trees']
    repository.Schemes(store)
    after = store.instance()
    assert after['generated_at'] == before['generated_at']
    assert after['rules_digest'] == rules_digest(store.basis())
    assert store.basis()['entries'] == original_entries
    assert store.basis()['trees'] == original_trees
    repository.Schemes(store)
    assert store.instance() == after
