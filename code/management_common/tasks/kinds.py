"""Global task policies. Importing declarations does not load service implementations."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class TaskKind:
    owner_service: str
    lifetime: timedelta
    order_by: tuple[str, ...] = ()
    merge_by: tuple[str, ...] = ()


def _hours(owner: str, hours: int) -> TaskKind:
    return TaskKind(owner, timedelta(hours=hours))


_WEB_DAY = _hours("Web", 24)
_RESOURCE_DAY = _hours("ResourceService", 24)
_SOCIETY_DAY = _hours("SocietyService", 24)
_SOCIETY_WEEK = _hours("SocietyService", 168)
_RESIDENT_LIFECYCLE = TaskKind("SocietyService", timedelta(days=7), order_by=("stream",))
_EXECUTION_HOUR = _hours("ExecutionService", 1)
SERVICES = ("Web", "SocietyService", "ResourceService", "ExecutionService")

KINDS = {
    "society.registration_compensation": _RESIDENT_LIFECYCLE,
    "society.discard_branch": _RESIDENT_LIFECYCLE,
    "society.workspace_document": _RESIDENT_LIFECYCLE,
    "society.workspace_transfer": _RESIDENT_LIFECYCLE,
    "society.resident_context_cleanup": _RESIDENT_LIFECYCLE,
    "chatroom.delivery": _hours("Web", 168),
    "execution.after_login": _EXECUTION_HOUR,
    "execution.failed_session_binding": _EXECUTION_HOUR,
    "home_report.explanation_media": _hours("Web", 2),
    "home_report.media": _hours("Web", 2),
    "resource-creation": _RESOURCE_DAY,
    "resource-registration": _RESOURCE_DAY,
    "resource-file-change": _RESOURCE_DAY,
    "resource-fork-creation": _SOCIETY_DAY,
    "resource-lineage-creation": _SOCIETY_DAY,
    "provider.validation_deadline": _SOCIETY_DAY,
    "society.collaboration_projection": TaskKind("SocietyService", timedelta(days=7),
                                               order_by=("stream",), merge_by=("subject",)),
    "society.family_input_duty": TaskKind("SocietyService", timedelta(days=7), merge_by=("identity",)),
    "society.family_recovery_notice": TaskKind("SocietyService", timedelta(days=7), merge_by=("identity",)),
    "society.effect_cleanup": _SOCIETY_WEEK,
    "society.question_repair": _SOCIETY_WEEK,
    "society.followup": _SOCIETY_WEEK,
    "society.resident_terminal": _SOCIETY_WEEK,
    "tau-input-cancellation": _WEB_DAY,
    "telepus-telegram-reply": TaskKind("Web", timedelta(days=1), order_by=("chat_id",)),
    "telepus-weixin-send": TaskKind("Web", timedelta(days=7), order_by=("chat_id",)),
    "semantic-search": _SOCIETY_DAY,
    "distribution.run": _hours("Web", 168),
    "script.run": _SOCIETY_DAY,
    "script.finished": _SOCIETY_WEEK,
    "script.retention": _hours("SocietyService", 24 * 61),
    "society.service_invocation": _SOCIETY_WEEK,
    "society.service_invocation_cancel": _SOCIETY_DAY,
    "resident-summary": _SOCIETY_WEEK,
    "society.resident_projection": TaskKind("SocietyService", timedelta(days=7),
                                           order_by=("stream",), merge_by=("subject",)),
    "society.resident_delivery": TaskKind("SocietyService", timedelta(days=7),
                                         order_by=("stream",), merge_by=("subject", "publication")),
    "society.resident_execution_release": _SOCIETY_WEEK,
    "directory-cleanup.execution": _hours("ExecutionService", 168),
    "directory-cleanup.society": _SOCIETY_WEEK,
    "directory-cleanup.resource": _hours("ResourceService", 168),
    "directory-cleanup.web": _hours("Web", 168),
    "deletion-cleanup.web": _hours("Web", 168),
    "deletion-cleanup.society": _SOCIETY_WEEK,
    "deletion-cleanup.resource": _hours("ResourceService", 168),
    "deletion-cleanup.execution": _hours("ExecutionService", 168),
    "wall.resident_cleanup": _hours("Web", 168),
    "wall-job": _WEB_DAY,
    "workbench.generation": _WEB_DAY,
    "workbench.projection_release": _hours("Web", 168),
}
for _job in ("translation", "collection", "ccf", "summary", "assets", "registration-draft",
             "figure", "deep-read", "exp", "review"):
    KINDS["paper-" + _job] = _hours("Web", 18)


def declaration(kind: str) -> TaskKind:
    try:
        return KINDS[kind]
    except KeyError:
        raise ValueError(f"Undeclared business task kind: {kind}") from None
