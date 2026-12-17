"""One-time Test state migration. Stop old writers before applying or cleaning."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from psycopg.types.json import Jsonb

from management_common.instance.manifest import instance_runtime_root
from ..records import RunRecords, TERMINAL, _team_cleanup_active
from ..storage import DDL, scope_key, store


def _validate(condition, path):
    if not condition:
        raise ValueError(f"测试状态结构无效或与数据库不一致：{path}")


def _object(raw, path):
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise RuntimeError(f"测试状态无法读取：{path}") from exc
    _validate(isinstance(value, dict), path)
    return value


def read_index(path):
    rows = _object(path.read_bytes(), path).get("runs")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError(f"测试运行记录结构无效：{path}")
    return rows


class Legacy:
    """Snapshot only the exact old owner files, never a recursive removal."""
    def __init__(self, runtime, *, cleaning=False):
        self.cleaning = cleaning
        self.files = {}
        self.retained = 0
        self.active = []
        self.rows = {table: {} for table in COLUMNS}
        base = runtime / "test-framework"
        self._directory(base)
        if base.is_dir():
            for root in sorted(base.iterdir()):
                self._directory(root)
                _validate(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", root.name), root)
                self._deployment(root)
        releases = runtime / "test-resource-cleanup"
        self._directory(releases)
        for path in releases.glob("*.json"):
            receipt = self._load(path)
            key = receipt.get("scope_key")
            _validate(key and receipt.get("resource_id") and receipt.get("key")
                      and path.stem == sha256(key.encode()).hexdigest(), path)
            self.rows["release_receipts"][(key,)] = (receipt,)
        for path in releases.glob("*.lock"):
            _validate(re.fullmatch("[0-9a-f]{64}", path.stem), path)
            self._empty(path)
        slots = runtime / "test-slots"
        self._directory(slots)
        for path in slots.glob("*.lock"):
            _validate(re.fullmatch(r"(?:(?:global|pytest|browser|live|tau)-[0-9]+|exclusive-[0-9a-f]{64})",
                                   path.stem), path)
            self._empty(path)

    @staticmethod
    def _directory(path):
        _validate(not path.is_symlink() and (not path.exists() or path.is_dir()), path)

    def _bytes(self, path, *, keep=False):
        _validate(not path.is_symlink() and path.is_file(), path)
        raw = path.read_bytes()
        if keep:
            self.retained += 1
        else:
            self.files[path] = sha256(raw).digest()
        return raw

    def _load(self, path, **options):
        return _object(self._bytes(path, **options), path)

    def _empty(self, path):
        _validate(self._bytes(path) == b"", path)

    def _deployment(self, root):
        index = root / "runs.json"
        details = root / "runs"
        self._directory(details)
        ids = []
        if index.exists() or index.is_symlink():
            data = self._bytes(index)
            ids = [RunRecords._run_id(r.get("run_id")) for r in read_index(index)]
            _validate(len(ids) == len(set(ids)) and index.read_bytes() == data, index)
        paths = {p.stem: p for p in details.glob("*.json")}
        if self.cleaning and not index.exists():
            # Interrupted cleanup may already have unlinked the index. Each
            # remaining detail must match the committed row before deletion.
            ids = sorted(paths)
        _validate(set(ids) == paths.keys(), details)
        for key in ids:
            record = self._load(paths[key])
            _validate(record.get("run_id") == key and record.get("status") and isinstance(record.get("plan"), dict),
                      paths[key])
            if record["status"] not in TERMINAL or _team_cleanup_active(record):
                self.active.append(key)
            self.rows["runs"][(root.name, key)] = (record, RunRecords._index_entry(record))
        mapping = root / "tau-residents.json"
        if mapping.exists() or mapping.is_symlink():
            assignments = self._load(mapping).get("assignments")
            _validate(isinstance(assignments, dict), mapping)
            for module, item in assignments.items():
                _validate(isinstance(item, dict) and module and item.get("module_id") == module
                          and item.get("slot_id") and item.get("actor"), mapping)
                self.rows["tau_assignments"][(root.name, item["actor"], module)] = (item,)
        for path in (root / "runs.lock", root / "tau-residents.lock"):
            if path.exists() or path.is_symlink():
                self._empty(path)
        artifacts = root / "run-artifacts"
        self._directory(artifacts)
        for key in ids:
            run = artifacts / key
            self._directory(run)
            lock = run / "executor.lock"
            if lock.exists() or lock.is_symlink():
                self._empty(lock)
            if not run.exists():
                continue
            report = json.dumps(self.rows["runs"][(root.name, key)][0])
            for group in run.iterdir():
                if not group.is_dir() or group.is_symlink():
                    continue
                for directory in group.iterdir():
                    if not directory.is_dir() or directory.is_symlink():
                        continue
                    if group.name == "team-cleanup":
                        path = directory / "team-cleanup.json"
                        if path.exists() or path.is_symlink():
                            value = self._load(path, keep=path.name in report)
                            _validate(value.get("run_id") == key and value.get("module_id") == directory.name
                                      and isinstance(value.get("teams"), dict), path)
                            scope, owner, run_id = scope_key(directory)
                            self.rows["team_cleanup"][(scope,)] = (owner, run_id, value)
                    elif group.name.startswith("module-"):
                        self._case(directory, report)

    def _case(self, directory, report):
        values = []
        for name in ("tau-invocation.json", "framework-helper-cleanup.json",
                     "framework-helper-cleanup.before-recovery.json"):
            path = directory / name
            if path.exists() or path.is_symlink():
                value = self._load(path, keep=name in report)
                if not values:
                    _validate(isinstance(value.get("handle"), dict) and isinstance(value.get("safe_to_cleanup"), bool), path)
                else:
                    _validate(isinstance(value.get("complete"), bool), path)
                values.append(value)
            else:
                values.append(None)
        if any(values):
            scope, deployment, run_id = scope_key(directory)
            self.rows["case_state"][(scope,)] = (deployment, run_id, *values)

    def unchanged(self):
        for path, digest in self.files.items():
            _validate(not path.is_symlink() and path.is_file() and sha256(path.read_bytes()).digest() == digest, path)


# Ordered by foreign key dependency. The first n columns constitute the key.
COLUMNS = {
    "runs": (2, "deployment,run_id,record,summary"),
    "tau_assignments": (3, "deployment,actor,module_id,assignment"),
    "team_cleanup": (1, "scope_id,deployment,run_id,state"),
    "case_state": (1, "scope_id,deployment,run_id,checkpoint,cleanup,original_cleanup"),
    "release_receipts": (1, "scope_key,receipt"),
}


def reconcile(connection, source, mode):
    inserted = 0
    for table, (n, columns) in COLUMNS.items():
        expected = source.rows[table]
        if not expected:
            continue
        # PostgreSQL must be able to represent every legacy JSON value.
        connection.execute("SELECT %s::jsonb IS NOT NULL", (Jsonb(list(expected.values())),))
        installed = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]
        existing = {}
        if installed:
            existing = {tuple(row)[:n]: tuple(row)[n:] for row in connection.execute(f"SELECT {columns} FROM {table}")}
        for key in expected.keys() & existing.keys():
            actual, original = existing[key], expected[key]
            if mode == "cleanup" and source.cleaning and table == "case_state":
                # Some files of this case might already have been removed.
                _validate(all(value is None or value == found for value, found in zip(original, actual)), table)
            else:
                _validate(actual == original, table)
        missing = [(*key, *values) for key, values in expected.items() if key not in existing]
        if not missing:
            continue
        _validate(mode != "cleanup", table)
        if mode == "apply":
            params = ",".join(["%s"] * len(columns.split(",")))
            connection.executemany(f"INSERT INTO {table} ({columns}) VALUES ({params})", [
                tuple(Jsonb(v) if isinstance(v, dict) else v for v in row) for row in missing
            ])
        inserted += len(missing)
    return inserted


def migrate(runtime: Path, mode: str):
    db = store().database
    if mode == "check":
        with db.transaction() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            source = Legacy(runtime)
            count = reconcile(connection, source, mode)
    else:
        if mode not in ("apply", "cleanup"):
            raise ValueError(mode)
        with db.install_schema() if mode == "apply" else db.transaction() as connection:
            if mode == "apply":
                connection.executescript(DDL)
            connection.execute("LOCK TABLE runs, tau_assignments, case_state, team_cleanup, release_receipts IN EXCLUSIVE MODE NOWAIT")
            source = Legacy(runtime, cleaning=mode == "cleanup")
            _validate(not source.active, "请先排空旧执行器和清理任务")
            count = reconcile(connection, source, mode)
            if mode == "apply":
                reconcile(connection, source, "cleanup")
            source.unchanged()
            if mode == "cleanup":
                # Remove details last, after their index. No browser files, logs, credentials,
                # fixtures, evidence directories or cited attachments are swept.
                for path in sorted(source.files, key=lambda p: (p.parent.name == "runs", p.name == "runs.json")):
                    path.unlink()
                for path in [*runtime.glob("test-framework/*/runs"), runtime / "test-slots",
                             runtime / "test-resource-cleanup"]:
                    if path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
                        path.rmdir()
    return {"mode": mode, **{k: len(v) for k, v in source.rows.items()}, "active": source.active,
            "missing_before": count, "legacy_files": len(source.files), "retained_evidence": source.retained}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "apply", "cleanup"), default="check", nargs="?")
    parser.add_argument("--offline", action="store_true", help="all old writers and executors have stopped")
    options = parser.parse_args()
    if options.mode != "check" and not options.offline:
        parser.error("apply and cleanup require --offline")
    print(json.dumps(migrate(instance_runtime_root(), options.mode)))
