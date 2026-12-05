"""Core research owners that run independently of optional feature packages."""
from management_common.state.registry import Notification, ObjectKind, StateDeclaration, Table

from management_common.state.derived import Reference

INVOCATION_REFERENCES = (
    Reference("service_invocations.service_invocations", "search", "t.search_id=d.resource_id"),
    Reference("service_invocations.service_invocations", "resident", "t.resident_id=d.resource_id"),
    Reference("service_invocations.service_invocations", "lineage", "t.lineage_id=d.resource_id"),
)

SEARCH = StateDeclaration("semantic-search", (Table("semantic_search.jobs","runtime","clear"),),
                          objects=(ObjectKind("search","semantic_search.jobs"),),tasks=("semantic-search",))
INVOCATIONS = StateDeclaration("service-invocations", (Table("service_invocations.service_invocations","runtime","clear"),),
                               references=INVOCATION_REFERENCES,
                               tasks=("society.service_invocation","society.service_invocation_cancel"))
from .script_runs.store import COLUMNS as SCRIPT_RUN_COLUMNS

SCRIPTS = StateDeclaration("script-runs",(Table("script_runs.runs","history","clear"),),
                           notifications=(Notification("script_runs.runs", "home_scheduled", "lineage_id",
                                                       ("script_run_id", *SCRIPT_RUN_COLUMNS)),),
                           tasks=("script.run","script.finished","script.retention"))
