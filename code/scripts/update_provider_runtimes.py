#!/usr/bin/env python3
"""Check provider updates from a System Lineage script or a manual request."""


import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_portal.execution.provider_updates import (
    register_migrations, run_update_pass,
)
from management_common.instance_manifest import instance_runtime_root
from scripts.provider_model_catalog_sync import run as sync_model_catalogs
from management_portal.execution.provider_activation_jobs import (
    _watch_pending, _start_job,
)


def main(arguments):
    if arguments[:1] == ["--register-migrations"]:
        import argparse
        parser = argparse.ArgumentParser(description="Register selected provider migrations")
        parser.add_argument("--release", action="append", nargs="+", default=[], metavar="PROVIDER_OR_VERSION")
        parser.add_argument("--claude-account", action="append", default=[])
        parser.add_argument("--review", action="append", default=[], help="Record a release awaiting an operator decision")
        args = parser.parse_args(arguments[1:])
        if any(len(item) < 2 for item in args.release):
            parser.error("--release requires a provider and its upstream version(s)")
        versions = {provider: tuple(values) for provider, *values in args.release}
        if not (versions or args.claude_account) or not set(args.review) <= versions.keys():
            parser.error("Specify a release or account; each review must name a supplied release")
        result = register_migrations(versions, args.claude_account, review=args.review)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return int(bool(result["errors"]))
    if arguments == ["--sync-model-catalogs"]:
        result = sync_model_catalogs()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
        return 0 if result["status"] in {"ok", "skipped"} else 1
    if arguments == ["--activate-pending"]:
        return _watch_pending()
    if not arguments:
        # A Resident's command belongs to its native account service cgroup.
        # The service being upgraded must not kill its own updater midway.
        unit = _start_job("--run-update")
        print(json.dumps({"accepted": True, "unit": unit,
            "result_path": str(instance_runtime_root() / "provider-update-result.json")}, sort_keys=True), flush=True)
        return 0
    lineage_run = arguments == ["--lineage-update"]
    if not lineage_run and arguments != ["--run-update"]:
        raise SystemExit("Usage: update_provider_runtimes.py [--activate-pending|--lineage-update|--sync-model-catalogs]")
    result = run_update_pass()
    if lineage_run:
        result["model_catalogs"] = sync_model_catalogs()
    catalog_failed = result.get("model_catalogs", {}).get("status") in {"failed", "partial"}
    path = instance_runtime_root() / "provider-update-result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"finished_at": time.time(), **result}, ensure_ascii=False, sort_keys=True) + "\n")
    temporary.replace(path)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    if result.get("pending") or result.get("busy"):
        if lineage_run:
            # RunScript already owns an independent process. Keep its daily
            # check finite; waiting for idle providers belongs to the watcher.
            _start_job("--activate-pending")
            return 1 if result.get("errors") or result.get("busy") or catalog_failed else 0
        return _watch_pending()
    return 1 if result.get("errors") or catalog_failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
