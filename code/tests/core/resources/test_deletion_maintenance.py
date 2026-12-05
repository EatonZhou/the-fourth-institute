"""Owner maintenance against a disposable PostgreSQL schema and an isolated runtime."""
import fcntl

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.state import deletions
from management_common.tasks import schema as tasks
from management_common.tasks.kinds import cleanup_kind
from scripts import backfill_deletion_timestamps as timestamps
from scripts import retire_ui_association_locks as locks
from tests.support.feature_storage_installation_support import configured, runtime


def test_backfill_preview_rollback_conflicts_and_replay(configured):
    with psycopg.connect(configured.database_url, row_factory=dict_row) as db:
        registry = _database_schema("resource_registry")
        archive = registry + "_archive"
        for name in (registry, archive):
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        deletions.initialize(db)
        db.execute(f"CREATE SCHEMA {tasks.schema()}")
        tasks.install_schema(db)
        snapshot = sql.Identifier(archive, "deleted_identities")
        db.execute(sql.SQL("CREATE TABLE {} AS SELECT * FROM {}").format(snapshot, sql.SQL(deletions.table())))
        stamp = "2024-09-01T10:02:03Z"
        ids = ("ok", "legacy", "conflict", "other-generation", "archive-only")
        for rid in ids:
            cause = "legacy-deletion:" + rid
            db.execute(f"INSERT INTO {deletions.table()}(kind,resource_id,cause,deleted_by) VALUES ('project',%s,%s,'amy')",
                       (rid, cause))
            payload = {"objects": [{"kind": "project", "resource_id": rid}]}
            if rid in ("ok", "conflict"):
                payload["project"] = dict(project_id=rid, deleted_by="amy", deleted_at=stamp)
            db.execute(f"""INSERT INTO {tasks.task_table()}(kind,task_id,owner_service,actor,payload,deadline_at)
                VALUES (%s,%s,'SocietyService','amy',%s,now()+interval '7 days')""",
                (cleanup_kind("SocietyService"),cause,Jsonb(payload)))
            if rid in ("conflict", "other-generation", "archive-only"):
                db.execute(sql.SQL("""INSERT INTO {}(kind,resource_id,cause,deleted_by,deleted_at)
                    VALUES ('project',%s,%s,'amy','2024-10-01T00:00:00Z')""").format(snapshot),
                    (rid, "previous" if rid == "other-generation" else cause))
        db.commit()
        preview = timestamps.migrate(db, archive_schema=archive)
        assert preview["remaining"] == 5
        assert {x["resource_id"] for x in preview["recovered"]} == {"ok", "archive-only"}
        with pytest.raises(RuntimeError, match="rollback fixture"):
            with db.transaction():
                assert timestamps.migrate(db, apply=True, archive_schema=archive)["remaining"] == 3
                raise RuntimeError("rollback fixture")
        assert deletions.get(db, "project", "ok")["deleted_at"] is None
        first = timestamps.migrate(db, apply=True, archive_schema=archive)
        assert first["remaining"] == 3
        assert first["recovered"] == preview["recovered"]
        assert {x["resource_id"] for x in first["unresolved"]} == {"legacy", "conflict", "other-generation"}
        db.commit()
        second = timestamps.migrate(db, apply=True, archive_schema=archive)
        assert second["recovered"] == [] and second["unresolved"] == first["unresolved"]


def test_lock_retirement_rejects_live_links_and_unknown_contents(tmp_path):
    root = tmp_path / "locks" / "ui-association"
    root.mkdir(parents=True)
    lock = root / ("a" * 64 + ".lock")
    lock.touch()
    other = tmp_path / "keep"
    other.write_text("preserve")
    link = root / ("b" * 64 + ".lock")
    link.symlink_to(other)
    with pytest.raises(ValueError, match="Unrecognized"):
        locks.migrate(tmp_path, apply=True)
    assert lock.is_file() and other.read_text() == "preserve"
    link.unlink()
    unknown = root / "keep"
    unknown.touch()
    with pytest.raises(ValueError, match="Unexpected"):
        locks.migrate(tmp_path, apply=True)
    assert lock.exists()
    unknown.unlink()
    with lock.open() as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            locks.migrate(tmp_path, apply=True)
    assert locks.migrate(tmp_path)["eligible"] == 1 and lock.exists()
    assert locks.migrate(tmp_path, apply=True)["removed"] == 1 and not root.exists()
    assert locks.migrate(tmp_path, apply=True)["removed"] == 0 and other.exists()


def test_maintenance_command_entry_points(configured, tmp_path, monkeypatch, capsys):
    import json
    import sys

    with psycopg.connect(configured.database_url) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(_database_schema("resource_registry"))))
        deletions.initialize(conn)
        conn.execute(f"CREATE SCHEMA {tasks.schema()}")
        tasks.install_schema(conn)
    for flags in ([], ["--apply"]):
        monkeypatch.setattr(sys, "argv", ["backfill_deletion_timestamps", *flags])
        timestamps.main()
        result = json.loads(capsys.readouterr().out)
        assert result["before"] == result["remaining"] == 0 and result["apply"] == bool(flags)

    monkeypatch.setattr(locks, "instance_runtime_root", lambda: tmp_path)
    directory = tmp_path / "locks" / "ui-association"
    directory.mkdir(parents=True)
    (directory / ("0" * 64 + ".lock")).touch()
    for flags, removed in (([], 0), (["--apply"], 1), (["--apply"], 0)):
        monkeypatch.setattr(sys, "argv", ["retire_ui_association_locks", *flags])
        locks.main()
        assert json.loads(capsys.readouterr().out)["removed"] == removed
