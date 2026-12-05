"""Install the subagent trace change trigger in the selected instance."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.portal.database import portal_database
from management_common.postgres.database import row_values
from management_common.state import changes
from management_portal.execution.state import SUBAGENT_STEPS


def install():
    db = portal_database(schema="agent")
    with db.transaction() as connection:
        relations = [db.schema + ".sequences", db.schema + ".agents", changes.schema() + ".changes"]
        for relation in relations:
            if not row_values(connection.execute("SELECT to_regclass(%s)", (relation,)).fetchone())[0]:
                raise RuntimeError("Missing prerequisite relation " + relation)
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (db.schema + ":subagent-steps",))
        for statement in changes.source_ddl(db.schema, SUBAGENT_STEPS):
            connection.execute(statement)
        enabled, deferred = row_values(connection.execute(
            "SELECT tgenabled,tginitdeferred FROM pg_trigger WHERE tgrelid=to_regclass(%s) AND tgname=%s",
            (relations[0], SUBAGENT_STEPS.name)).fetchone())
        if enabled != "O" or not deferred:
            raise RuntimeError("Subagent steps trigger is not enabled and deferred")


if __name__ == "__main__":
    install()
