"""Durable state and distribution policies owned by this domain."""
from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from management_common.state.registry import ObjectKind, StateDeclaration, Table


STATE = StateDeclaration(
    "home_report",
    objects=(ObjectKind("report", "resource_registry.report_records"),),
    tables=(
        Table("resource_registry.report_records", "business", "keep"),
        Table("resource_registry.report_origin_records", "business", "clear"),
        Table("resource_registry.report_explanation_records", "business", "clear"),
    ),
    tasks={
        "home_report.explanation_media": TaskKind("Web", timedelta(hours=2)),
        "home_report.media": TaskKind("Web", timedelta(hours=2)),
    },
)
