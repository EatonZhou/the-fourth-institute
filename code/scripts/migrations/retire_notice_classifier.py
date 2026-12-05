"""Run with the verified site manifest, from the candidate code directory."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def signature(graph):
    # Definition identity and topology only. Resident activity is checked separately.
    definition = {
        "blocks": [
            {k: v for k, v in b.items() if k not in ("updated_at", "updated_by")}
            for b in graph["function_blocks"]
        ],
        "program": graph["program"],
        "edges": graph["edges"],
        "nodes": sorted(n["id"] for n in graph["nodes"]),
        "leader": graph["leader_resident_id"],
        "lineage": graph["lineage_id"],
    }
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()


def projected(graph, manifest):
    from copy import deepcopy
    from management_portal.society_service.graph.block_authoring import (
        deletion_scope,
        remove_elements_in_body,
    )

    graph = deepcopy(graph)
    ids, residents = deletion_scope(graph, manifest["block"])
    require(residents == {manifest["resident"]}, "Unexpected resident deletion scope")
    before = {
        key: {obj["id"] for obj in graph["program"][key]}
        for key in ("components", "wires")
    }
    remove_elements_in_body(graph, ids)
    for key, original in before.items():
        remaining = {obj["id"] for obj in graph["program"][key]}
        require(
            original - remaining == set(manifest[key]),
            "Unexpected " + key + " deletion scope",
        )
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in residents]
    # Membership references to removed graph nodes disappear with their owner rows.
    removed = set(manifest["components"] + manifest["wires"]) | ids
    for block in graph["function_blocks"]:
        block["elements"] = [e for e in block["elements"] if e["id"] not in removed]
    return graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=["dry-run", "apply", "verify", "verify-restored"]
    )
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--resident-id", required=True)
    parser.add_argument(
        "--recovery-point", help="Verified, restorable maintenance snapshot identifier"
    )
    args = parser.parse_args()
    m = json.loads(args.manifest.read_text())

    def call(name, arguments, *options):
        cmd = [
            sys.executable,
            str(ROOT / "scripts/resident_hatg_instruction.py"),
            "--resident-id",
            args.resident_id,
            "call",
            name,
            "--arguments-json",
            json.dumps(arguments),
            *options,
        ]
        result = json.loads(subprocess.check_output(cmd, text=True))
        require(result["status"] == "committed", str(result.get("error")))
        return result["result"]

    status = retire(m, args.mode, args.resident_id, args.recovery_point, call)
    print(
        json.dumps({"status": status, "mode": args.mode, "principal": args.resident_id})
    )


def retire(m, mode, principal, recovery_point, call):
    lineage = m["lineage"]
    resident = m["resident"]
    ordered = m["ordered_components"]
    require(
        len(ordered) == 3
        and set(ordered) == set(m["components"])
        and len(set(ordered)) == 3,
        "Component operations do not match reviewed scope",
    )
    require(
        m["configuration"]["application"] == "notice_classifier"
        and m["configuration"]["resident_id"] == resident,
        "Wrong configuration identity",
    )

    from management_common.portal.database import portal_database

    def inspect():
        graph = call("GetLineage", {"lineage_id": lineage})["lineage"]
        from management_common.state.deletions import get as deletion_record

        with portal_database(schema="society").read() as conn:
            cascade = conn.execute(
                "SELECT 1 FROM pg_constraint WHERE conrelid='application_targets'::regclass "
                "AND confrelid='residents'::regclass AND contype='f' AND confdeltype='c' "
                "AND convalidated AND pg_get_constraintdef(oid) = 'FOREIGN KEY (resident_id) REFERENCES residents(resident_id) ON DELETE CASCADE'"
            ).fetchone()
            require(
                cascade,
                "Application target lacks a validated resident deletion cascade",
            )
            deletion = deletion_record(conn, "resident", resident)
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM application_targets WHERE application=%s OR resident_id=%s",
                    ("notice_classifier", resident),
                ).fetchall()
            ]
            identity = conn.execute(
                "SELECT resident_id FROM residents WHERE resident_id=%s", (resident,)
            ).fetchone()
        fingerprint = signature(graph)
        stages = m["stages"]
        require(fingerprint in stages, "Graph changed: review the current definition")
        stage = stages.index(fingerprint)
        if stage == 3:
            require(
                deletion and not rows and not identity,
                "Incomplete identity/config cleanup",
            )
            return stage
        require(
            graph["revision"] == m["revision"] + stage,
            "Revision changed: review the current definition",
        )
        require(
            identity and not deletion and rows == [m["configuration"]],
            "Application target changed",
        )
        if stage == 0:
            require(
                signature(projected(graph, m)) == stages[-1],
                "Unexpected graph deletion scope",
            )
        states = call("ListResidentStates", {"resident_ids": [resident]})["states"]
        state = states[0]["state"]
        require(
            state["work_state"] == "idle"
            and not state["queued_count"]
            and not state["active_message_id"],
            "Classifier has pending work",
        )
        return stage

    steps = [
        ("Unfunctionalize", {"lineage_id": lineage, "function_block_id": m["block"]}),
        (
            "ApplyLineageChanges",
            {
                "lineage_id": lineage,
                "operations": [
                    {"op": "delete", "kind": "component", "id": cid}
                    for cid in m["ordered_components"]
                ],
            },
        ),
        (
            "ApplyLineageChanges",
            {
                "lineage_id": lineage,
                "operations": [{"op": "delete", "kind": "resident", "id": resident}],
            },
        ),
    ]
    stage = inspect()
    if mode == "verify-restored":
        require(stage == 0, "Snapshot has not restored the reviewed preimage")
    if stage < 3:
        require(mode != "verify", "Retirement pending")
        for name, target in steps[stage:]:
            permission = call(
                "CheckInstructionPermission",
                {
                    "principal_id": principal,
                    "instruction": name,
                    "arguments": target,
                },
            )
            require(permission["allowed"], "Executor lacks permission for " + name)
        if mode == "apply":
            require(
                recovery_point and recovery_point.strip(),
                "Supply a verified recovery point",
            )
            while stage < 3:
                name, target = steps[stage]
                call(
                    name,
                    target,
                    "--expected-version",
                    str(m["revision"] + stage),
                    "--idempotency-key",
                    f"retire-notice-{m['stages'][stage]}",
                )
                require(inspect() == stage + 1, "Postcondition failed")
                stage += 1
    return ["ready", "unwrapped", "graph-removed", "retired"][stage]


if __name__ == "__main__":
    main()
