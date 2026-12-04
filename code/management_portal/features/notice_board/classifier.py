from __future__ import annotations
from management_common.runtime_configuration import configuration

import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from management_common.backoff import delay_at
from management_common.database.time import iso_time

from ...society_service.workflow import system_application_flows
from .backend import NOTICE_BOARD_CATEGORIES, NoticeBoardBackend, notice_board
from ...society_service.resident.handoff import ResidentInputTerminated, observe_invocation
from ...society_service.workflow.lineage_workflows import WorkflowBindings, WorkflowPending, WorkflowFailed, HANDLE_FIELDS
from . import classification_store
from ...resources import business_tasks


# One owner record per post: its classification request and progress.
# Classification is Portal maintenance, not a request made by a named User.
CLASSIFIER_ACTOR = "portal"
# The application whose configured Resident classifies posts (application_targets.py).
APPLICATION = "notice_classifier"
APPLICATION_TARGETS = {APPLICATION: {"target": "resident"}}
def poll_interval():
    return max(
        2.0,
        float(configuration().option('PORTAL_NOTICE_BOARD_CLASSIFIER_POLL_SECONDS')),
    )
MAX_ATTEMPTS = 5


def _now_iso() -> str:
    return iso_time(datetime.now(timezone.utc))


def _workflow_locator(error):
    return {key: error.handle[key] for key in HANDLE_FIELDS if error.handle.get(key)}


def _deliver_classification(text: str, *, actor: str, business_ref: str, idempotency_key: str) -> dict:
    return system_application_flows.submit(APPLICATION, actor=actor, entry="system",
                                           prompt=text, request_id=idempotency_key)


class NoticeBoardClassifier:
    """Durably dispatch and reconcile asynchronous Notice Board classification."""

    def __init__(
        self,
        board: NoticeBoardBackend,
        *,
        deliver: object | None = None,
        poll_seconds: float | None = None,
    ) -> None:
        self.board = board
        self.deliver = deliver or _deliver_classification
        self.poll_seconds = max(0.05, float(poll_interval() if poll_seconds is None else poll_seconds))

    def run(self, task_id, payload):
        item = classification_store.get(task_id)
        if not item or item["status"] not in classification_store.ACTIVE:
            return None
        delay = float(item.get("retry_after") or 0) - time.time()
        if delay > 0:
            return delay
        if item["status"] == "submitted":
            self._reconcile(item)
        elif item["status"] == "workflow_pending":
            self._observe_workflow(item)
        else:
            self._submit(item)
        current = classification_store.get(task_id)
        if current and current["status"] in classification_store.ACTIVE:
            return max(self.poll_seconds, float(current.get("retry_after") or 0) - time.time())
        return None

    def expire(self, task_id, payload, reason):
        self._update_item(task_id, status="failed", last_error=str(reason))

    def _submit(self, item: dict[str, Any]) -> None:
        try:
            source = self.board.classification_source(item["post_id"])
            if source["fingerprint"] != item["source_fingerprint"]:
                self._update_item(item["post_id"], expected=item, status="stale", last_error="")
                return
            business_ref = f"notice-category:{source['post_id']}"
            receipt = self.deliver(
                self._prompt(source),
                actor=CLASSIFIER_ACTOR,
                business_ref=business_ref,
                idempotency_key=f"{business_ref}:{source['fingerprint']}:{int(item.get('attempts') or 0)}",
            )
            if not all(receipt.get(k) for k in ("resident_id", "lineage_id", "message_id")):
                raise ValueError("Classification submission lacks a confirmed input identity")
            self._update_item(
                item["post_id"], expected=item,
                status="submitted",
                resident_id=receipt["resident_id"],
                lineage_id=receipt["lineage_id"],
                message_id=receipt["message_id"],
                event_id=str(receipt.get("event_id") or ""),
                trigger_path_id=str(receipt.get("trigger_path_id") or ""),
                last_error="",
            )
        except system_application_flows.ApplicationFlowUnavailable as exc:
            # Closing a graph component retains the durable request without
            # spending its model-attempt budget. Reopening resumes this item.
            self._update_item(item["post_id"], expected=item, status="pending", lease_until=0,
                              retry_after=time.time() + self.poll_seconds, last_error=str(exc)[:1000])
        except WorkflowPending as exc:
            self._update_item(item["post_id"], expected=item, status="workflow_pending", workflow_handle=_workflow_locator(exc),
                              last_error="")
        except WorkflowFailed as exc:
            self._update_item(item["post_id"], expected=item, status="failed", workflow_handle=_workflow_locator(exc), last_error=str(exc))
        except Exception as exc:
            # Submission may already have committed. Reuse its idempotency key.
            self._update_item(item["post_id"], expected=item, last_error=str(exc)[:1000])

    def _observe_workflow(self, item: dict[str, Any]) -> None:
        try:
            receipt = WorkflowBindings().observe(item["workflow_handle"], actor=CLASSIFIER_ACTOR, entry="system")
        except WorkflowPending as exc:
            self._update_item(item["post_id"], expected=item, workflow_handle=_workflow_locator(exc), last_error="")
            return
        except WorkflowFailed as exc:
            self._update_item(item["post_id"], expected=item, status="failed", workflow_handle=_workflow_locator(exc),
                              last_error=str(exc))
            return
        except Exception as exc:
            # This Event already exists. Transport errors and paused Effects
            # must never be interpreted as permission to create another one.
            self._update_item(item["post_id"], expected=item, last_error=str(exc)[:1000])
            return
        self._update_item(item["post_id"], expected=item, status="submitted", last_error="",
                          **{key: receipt[key] for key in ("resident_id", "lineage_id", "message_id", "event_id", "trigger_path_id")})

    def _reconcile(self, item: dict[str, Any]) -> None:
        try:
            observation = observe_invocation(
                resident_id=item["resident_id"],
                actor=CLASSIFIER_ACTOR,
                lineage_id=str(item.get("lineage_id") or ""),
                message_id=item["message_id"],
            )
        except ResidentInputTerminated as exc:
            self._update_item(item["post_id"], expected=item, status=exc.status, last_error=str(exc))
            return
        except Exception as exc:
            # Keep observing the same durable execution after transient Portal
            # execution-service failures instead of creating a duplicate call.
            self._update_item(item["post_id"], expected=item, last_error=str(exc)[:1000])
            return
        result = observation["result"]
        if result is None:
            # Running input or a reply whose projection is not complete yet.
            self._update_item(item["post_id"], expected=item, last_error="")
            return
        try:
            category = self._parse_category(result.get("message"))
        except ValueError as exc:
            self._retry(item, exc)
            return
        with classification_store.writer() as writer:
            current = writer.get(item["post_id"])
            if not current or current["status"] != "submitted" or current["message_id"] != item["message_id"]:
                return
            applied = self.board.apply_automatic_category(
                item["post_id"], expected_fingerprint=item["source_fingerprint"], category=category,
            )
            status = "stale" if applied["status"] == "stale" else "completed"
            writer.put(item["post_id"], {**current, "status": status, "category": category,
                                         "updated_at": _now_iso(), "last_error": ""})

    @staticmethod
    def _prompt(source: dict[str, str]) -> str:
        categories = "\n".join(
            f"- {item['id']}: {item['label']}" for item in NOTICE_BOARD_CATEGORIES
        )
        return (
            "你是 TFI Portal Notice Board 的分类 Agent。根据标题和正文选择唯一类别。\n"
            "分类标准：Bug 是明确故障；需求是功能请求、构想或建议；release 是 Portal 发布、更新、维护或变更公告；chat 是生活、闲谈或非工作讨论；无法明确判断用 other。\n"
            f"可选类别：\n{categories}\n"
            f"用户当前选择：{source['category']}\n"
            f"标题：{source['title']}\n"
            f"正文：{source['content']}\n"
            "只返回 JSON：{\"category\":\"类别 id\"}"
        )

    @staticmethod
    def _parse_category(value: object) -> str:
        text = str(value or "").strip()
        match = re.search(r"\{[\s\S]*\}", text)
        if match:
            try:
                payload = json.loads(match.group(0))
                category = str(payload.get("category") or "").strip().casefold()
            except (TypeError, ValueError, json.JSONDecodeError):
                category = ""
        else:
            category = text.strip('`" ').casefold()
        valid = {item["id"] for item in NOTICE_BOARD_CATEGORIES}
        if category not in valid:
            raise ValueError("classifier returned an invalid category")
        return category

    def _retry(self, item: dict, exc: BaseException) -> None:
        attempts = int(item.get("attempts") or 0) + 1
        self._update_item(
            item["post_id"], expected=item, attempts=attempts,
            status="failed" if attempts >= MAX_ATTEMPTS else "pending",
            resident_id="", lineage_id="", message_id="",
            retry_after=time.time() + delay_at(5.0, 300.0, attempts - 1),
            last_error=str(exc)[:1000],
        )

    def _update_item(self, post_id: str, *, expected=None, **updates: Any) -> None:
        with classification_store.writer() as writer:
            item = writer.get(post_id)
            if not item or item["status"] not in classification_store.ACTIVE:
                return
            if expected and any(item.get(key) != expected.get(key)
                                for key in ("status", "attempts", "message_id", "workflow_handle")):
                return
            updated = {**item, **updates}
            if updated == item:
                return
            item = updated
            item["updated_at"] = _now_iso()
            writer.put(post_id, item)

    def items(self) -> dict[str, dict[str, Any]]:
        """Every post's classification request, keyed by post ID."""
        return classification_store.documents()


CLASSIFIER = NoticeBoardClassifier(notice_board)


def register_tasks():
    business_tasks.register(classification_store.TASK_KIND, CLASSIFIER.run, CLASSIFIER.expire)
