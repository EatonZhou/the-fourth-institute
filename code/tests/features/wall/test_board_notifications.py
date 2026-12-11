"""Real projection notifications across two Web process boundaries and a private NATS broker."""
import json
import multiprocessing
from pathlib import Path
import shutil
import subprocess
import time

import psycopg
import pytest

from management_common.portal.database import _database_schema
from management_common.state import reads
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


def _listen(url, pipe):
    from management_portal.notifications import bus
    from management_portal.runtime.portal_changes import PortalChanges

    bus.nats_url = lambda: url
    bus.nats_enabled = lambda: True
    listener = bus.ensure_notification_listener()
    def receive(event):
        if not event.subject.startswith("portal.projection.changed.wall."):
            return
        visible = []
        for actor in ("Alice", "Bob"):
            changes = PortalChanges(actor, {"projection"}, on_active_agents_snapshot=lambda runtime_only: None)
            changes.add(event, "projection", event.subject.rsplit(".", 1)[-1])
            if changes.projection_candidates.get("wall"):
                visible.append(actor)
        pipe.send((event.subject.rsplit(".", 1)[-1], event.payload["fields"], visible))
    bus.get_notification_hub().subscribe(receive)
    try:
        while not listener.health()["connected"]:
            time.sleep(.02)
        pipe.send("ready")
        pipe.recv()
    finally:
        bus.close_notifications()


def test_scans_and_committed_marks_wake_subscribers(configured, tmp_path, monkeypatch):
    from management_portal.features.wall import backend, store
    from management_portal.notifications import bus

    executable = shutil.which("nats-server")
    if not executable:
        pytest.skip("Isolated NATS broker unavailable")
    broker = subprocess.Popen([executable, "-a", "127.0.0.1", "-p", "-1", "--ports_file_dir", str(tmp_path)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ctx = multiprocessing.get_context("spawn")
    reader, sender = ctx.Pipe()
    worker = None
    publisher = bus.NatsNotificationPublisher(component="wall-test")
    try:
        file = Path(tmp_path, f"nats-server_{broker.pid}.ports")
        deadline = time.monotonic() + 5
        while not file.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        url, = json.loads(file.read_text())["nats"]
        monkeypatch.setattr(bus, "nats_url", lambda: url)
        monkeypatch.setattr(bus, "nats_enabled", lambda: True)
        monkeypatch.setattr(bus, "_PUBLISHER", publisher)
        worker = ctx.Process(target=_listen, args=(url, sender))
        worker.start()
        assert reader.poll(8) and reader.recv() == "ready"
        store.install()
        ui = _database_schema("portal_ui")
        with psycopg.connect(configured.database_url) as c:
            c.execute(f"CREATE SCHEMA {ui}")
            c.execute(f"SET LOCAL search_path={ui}")
            c.execute(reads.DDL)
        (tmp_path / "SPEC.md").write_text("# Spec\n[Design](design.md)\n")
        doc = tmp_path / "design.md"
        doc.write_text("# Design\n## 设计点\n- **First**. x\n")
        record = {"id": "portal", "root": str(tmp_path)}
        monkeypatch.setattr(backend, "_CACHE", {})
        backend._scan(record, "Alice")
        assert reader.poll(5) and reader.recv() == ("portal", ["scan"], ["Alice"])
        assert backend._CACHE[("portal", "Alice")]["points"], backend._CACHE[("portal", "Alice")]
        backend._scan(record, "Alice")
        doc.write_text("# Design\n## 设计点\n- **Second**. changed\n")
        backend._scan(record, "Alice")
        assert reader.poll(5) and reader.recv() == ("snapshot", ["content"], ["Alice", "Bob"])
        backend._scan(record, "Alice")
        with pytest.raises(ValueError):
            with store.WallState().transaction():
                backend._mark_entry("portal", "Alice", "reads", "card", "rollback")
                raise ValueError
        backend._mark_entry("portal", "Alice", "reads", "card", "committed")
        assert reader.poll(5) and reader.recv() == ("portal", ["reading"], ["Alice"])
        backend._mark_entry("portal", "Alice", "reads", "card", "committed")
        assert not reader.poll(.4)
    finally:
        publisher.close()
        if worker is not None:
            reader.send("stop")
            worker.join(5)
            if worker.is_alive():
                worker.terminate()
                worker.join()
        broker.terminate()
        broker.wait()
