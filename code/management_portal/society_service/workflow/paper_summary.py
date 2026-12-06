"""Authority for the single published Paper summary workflow and its original input."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from management_common.feature_contributions import contributions

ROLE = "paper:summary"
_current = ContextVar("paper_summary", default=None)


class SummarySubmissionDenied(PermissionError):
    """The summary binding was refused before the first handoff to the Resident."""


@dataclass(frozen=True)
class Summary:
    paper_id: str
    job_id: str
    actor: str

    def state(self):
        validate = dict(contributions("workflow.paper_summary_state")).get("paper")
        if validate is None:
            raise PermissionError("Paper summary support is unavailable")
        return validate(self.paper_id, self.job_id, self.actor)

    def target(self):
        from .workflow_bindings_store import get_workflow_binding_store

        database = get_workflow_binding_store().database
        with database.read_current() as connection:
            rows = connection.execute("""
                SELECT b.lineage_id,t.target_id AS resident_id FROM apps a
                JOIN binding_targets t ON t.app_id=a.id AND t.revision=a.published
                JOIN bindings b ON b.app_id=t.app_id AND b.revision=t.revision AND b.alias=t.alias
                WHERE a.native_entrypoint='paper' AND t.kind='residents' AND t.name=%s
            """, (ROLE,)).fetchall()
        if len(rows) != 1:
            raise PermissionError("Paper requires one published summary Resident")
        return dict(rows[0])

    def workflow(self, graph=None):
        from ..lineage import aggregate
        from ..lineage.automation_identity import runtime_actor
        from .lineage_workflows import WorkflowBindings, _deliver_effect_config

        target = self.target()
        if graph is None:
            graph = aggregate.lineage_catalog_store().get(target["lineage_id"])
        if graph.get("lineage_id") != target["lineage_id"]:
            raise PermissionError("Summary Lineage changed")
        workflows = WorkflowBindings()
        stored = workflows.store.get(**target, name=ROLE)
        if not stored:
            raise PermissionError("Paper summary workflow is not installed")
        binding = workflows._validated_binding(stored, graph)
        program = graph["program"]
        event, effect = binding["event_source_id"], binding["effect_id"]
        wires = [w for w in program["wires"] if w["source"] in (event, effect)]
        if {w["id"] for w in wires} != {stored["steps"]["target"], stored["steps"]["invoke"]}:
            raise PermissionError("Summary workflow has unexpected routes")
        invoke = next(w for w in wires if w["id"] == stored["steps"]["invoke"])
        target_wire = next(w for w in wires if w["id"] == stored["steps"]["target"])
        components = {c["id"]: c for c in program["components"]}
        component = components[effect]
        definitions = dict(contributions("workbench.workflows.paper")).get("paper")
        roles = definitions(ROLE) if definitions else []
        if len(roles) != 1 or roles[0]["name"] != ROLE:
            raise PermissionError("Paper summary role is unavailable")
        # The installer can restrict the very same delivery to a fresh, text-only
        # execution. Only scripts generated from the published role are trusted.
        text_only = {"text_only": True, "context": "fresh"}
        allowed_scripts = tuple(
            _deliver_effect_config(roles[0]["prompt"], execution_constraints=constraints)["script"]
            for constraints in (None, text_only, {"version": 1, **text_only})
        )
        if (components[event].get("config", {}).get("event_type") != "manual.triggered"
                or target_wire.get("source_port") != "target"
                or component.get("kind") != "effect"
                or component["config"].get("script") not in allowed_scripts
                or (invoke.get("config") or {}).get("context_policy") != "fresh"):
            raise PermissionError("Paper summary workflow has changed")
        return binding, runtime_actor(graph)

    def authorize(self, handle, *, message=False):
        state = self.state()
        receipt = state.get("receipt") or {}
        binding, leader = self.workflow()
        for key, value in binding.items():
            if receipt.get(key) != value or handle.get(key, value) != value:
                raise PermissionError("Summary receipt does not match the published workflow")
        if message:
            if not handle.get("message_id") or receipt.get("input_message_id") != handle["message_id"]:
                raise PermissionError("Original summary input required")
        else:
            for key in ("request_id", "idempotency_key", "event_id", "trigger_path_id", "instruction_id"):
                if handle.get(key) != receipt.get(key) and (handle.get(key) or receipt.get(key)):
                    raise PermissionError("Original summary submission required")
            if not receipt.get("request_id") or not receipt.get("idempotency_key"):
                raise PermissionError("Summary submission is missing its request identity")
        return leader


@contextmanager
def summary_scope(*, paper_id, job_id, actor):
    summary = Summary(paper_id, job_id, actor)
    summary.state()
    token = _current.set(summary)
    try:
        yield
    finally:
        _current.reset(token)


def current():
    return _current.get()
