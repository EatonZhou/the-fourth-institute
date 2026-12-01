"""Native Family input observation must not load message bodies or routing history."""
import pytest

from management_portal.society_service.family import maintenance_store
from tests.core.society_service.test_family_input_duties import db


@pytest.mark.parametrize("state", ["queued", "running", "failed", "cancelled"])
def test_incomplete_input_needs_no_message_or_ref(db, state):
    statements = []
    class TracedConnection:
        def execute(self, statement, args):
            statements.append(statement.lower())
            return db.execute(statement, args)
    maintenance_store.observe(TracedConnection(), "resident_0", "original", state)
    assert statements
    assert all("conversation_messages" not in sql and "business_ref" not in sql for sql in statements)
    assert db.execute("SELECT count(*) AS n FROM family_input_duties WHERE kind='review'").fetchone()["n"] == 0
