"""Native Family input observation must not load message bodies or routing history."""
import pytest

from management_portal.society_service.family import maintenance_store
from tests.core.society_service.test_family_input_duties import db, jobs  # noqa: F401


@pytest.mark.parametrize("state", ["queued", "running", "failed", "cancelled"])
def test_incomplete_input_needs_no_message_or_ref(db, state):
    statements = []
    class TracedConnection:
        raw = db
        def execute(self, statement, args):
            statements.append(statement.lower())
            return db.execute(statement, args)
    maintenance_store.observe(TracedConnection(), "resident_0", "original", state)
    assert bool(statements) == (state != "running")
    assert all("conversation_messages" not in sql and "business_ref" not in sql for sql in statements)
    assert db.execute(f"SELECT count(*) AS n FROM {jobs.table()} WHERE kind=%s AND subject=%s AND payload->'key'->>3='review'", (jobs.DUTY, "fbi_0")).fetchone()["n"] == 0
