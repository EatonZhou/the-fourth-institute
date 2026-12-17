"""After the database runner cutover, check receipts before retiring them."""
import argparse
from collections import Counter
import json
import re

from management_portal.society_service.script_runs import runtime, store, tasks


def retire(*, apply=False):
    counts = Counter()
    with store.domain().read() as db:
        statuses = dict((r[0], r[1]) for r in db.execute(
            f"SELECT script_run_id,status FROM {tasks.runs()} AS v"))
    for directory in runtime.RUN_ROOT.iterdir():
        name = directory.name
        if not re.fullmatch(r"script_run_[a-f0-9]{24}", name) or directory.is_symlink() or not directory.is_dir():
            continue
        files = {}
        for key in ("runner", "payload", "result"):
            path = directory / (key + ".json")
            if path.is_file() and not path.is_symlink():
                files[key] = path
        if not files:
            continue
        status = statuses.get(name)
        if status in tasks.TERMINAL:
            if "result" in files and json.loads(files["result"].read_bytes())["status"] != status:
                counts["conflict"] += 1
                continue
        elif status == "running" and set(files) == {"runner", "payload"}:
            runner = json.loads(files["runner"].read_bytes())
            payload = json.loads(files["payload"].read_bytes())
            if (runner.get("script_run_id") != name or payload.get("script_run_id") != name
                    or type(runner.get("pid")) is not int or runner["pid"] <= 1):
                counts["conflict"] += 1
                continue
            if apply:
                with store.edit(name) as row:
                    if not row or row["status"] != "running":
                        counts["changed"] += 1
                        continue
                    identity = row.setdefault("identity", {})
                    if "native_process" in identity and not identity["native_process"].get("previous_runner"):
                        counts["conflict"] += 1
                        continue
                    identity["native_process"] = dict(previous_runner=True, pid=runner["pid"], payload=payload)
            # The old process can replace its payload receipt during cleanup.
            # Its result remains consumable until the terminal transaction commits.
            counts["in_flight"] += 1
        else:
            counts["deferred"] += 1
            continue
        for path in files.values():
            if apply:
                path.unlink(missing_ok=True)
            counts["files"] += 1
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(retire(apply=parser.parse_args().apply))
