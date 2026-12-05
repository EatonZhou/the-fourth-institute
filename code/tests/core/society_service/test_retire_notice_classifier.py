"""Exercise the classifier retirement with disposable Society and Resource stores."""

from copy import deepcopy
from tests.core.society_service.test_function_block_isa import source
from tests.support.lineage_lifecycle_test_support import (
    lineage,
    future_creation_store,
    graph,
    resident,
)
from tests.support.isa_test_support import ok
from scripts.migrations.retire_notice_classifier import projected, signature, retire
from management_common.portal.database import portal_database


def test_separate_owner_transactions(lineage):
    resident(lineage, "Leader")
    worker = resident(lineage, "Classifier")
    event = source(lineage)

    def create(kind, value):
        return ok(
            "ApplyLineageChanges",
            {
                "lineage_id": lineage,
                "operations": [{"op": "create", "kind": kind, "value": value}],
            },
        )["created_ids"][0]

    effect = create(
        "component",
        {
            "kind": "effect",
            "config": {
                "script": 'DeliverMessage resident_id="${endpoint.target}"',
                "endpoints": ["target"],
            },
        },
    )
    observer = create(
        "component", {"kind": "event_source", "config": {"event_type": "effect.failed"}}
    )
    retained = source(lineage)
    route = create("wire", {"kind": "route", "source": event, "target": effect})
    watch = create("wire", {"kind": "watch", "source": observer, "target": effect})
    target = create(
        "wire",
        {"kind": "target", "source": effect, "source_port": "target", "target": worker},
    )
    ok("Functionalize", {"lineage_id": lineage, "element_ids": [observer, retained]})
    block = ok(
        "Functionalize",
        {
            "lineage_id": lineage,
            "title": "Retiring",
            "element_ids": [worker, event, effect],
        },
    )["function_block_id"]
    db = portal_database(schema="society")
    db.write(
        lambda c: c.execute(
            "INSERT INTO application_targets(application,resident_id) VALUES(%s,%s)",
            ("notice_classifier", worker),
        )
    )
    g = graph(lineage)
    base = g["revision"]
    m = dict(
        block=block,
        resident=worker,
        components=[effect, event, observer],
        wires=[watch, route, target],
    )
    import pytest

    with pytest.raises(ValueError, match="wires deletion scope"):
        projected(g, {**m, "wires": [watch, route]})
    final = projected(g, m)
    intermediate = deepcopy(g)
    intermediate["function_blocks"] = [
        b for b in g["function_blocks"] if b["id"] != block
    ]
    without_components = deepcopy(final)
    without_components["nodes"] = g["nodes"]
    with db.read() as conn:
        row = conn.execute(
            "SELECT * FROM application_targets WHERE application=%s",
            ("notice_classifier",),
        ).fetchone()
    m.update(
        lineage=lineage,
        revision=base,
        configuration=dict(row),
        ordered_components=[observer, effect, event],
        stages=list(map(signature, [g, intermediate, without_components, final])),
    )

    def invoke(name, arguments, *options):
        if name == "CheckInstructionPermission":
            return {"allowed": arguments["principal_id"] == "sample_admin"}
        kwargs = {}
        if options:
            _, version, _, key = options
            kwargs.update(version=int(version), key=key)
        return ok(name, arguments, **kwargs)

    def run(mode, callback=invoke):
        return retire(m, mode, "sample_admin", "test-snapshot", callback)

    assert run("dry-run") == run("verify-restored") == "ready"
    with pytest.raises(ValueError, match="Retirement pending"):
        run("verify")

    with pytest.raises(ValueError, match="lacks permission"):
        retire(m, "apply", "unauthorized", "test-snapshot", invoke)

    def interrupt(name, arguments, *options):
        result = invoke(name, arguments, *options)
        if name == "Unfunctionalize":
            raise ConnectionError("lost reply after commit")
        return result

    with pytest.raises(ConnectionError):
        run("apply", interrupt)
    assert run("dry-run") == "unwrapped"
    assert run("apply") == run("apply") == run("verify") == "retired"
    with pytest.raises(ValueError, match="preimage"):
        run("verify-restored")
