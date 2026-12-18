"""Roster for Family facades."""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Mapping

from management_common.actor_identity import canonical_actor_id

from management_common.state.notifications import GenerationCache, generations
from .. import facade_members
from ..resident import record_domain as resident_record_domain
from ..state_store import get_lineage_data_store
from . import storage as family_storage
from .relay_reference import MAX_RELAY_HOPS

RESIDENT_REF = re.compile(r"^resident_[0-9a-f]{12}$")


def facade_configuration(record: Mapping[str, Any] | None) -> dict[str, Any]:
    family = (record or {}).get('family') or {}
    if family.get('role') != 'facade':
        return {}
    return {'family_id': family['family_id'],
            'previous_leader_id': family.get('previous_leader_id', '')}


def is_facade(record: Mapping[str, Any] | None) -> bool:
    if not record:
        return False
    facade_id = record.get("resident_id")
    with membership_projection([facade_id]) as rosters:
        return rosters[facade_id] is not None


_membership_projection: ContextVar[dict[str, list[str] | None] | None] = ContextVar("facade_membership_projection", default=None)


_display_rosters = GenerationCache()


def _rosters(ids):
    ids = sorted(set(ids))
    database = get_lineage_data_store().database

    def load():
        with database.read() as connection:
            return facade_members.read_rosters(connection, ids)

    if database._current_connection() is not None:
        values = load()
    else:
        schema = database.schema
        def dependencies(values):
            return (*(f"{schema}:resident:{rid}" for rid in ids),
                    *(f"{schema}:family:{fid}" for fid, _ in values.values()))
        values = _display_rosters.read_dynamic(
            (database.dsn, schema, tuple(ids)), (f"{schema}:resident:*", f"{schema}:family:*"),
            load, dependencies, clock=generations(database.dsn))
    return {rid: list(members) for rid, (_, members) in values.items()}


@contextmanager
def membership_projection(resident_ids):
    """Share the canonical roster within one read-only status projection."""
    rosters = _membership_projection.get()
    token = None
    if rosters is None or get_lineage_data_store().database._current_connection() is not None:
        rosters = {}
        token = _membership_projection.set(rosters)
    try:
        missing = list(dict.fromkeys(resident_id for resident_id in resident_ids if resident_id not in rosters))
        if missing:
            current = _rosters(missing)
            rosters.update((rid, current.get(rid)) for rid in missing)
        yield rosters
    finally:
        if token is not None:
            _membership_projection.reset(token)


def relay_target_ids(facade: Mapping[str, Any]) -> list[str]:
    facade_id = str(facade.get("resident_id") or "")
    if not facade_id:
        return []
    rosters = _membership_projection.get()
    if (rosters is not None and facade_id in rosters
            and get_lineage_data_store().database._current_connection() is None):
        return list(rosters[facade_id] or ())
    return _rosters([facade_id]).get(facade_id, [])


def facade_ids(records: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Classify a batch from its authoritative relay rosters in one read."""
    with membership_projection(records) as rosters:
        return {rid for rid in records if rosters[rid] is not None}


def is_steward(record: Mapping[str, Any] | None) -> bool:
    return ((record or {}).get('family') or {}).get('role') == 'steward'


def is_operating_role(record: Mapping[str, Any] | None) -> bool:
    return ((record or {}).get('family') or {}).get('role') in {'router', 'steward'}


def is_own_steward(facade: Mapping[str, Any] | None, actor: object) -> bool:
    actor_id = str(actor or '').strip().lower()
    if not RESIDENT_REF.fullmatch(actor_id):
        return False
    record = resident_record_domain.find_resident(actor_id) or {}
    return is_steward(record) and bool((facade or {}).get('family')) and record['family']['family_id'] == facade['family']['family_id']


MEMBER_SLOT = "members"


def has_relay_targets(facade: Mapping[str, Any]) -> bool:
    """An empty Family waits for a member or Steward. No roster is needed."""
    with get_lineage_data_store().database.read() as connection:
        return connection.execute("""
            SELECT 1 FROM family_residents f JOIN family_residents t USING (family_id)
            WHERE f.resident_id=%s AND f.role='facade' AND t.role IN ('member','steward')
            LIMIT 1
        """, (facade["resident_id"],)).fetchone() is not None


def family_members(facade: Mapping[str, Any]) -> list[str]:
    """Business routing members in stable order, excluding the Family Steward."""
    steward_id = family_steward_id(facade)
    return [member_id for member_id in relay_target_ids(facade) if member_id != steward_id]


def family_member_ids(facade: Mapping[str, Any]) -> set[str]:
    """Residents belonging to the facade's Family as members."""

    return set(family_members(facade))


def family_roles(family_id, *, for_display=False):
    database = get_lineage_data_store().database
    def load():
        with database.read() as connection:
            return family_storage.roles_of(connection, family_id)
    if database._current_connection() is not None:
        return load()
    key = f"{database.schema}:family:{family_id}"
    roles = _display_rosters.read((database.dsn, database.schema, family_id), (key,), load,
                                  clock=generations(database.dsn))
    return {role: list(ids) for role, ids in roles.items()}


def family_steward_id(facade: Mapping[str, Any]) -> str:
    """The steward of the facade's Family, if it has one."""

    family_id = str(facade_configuration(facade).get("family_id") or "")
    if not family_id:
        return ""
    stewards = family_roles(family_id)["steward"]
    return stewards[0] if stewards else ""


def is_relay_target(facade: Mapping[str, Any], resident_id: str) -> bool:
    """Whether the facade has registered this Resident as a relay target."""
    return bool(resident_id) and resident_id in relay_target_ids(facade)


def families_around(resident_id: str) -> list[dict[str, Any]]:
    with get_lineage_data_store().database.read() as connection:
        return family_storage.families_around(connection, resident_id, max_hops=MAX_RELAY_HOPS)


def identities_of(resident_id: str) -> list[str]:
    """A Resident and the facades of the Families around it, innermost first."""

    return [resident_id, *(family["facade_id"] for family in families_around(resident_id))]


def nested_relay_facade(facade_id: str, target: str) -> str:
    """Only a chain of business memberships can point to a direct child facade."""
    if not RESIDENT_REF.fullmatch(target) or target == facade_id:
        return ""
    with get_lineage_data_store().database.read() as connection:
        chain = family_storage.families_around(connection, target, max_hops=MAX_RELAY_HOPS, members_only=True)
    for child, parent in zip(chain, chain[1:]):
        if parent["facade_id"] == facade_id:
            return child["facade_id"]
    return ""


def speaks_for(facade_id: str, member_id: str) -> bool:
    """Whether ``facade_id`` is the facade of a Family that holds ``member_id``."""

    member_id = canonical_actor_id(member_id)
    return bool(facade_id and member_id) and any(
        family["facade_id"] == facade_id for family in families_around(member_id)
    )


def member_view(resident_id: str) -> dict[str, str]:

    record = resident_record_domain.find_resident_for_admission(resident_id) or {}
    return {"title": str(record.get("title") or "")}


def activity_participants(connection, family_ids):
    """Read business members and operating roles of several Families together."""
    participants = {fid: [] for fid in family_ids}
    for row in connection.execute("""
        SELECT family_id, resident_id FROM family_residents
        WHERE family_id = ANY(%s) AND role IN ('member', 'router', 'steward')
        ORDER BY family_id, resident_id
    """, (list(family_ids),)):
        participants[row['family_id']].append(row['resident_id'])
    return participants
