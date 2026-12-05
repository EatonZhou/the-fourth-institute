"""Compare the baseline and installed snapshot queries in one read-only transaction."""
import argparse
import ast
import json
from pathlib import Path
import subprocess

from management_common.portal.database import portal_database
from management_portal.permission_system.engine import store


SOURCE = "code/management_portal/permission_system/engine/store.py"


def query(source):
    method = next(node for node in ast.walk(ast.parse(source))
                  if isinstance(node, ast.FunctionDef) and node.name == "_read_snapshot")
    return next(node.value for node in ast.walk(method) if isinstance(node, ast.Constant)
                and isinstance(node.value, str) and node.value.startswith("WITH chosen"))


def state_scans(node):
    return int(node.get("Relation Name") == "state") + sum(state_scans(child) for child in node.get("Plans", ()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--lineage", action="append", default=[])
    args = parser.parse_args()
    old = subprocess.check_output(["git", "-C", args.repository, "show", args.baseline + ":" + SOURCE], text=True)
    new = Path(store.__file__).read_text()
    reader = store.Store(portal_database(schema=store.SCHEMA))
    results = {}
    answers = []
    with reader.database.readonly_snapshot() as conn:
        assert conn.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        for label, source in (("baseline", old), ("candidate", new)):
            stmt = query(source)
            params = (True, "default", "default", args.actor, args.lineage)
            answers.append(tuple(reader.execute(conn, stmt, params).fetchone()))
            plan = reader.execute(conn, "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + stmt, params).fetchone()[0][0]["Plan"]
            results[label] = {"state_scans": state_scans(plan), "shared_hit": plan["Shared Hit Blocks"],
                              "shared_read": plan["Shared Read Blocks"]}
        if answers[0] != answers[1]:
            raise RuntimeError("Snapshot queries returned different permissions or versions")
    print(json.dumps(results))


if __name__ == "__main__":
    main()
