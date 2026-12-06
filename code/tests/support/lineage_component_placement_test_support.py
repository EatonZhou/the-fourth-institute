"""Shared test fixtures for wall07 gap helper06."""

from tests.support import lineage_graph_changes as graph_changes
from management_portal.society_service.isa.definition import translate_changes
from management_portal.society_service.lineage.graph_edits import apply_lineage_changes
from pathlib import Path
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from management_portal.society_service import changes; from management_portal.society_service.lineage import domain as lineage_domain, lifecycle as lineage_lifecycle, reads as lineage_reads, state as lineage_state
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.society_service_test_support import install_resource_boundary
from tests.support.effect_script_support import effect_config
from tests.support.instance_test_support import lineage_folders


ACTOR = "wall07-fixture"


LINEAGE = "lineage_070606070606"


ROOT = Path(__file__).resolve().parents[2]


def component(kind, index=1, **fields):
    config = (
        {"event_type": "manual.triggered"}
        if kind == "event_source"
        else effect_config("DeliverMessage", {"resident_id": {"from": "endpoint.target"}}, ["target"])
        if kind == "effect"
        else {"operator_implementation": "rules"}
        if kind in ("filter", "selector", "reducer")
        else {}
    )
    return {"id": f"{kind}_{index:012x}", "kind": kind, "title": kind, "config": config, **fields}


@pytest.fixture()
def isolated_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", tmp_path / "lineages")
    lineage_folders(monkeypatch, tmp_path / "folders")
    install_resource_boundary(monkeypatch)
    monkeypatch.setattr(lineage_state, "_actor_can_manage_lineage", lambda lineage, actor, **kwargs: actor == ACTOR and lineage["lineage_id"] == LINEAGE)
    monkeypatch.setattr(lineage_reads, "_actor_can_manage_lineage", lambda lineage, actor, **kwargs: actor == ACTOR and lineage["lineage_id"] == LINEAGE)
    monkeypatch.setattr(lineage_domain, "_actor_can_manage_lineage", lambda lineage, actor, **kwargs: actor == ACTOR and lineage["lineage_id"] == LINEAGE)
    monkeypatch.setattr(lineage_aggregate, "_actor_can_manage_lineage", lambda lineage, actor, **kwargs: actor == ACTOR and lineage["lineage_id"] == LINEAGE)
    monkeypatch.setattr(
        lineage_aggregate,
        "read_lineage",
        lambda lineage_id, **_kwargs: lineage_aggregate.read_lineage_state(lineage_id),
    )
    monkeypatch.setattr(lineage_reads, "get_lineage", lambda lineage_id, actor, **kwargs: lineage_aggregate.read_lineage_state(lineage_id))
    monkeypatch.setattr(lineage_domain, "get_lineage", lambda lineage_id, actor, **kwargs: lineage_aggregate.read_lineage_state(lineage_id))
    monkeypatch.setattr(changes, "lineage_changed", lambda *args, **kwargs: None)
    persist = lineage_state._persist_lineage_state

    def isolated_persist(previous, lineage, reason, **kwargs):
        kwargs.update(synchronize_resource_identities=False, synchronize_resident_identities=False)
        return persist(previous, lineage, reason, **kwargs)

    monkeypatch.setattr(lineage_state, "_persist_lineage_state", isolated_persist)
    monkeypatch.setattr(lineage_state, "_execute_program_contract_cleanup", lambda *args, **kwargs: [])
    base = {"lineage_id": LINEAGE, "lineage_membership": "formal", "title": "wall07 isolated", "nodes": [], "edges": []}
    state = lineage_state._normalize_lineage_payload(base, base, ACTOR)
    isolated_persist(None, state, "test fixture initial facts")
    return lineage_aggregate.read_lineage_state


def create_dropped_component(request):
    """Commit a dropped component as PortalSocietyService sends it with ApplyLineageChanges:
    the component's own fields as the created value and the drop point and geometry as placement."""
    value = {key: request[key] for key in ("kind", "title", "client_key", "config") if key in request}
    placement = {key: request[key] for key in ("near_resident_id", "placement", "x", "y") if key in request}
    program, residents, _ = translate_changes([{"op": "create", "kind": "component", "value": value, "ref": "new"}])
    return apply_lineage_changes(LINEAGE, {
        "program_operations": program, "resident_ids": residents,
        "expected_revision": request.get("expected_revision"), **placement,
    }, ACTOR)


@pytest.fixture()
def browser_owner_server(isolated_owner):
    graph_changes.create_component(LINEAGE, {**component("event_source"), "expected_revision": isolated_owner(LINEAGE)["revision"], "x": 30, "y": 40}, ACTOR)
    released = threading.Event()
    released.set()
    received = []
    html = """<!doctype html><style>body{margin:0}.root{position:relative;width:1000px;height:700px;overflow:hidden}.world{position:absolute;width:1280px;height:900px;transform-origin:0 0}.layer{position:absolute;inset:0;width:100%;height:100%}.hatgNode{position:absolute;width:154px;height:94px;transform:translate(-50%,-50%)}</style><div id="root" class="root"><div id="world" class="world"><svg id="edges" class="layer"></svg><svg id="effects" class="layer"></svg><svg id="labels" class="layer"></svg><div id="nodes" class="layer"></div></div></div>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def send_value(self, value, status=200):
            encoded = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(html.encode())
            elif self.path == "/state":
                self.send_value(isolated_owner(LINEAGE))
            elif self.path == "/observations":
                self.send_value(received)
            else:
                self.send_value({"error": "unexpected fixture URL"}, 404)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/hold":
                released.clear()
                self.send_value({"held": True})
                return
            if self.path == "/release":
                released.set()
                self.send_value({"released": True})
                return
            before = isolated_owner(LINEAGE)
            event = {"path": self.path, "request": request, "layout_held": not released.is_set(), "before_positions": [[item["id"], item["x"], item["y"]] for item in before["program"]["components"]]}
            received.append(event)
            try:
                if self.path == "/lineage/api/program/components/create":
                    assert request["kind"] in ("event_source", "seed")
                    response = create_dropped_component(request)
                elif self.path == "/lineage/api/layout/positions":
                    assert released.wait(20), "Fixture layout gate was not released"
                    response = lineage_lifecycle.update_lineage_layout(LINEAGE, request, ACTOR)
                else:
                    raise AssertionError(self.path)
                event["response"] = response
                self.send_value(response)
            except Exception as error:
                event["error"] = str(error)
                self.send_value({"error": str(error)}, 500)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        released.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
