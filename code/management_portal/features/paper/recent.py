"""Personal successful-reader opens, owned within presentation associations.

Only the explicit reader-open acknowledgement writes history; discovery and
preview never call this owner. Favorites are independent associations.
"""
import base64
from datetime import datetime
import json
import re

from management_portal.identity import presentation_store
from management_portal.resources.deleted_identity_boundary import deleted_resource_keys
from management_portal.features.paper.search import resource_index_papers_by_ids
from management_portal.resources import get_resource_service
from management_portal.resources.directory.registrations import is_deleted

NAMESPACE = "paper.recent_reading"


class PrincipalChanged(ValueError):
    """The reading began under a different principal; no state was written."""


def _actor(actor):
    if not str(actor or "").strip():
        raise PermissionError("authenticated principal required")
    return actor


def record_open(payload, *, actor):
    _actor(actor)
    if not isinstance(payload, dict) or set(payload) != {"paper_id", "expected_principal"}:
        raise ValueError("paper_id and expected_principal are required")
    expected = payload["expected_principal"]
    if not isinstance(expected, str) or not expected:
        raise ValueError("expected_principal must be a nonempty principal ID")
    if expected != actor:
        raise PrincipalChanged("session_changed")
    identifier = payload["paper_id"]
    if not isinstance(identifier, str) or not re.fullmatch(r"paper_[0-9a-f]{12}", identifier):
        raise ValueError("valid paper_id required")
    if is_deleted(identifier):
        raise KeyError(identifier)
    get_resource_service().get(identifier, actor=actor)
    with presentation_store.database().transaction("recent:" + actor + ":" + identifier) as connection:
        opened_at = presentation_store.touch_association(connection, actor, NAMESPACE, identifier)
    return {"paper_id": identifier, "last_read_at": opened_at.isoformat()}


def _cursor(value):
    if not value:
        return None
    try:
        if not isinstance(value, str) or len(value) > 500:
            raise ValueError()
        timestamp, identifier = json.loads(base64.urlsafe_b64decode(value.encode()).decode())
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None or not re.fullmatch(r"paper_[0-9a-f]{12}", identifier):
            raise ValueError()
        return timestamp, identifier
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("invalid recent-reading cursor") from exc


def _encode(row):
    return base64.urlsafe_b64encode(json.dumps([row["updated_at"].isoformat(), row["association_key"]]).encode()).decode()


def list_recent(params, *, actor):
    _actor(actor)
    if not isinstance(params, dict) or set(params) - {"limit", "cursor"}:
        raise ValueError("only limit and cursor are accepted")
    try:
        limit = int(params.get("limit", 50))
        if isinstance(params.get("limit"), bool) or not 1 <= limit <= 500:
            raise ValueError()
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be between 1 and 500") from exc
    after = _cursor(params.get("cursor"))
    visible = []
    # Finish each page read before consulting deletion records or the resource index.
    while len(visible) <= limit:
        with presentation_store.database().read() as connection:
            rows = presentation_store.recent_associations(
                connection, actor, NAMESPACE, after, limit + 1, favorite_surface="paper",
            )
        if not rows:
            break
        retired = deleted_resource_keys(("paper", row["association_key"]) for row in rows)
        ids = [row["association_key"] for row in rows if ("paper", row["association_key"]) not in retired]
        papers = {paper["id"]: paper for paper in resource_index_papers_by_ids(ids, actor=actor)} if ids else {}
        for row in rows:
            identifier = row["association_key"]
            if identifier in papers:
                visible.append((row, {**papers[identifier], "last_read_at": row["updated_at"].isoformat(),
                                      "favorite": row["favorite"]}))
                if len(visible) > limit:
                    break
        if len(rows) < limit + 1:
            break
        after = (rows[-1]["updated_at"].isoformat(), rows[-1]["association_key"])
    return {"papers": [paper for _, paper in visible[:limit]],
            "next_cursor": _encode(visible[limit - 1][0]) if len(visible) > limit else ""}
