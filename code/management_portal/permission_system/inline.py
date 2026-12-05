"""Changes other services make to the saved instances inside their own transactions.

All of them run with the permission system on or off, on the rows of every
scheme's saved instance, in plain SQL on the permission schema; nothing
here imports the PAR implementation.

- ``end_with_input``: SocietyService moves a Resident's input to completed,
  failed or cancelled, and the temporary credentials lent to that Resident
  with that message end in the same transaction (decision_b820faf42218
  §5.6).  Issuing a credential for a message takes the same lock (``lock``),
  so a credential issued while the input ends is either seen and deleted,
  or refused because the input has ended.
- ``activate_prepared``: SocietyService admits a Resident's input, and the
  pending task credentials prepared for that message are enabled in the
  admission transaction.
- ``rename_paths``: a Project's ID changes; the tree paths that name it are
  rewritten so the renamed Project keeps its place and its rows.

Either change bumps the instance version when it touched rows, so every
process drops its decision cache.
"""
from __future__ import annotations

from typing import Any

_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))"


def _schema() -> str:
    from management_common.portal.database import _database_schema

    return '"' + _database_schema("permission") + '"'


def _exists(connection: Any, table: str) -> bool:
    return bool(connection.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0])


def _bump(connection: Any, schema: str) -> None:
    from management_common.portal.database import portal_database
    from .versions import invalidate_after_commit

    connection.execute(f"INSERT INTO {schema}.state (singleton, version) VALUES (TRUE, 1)"
                       f" ON CONFLICT (singleton) DO UPDATE SET version = {schema}.state.version + 1")
    invalidate_after_commit(portal_database(schema="permission"), "permission", connection)


def lock(connection: Any, message_id: str) -> None:
    connection.execute(_LOCK, ("permission-message:" + message_id,))


def end_with_input(connection: Any, resident_id: str, message_id: str) -> int:
    """Delete the credentials lent to ``resident_id`` with ``message_id``; returns how many."""
    if not message_id or not resident_id:
        return 0
    schema = _schema()
    if not _exists(connection, f"{schema}.scheme_entries"):
        return 0
    lock(connection, message_id)
    rows = connection.execute(f"DELETE FROM {schema}.scheme_entries WHERE message_id = %s AND p_node = %s"
                              " AND expires_at IS NOT NULL RETURNING entry_id", (message_id, resident_id)).fetchall()
    if _exists(connection, f"{schema}.prepared_task_credentials"):
        connection.execute(f"UPDATE {schema}.prepared_task_credentials SET state='ended' "
                           "WHERE recipient=%s AND message_id=%s AND state<>'ended'", (resident_id, message_id))
    if rows:
        _bump(connection, schema)
    return len(rows)


def activate_prepared(connection: Any, resident_id: str, message_id: str) -> int:
    """Trusted Society admission hook, joining its input transaction without initialization.

    Only the recorded pending entries are enabled. Revoked/expired grants
    become terminal receipts; unrelated disabled rows are never enabled.
    """
    if connection is None or not resident_id or not message_id:
        raise ValueError("受理启用需要真实输入事务、Resident 和消息 ID")
    schema = _schema()
    lock(connection, message_id)
    if not _exists(connection, f"{schema}.prepared_task_credentials"):
        return 0
    rows = connection.execute(f"SELECT * FROM {schema}.prepared_task_credentials "
                              "WHERE recipient=%s AND message_id=%s AND state='pending' FOR UPDATE",
                              (resident_id, message_id)).fetchall()
    count = 0
    for receipt in rows:
        identity = (receipt["scheme_id"], receipt["credential_id"])
        loan = connection.execute(f"SELECT *, expires_at>clock_timestamp() AS live FROM {schema}.scheme_entries "
                                  "WHERE scheme_id=%s AND entry_id=%s FOR UPDATE", identity).fetchone()
        state = "ended"
        if loan is not None and loan["live"]:
            if (not loan["disabled"] or loan["effect"] != "permit" or
                    (loan["p_node"], loan["message_id"], loan["a_node"], loan["r_node"], loan["issued_by"]) !=
                    (resident_id, message_id, receipt["a_node"], receipt["r_node"], receipt["issuer"])):
                raise ValueError("待启用凭证与原任务回执不匹配，拒绝受理")
            connection.execute(f"UPDATE {schema}.scheme_entries SET disabled=FALSE,version=version+1 "
                               "WHERE scheme_id=%s AND entry_id=%s", identity)
            state = "active"
            count += 1
        connection.execute(f"UPDATE {schema}.prepared_task_credentials SET state=%s "
                           "WHERE scheme_id=%s AND credential_id=%s", (state, *identity))
    if count:
        _bump(connection, schema)
    return count


def rename_paths(connection: Any, old_id: str, new_id: str, *, apply: bool) -> int:
    """Rename a Project's saved instance references, never arbitrary strings.

    The typed Project anchors decide which P/R trees participate. A same-named
    user/action in another tree or saved scheme is not a Project. Entry IDs,
    issuers, authorization evidence and source/merge documents remain facts.
    The return value is the number of affected tree paths (the public report).
    """
    if connection is None or old_id == new_id:
        return 0
    schema = _schema()
    if not _exists(connection, f"{schema}.scheme_nodes"):
        return 0
    if apply:
        # Match the permission issuance fence; no schema installation here.
        connection.execute(f"INSERT INTO {schema}.state (singleton,version) VALUES (TRUE,0) ON CONFLICT DO NOTHING")
        connection.execute(f"SELECT version FROM {schema}.state FOR UPDATE").fetchall()
    anchors = connection.execute(f"SELECT scheme_id,tree FROM {schema}.scheme_nodes WHERE id=%s AND kind='project' AND tree IN ('P','R')",
                                 (old_id,)).fetchall()
    count = 0
    schemes = sorted({row['scheme_id'] for row in anchors})
    for tree in ('P', 'R'):
        ids = sorted({row['scheme_id'] for row in anchors if row['tree'] == tree})
        if not ids:
            continue
        where = "scheme_id=ANY(%s) AND tree=%s AND path @> ARRAY[%s]::text[]"
        params = (ids, tree, old_id)
        if not apply:
            count += connection.execute(f"SELECT count(*) FROM {schema}.scheme_nodes WHERE {where}", params).fetchone()[0]
            continue
        count += connection.execute(
            f"UPDATE {schema}.scheme_nodes SET id=CASE WHEN id=%s THEN %s ELSE id END, "
            "parent=CASE WHEN parent=%s THEN %s ELSE parent END, path=array_replace(path,%s,%s) "
            f"WHERE {where}", (old_id,new_id,old_id,new_id,old_id,new_id,*params)).rowcount
        column = 'p_node' if tree == 'P' else 'r_node'
        connection.execute(f"UPDATE {schema}.scheme_entries SET {column}=%s,version=version+1 WHERE scheme_id=ANY(%s) AND {column}=%s",
                           (new_id,ids,old_id))
        if tree == 'R':
            for table in ('user_authorizations', 'prepared_task_credentials'):
                if _exists(connection, f"{schema}.{table}"):
                    connection.execute(f"UPDATE {schema}.{table} SET r_node=%s WHERE scheme_id=ANY(%s) AND r_node=%s",
                                       (new_id,ids,old_id))
    if apply and schemes:
        from psycopg.types.json import Jsonb
        # Fact.relations is exactly (relation, principal, target). A principal
        # changes only in schemes whose P node is this typed Project; a same-
        # named User in other schemes and the relation name stay unchanged.
        principal_schemes = {row['scheme_id'] for row in anchors if row['tree'] == 'P'}
        rows = connection.execute(f"SELECT scheme_id,object_id,relations FROM {schema}.scheme_objects WHERE scheme_id=ANY(%s) FOR UPDATE",
                                  (schemes,)).fetchall()
        for row in rows:
            relations = [list(value) for value in row['relations']]
            after = [[value[0],
                      new_id if row['scheme_id'] in principal_schemes and value[1] == old_id else value[1],
                      new_id if value[2] == old_id else value[2]] if len(value) == 3 else value
                     for value in relations]
            object_id = new_id if row['object_id'] == old_id else row['object_id']
            if object_id != row['object_id'] or after != relations:
                connection.execute(f"UPDATE {schema}.scheme_objects SET object_id=%s,relations=%s WHERE scheme_id=%s AND object_id=%s",
                                   (object_id,Jsonb(after),row['scheme_id'],row['object_id']))
        _bump(connection, schema)
    return count
