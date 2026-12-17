"""Run with python -m scripts.migrate_paper_metadata. Pause writers for apply and cleanup."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from psycopg.types.json import Jsonb

from management_common.instance.locations import located_path
from management_common.location_records import stored_record
from management_portal.features.paper import metadata, state_store
from management_portal.features.paper.store import PAPER_STORE
from management_portal.resources.registry_store import get_registry_store


def check(ok, message):
    if not ok:
        raise ValueError(message)


def decode(data, source):
    try:
        result = json.loads(data)
        check("\\u0000" not in json.dumps(result, allow_nan=False), "NUL in " + str(source))
        return result
    except ValueError as exc:
        raise ValueError(f"Invalid Paper metadata {source}: {exc}") from exc


def safe(path, root):
    check(path.is_relative_to(root) and path.resolve() == root.resolve() / path.relative_to(root),
          f"Refusing redirected source {path}")
    check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
          f"Not an exclusive regular file {path}")
    return path.read_bytes()


def migrate(root, registrations, mode="check"):
    """Never overwrite divergent rows. Cleanup is a separate verified operation."""
    check(mode in {"check", "apply", "cleanup"}, "Invalid mode")
    check((root / "items").is_dir(), "Missing Paper items root")
    counts, candidates = Counter(), {}
    library = metadata.location(root)
    owners = {Path(located_path(v["directories"][0]["path"])): k for k, v in registrations.items()}
    check(len(owners) == len(registrations), "Duplicate Paper directories")
    check(all(d.is_relative_to(root / "items") and d.is_dir() for d in owners), "Registered Paper outside library or missing")
    db = state_store.database()
    if mode == "apply":
        state_store.install()
    with db.transaction() as conn:
        if mode in {"check", "cleanup"}:
            # Legacy writers must be stopped. Compare to one committed snapshot
            # without blocking new database writers during slow disk scans.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        else:
            conn.execute("LOCK TABLE manifests,package_metadata,catalog_cache IN SHARE ROW EXCLUSIVE MODE")
        installed = bool(conn.execute("SELECT to_regclass('manifests')").fetchone()[0])
        check(installed or mode != "cleanup", "Apply before cleanup")

        def mark(path, data):
            candidates[path] = sha256(data).digest()

        def put(kind, target, value, source, data):
            loc = target if kind == "cache" else metadata.location(target)
            if kind == "manifest":
                params = (library, loc, value["paper_id"], Jsonb(stored_record(value)))
                read = "SELECT library=%s AND location=%s AND paper_id=%s AND document=%s FROM manifests WHERE location=%s OR (library=%s AND paper_id=%s)"
                keys = (loc, library, value["paper_id"])
                insert = "INSERT INTO manifests(library,location,paper_id,document) VALUES (%s,%s,%s,%s)"
            elif kind == "cache":
                params = (loc, Jsonb(value))
                read = "SELECT location=%s AND document=%s FROM catalog_cache WHERE location=%s"
                keys = (loc,)
                insert = "INSERT INTO catalog_cache(location,document,updated_at) VALUES (%s,%s,to_timestamp(%s))"
            else:
                params = (kind, loc, Jsonb(stored_record(value)))
                read = "SELECT kind=%s AND location=%s AND document=%s FROM package_metadata WHERE kind=%s AND location=%s"
                keys = (kind, loc)
                insert = "INSERT INTO package_metadata(kind,location,document) VALUES (%s,%s,%s)"
            if installed:
                rows = conn.execute(read, params + keys).fetchall()
                if not rows and mode == "apply":
                    conn.execute(insert, params + ((source.stat().st_mtime,) if kind == "cache" else ()))
                    rows = conn.execute(read, params + keys).fetchall()
                if rows or mode != "check":
                    check(len(rows) == 1 and rows[0][0], f"Missing or conflicting PostgreSQL row for {source}")
            mark(source, data)
            counts[kind] += 1

        for directory, identity in owners.items():
            check(re.fullmatch("paper_[0-9a-f]{12}", identity), f"Invalid identity {identity}")
            path = directory / "manifest.json"
            if path.exists():
                data = safe(path, root)
                doc = decode(data, path)
                check(doc.get("paper_id") == identity and doc.get("schema") in
                      ("dirtybase.paper.v1", "tfi.paper.v1", "tfi.paper"), f"Invalid manifest {path}")
                check(isinstance(doc.get("fingerprints", []), list), f"Invalid fingerprints {path}")
                doc.update(schema="tfi.paper", root=str(directory))
                for key in ("refs", "figures"):
                    doc.get("files", {}).pop(key, None)
                put("manifest", directory, doc, path, data)
            else:
                check(installed and conn.execute("SELECT 1 FROM manifests WHERE library=%s AND location=%s AND paper_id=%s",
                      (library, metadata.location(directory), identity)).fetchone(), f"Missing manifest {path}")
                counts["already_migrated"] += 1
            for intent in directory.glob("exp.md.exp-adopted-*.json"):
                if re.fullmatch(r"exp[.]md[.]exp-adopted-[a-f0-9]{24}[.]json", intent.name):
                    data = safe(intent, root)
                    value = decode(data, intent)
                    check(value.get("source", {}).get("paper_id") == identity, f"Invalid adoption {intent}")
                    put(intent.stem.removeprefix("exp.md."), directory, value, intent, data)
            for kind, relative in (("refs", "refs/references.json"), ("figures", "figures/figures.json"),
                                   ("usage", "summary.usage.json"), ("usage", "analysis.usage.json"),
                                   ("usage", "exp.usage.json")):
                path = directory / relative
                if not path.exists():
                    continue
                data = safe(path, root)
                value = decode(data, path)
                check(isinstance(value, dict if kind == "usage" else list), f"Invalid {kind} {path}")
                target = directory if kind != "usage" else directory / (relative.split(".")[0] + ".md")
                if kind == "figures":
                    clean_receipts(directory, value, root, mark, counts)
                put(kind, target, value, path, data)
            for relative in ("figures/figures.json.lock", "figures/extraction.lock"):
                lock = directory / relative
                if lock.exists() and safe(lock, root) == b"":
                    mark(lock, b"")
                    counts["empty_lock"] += 1

        for path in (root / "items").glob("*/*/manifest.json"):
            check(path.parent in owners, f"Unregistered Paper package {path.parent}")
        for path in (root / "_incoming/registration-drafts").glob("paper-upload-*/draft.json"):
            data = safe(path, root)
            value = decode(data, path)
            check(value.get("upload_id") == path.parent.name and
                  re.fullmatch("paper-upload-[a-f0-9]{12}", path.parent.name), f"Invalid draft {path}")
            put("draft", path.parent, value, path, data)
            for name in ("admission.lock", "draft.lock"):
                lock = path.with_name(name)
                if lock.exists() and safe(lock, root) == b"":
                    mark(lock, b"")
                    counts["empty_lock"] += 1
        catalog = root / "_index/ccf_catalog_v7.json"
        caches = {catalog: "catalog:v7"} if catalog.exists() else {}
        for name in ("refresh", "retry"):
            report = root / "_work/ccf_dblp" / (name + "-report.json")
            if report.exists():
                caches[report] = "report:" + name
        for path in (root / "_work/ccf_dblp").glob("*/*.json"):
            if (path.parent.name == "_enrichment" and re.search(r"-[a-f0-9]{14}\.json$", path.name)
                    or re.fullmatch(r"(years|papers[-_].+)\.json", path.name)):
                caches[path] = ("enrichment:" + path.stem if path.parent.name == "_enrichment"
                                else f"dblp:{path.parent.name}:{path.stem}")
        for path, key in caches.items():
            data = safe(path, root)
            put("cache", key, decode(data, path), path, data)
            lock = path.with_suffix(".lock")
            if lock.exists() and safe(lock, root) == b"":
                mark(lock, b"")
                counts["empty_lock"] += 1
        for name in ("fingerprints.json", "manifests.json"):
            path = root / "_index" / name
            if path.exists():
                data = safe(path, root)
                check(isinstance(decode(data, path), dict), f"Invalid generated index {path}")
                mark(path, data)
                counts["index"] += 1

        counts["eligible"] = len(candidates)
        if mode == "cleanup":
            # Only committed data can reach this branch. Recheck the bytes and
            # path immediately before unlink. Interrupted cleanup can be resumed.
            # Remove source documents before dependent receipts. No intermediate
            # state can reinterpret a missing receipt as a changed document.
            for path, digest in sorted(candidates.items(), key=lambda pair: pair[0].name.endswith(".events.jsonl")):
                check(sha256(safe(path, root)).digest() == digest, f"Changed during cleanup {path}")
                path.unlink()
                counts["removed"] += 1
    return dict(counts)


def clean_receipts(directory, figures, root, mark, counts):
    """Only discard exact copies of invocation facts present in the figure record."""
    for path in (directory / "runs").glob("figure_*.events.jsonl"):
        if not re.fullmatch(r"figure_[\w-]+_[0-9a-f]{8}\.events\.jsonl", path.name):
            continue
        data = safe(path, root)
        stderr = path.with_name(path.name.removesuffix(".events.jsonl") + ".stderr.txt")
        if stderr.exists() and safe(stderr, root) == b"":
            mark(stderr, b"")
            counts["empty_stderr"] += 1
        try:
            receipt = json.loads(data)
        except ValueError:
            receipt = None
        copied = False
        for figure in figures:
            for item in (figure, *(figure.get("generated") or [])):
                for usage in (item.get("usage"), item.get("explanation_usage")):
                    # Older installations stored former absolute mount points.
                    # Never follow those links: inspect only this registered package.
                    if not isinstance(usage, dict) or not str(usage.get("events_path")).endswith("/runs/" + path.name):
                        continue
                    if isinstance(receipt, dict) and receipt.get("resident_id") and all(
                            key in usage and usage[key] == value for key, value in receipt.items()):
                        copied = True
                        usage.pop("events_path")
                    if str(usage.get("stderr_path")).endswith("/runs/" + stderr.name) and (
                            not stderr.exists() or not stderr.stat().st_size):
                        usage.pop("stderr_path")
        if copied:
            mark(path, data)
            counts["duplicate_receipt"] += 1
        else:
            counts["retained_event_history"] += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "apply", "cleanup"), default="check", nargs="?")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    if args.mode != "check" and not args.writers_stopped:
        parser.error("Pause writers, then pass --writers-stopped")
    _, registrations = get_registry_store().snapshot("paper")
    print(json.dumps(migrate(PAPER_STORE.root, registrations, args.mode), sort_keys=True))


if __name__ == "__main__":
    main()
