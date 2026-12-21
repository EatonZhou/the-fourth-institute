"""Permission decisions and resource synchronization for the active PAR scheme."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from . import administrators, runtime_ports

_defaults: dict[str, Any] = {}
_IMPLEMENTATION: Any = None


def active(*, read_only: bool = False) -> Any:
    """The PAR implementation of this process, loaded on first use."""
    from .par import PARPermissions
    generation = _defaults
    implementation = _IMPLEMENTATION
    if implementation is None:
        implementation = generation.get("active")
    if read_only:
        return PARPermissions(getattr(implementation, "store", None), read_only=True)
    if implementation is None:
        implementation = generation.setdefault("active", PARPermissions())
    return implementation


def install_storage() -> None:
    """Install the permission owner's schema before serving requests."""
    from .engine.store import Store
    from .paper_catalog import DDL

    from management_common.state import changes
    from .state_declaration import PERMISSIONS
    from management_common.portal.database import _database_schema
    source_ddl = ";\n".join(
        statement.as_string() for source in PERMISSIONS.stream_sources
        for statement in changes.source_ddl(_database_schema("permission"), source)
    )
    ddl = DDL.replace("{changes_schema}", changes.schema()) + source_ddl + ";"
    store = Store(extra_ddl=(("paper_catalog", ddl),))
    with store.database.transaction() as conn:
        changes.install(conn)
    store.install()


def install_published_builtins(documents):
    """Content installation after install_storage, from the verified source worker."""
    from .scheme.repository import install_published_builtins as install
    result = install(documents)
    forget_implementation()
    return result


def enforcement_enabled() -> bool:
    from .engine.store import Store

    # Reuse the store, never the switch value. A toggle must reach the next call.
    generation = _defaults
    store = generation.get("switch_store")
    if store is None:
        store = generation.setdefault("switch_store", Store())
    with store.read() as connection:
        row = store.execute(connection, "SELECT enforcement_enabled FROM {s}.state WHERE singleton").fetchone()
    return row is None or row["enforcement_enabled"]


def set_enforcement(actor: str, enabled: bool) -> dict[str, bool]:
    from .engine.store import Store

    if not administrators.is_administrator(actor):
        raise PermissionError("仅 Portal 管理员可切换权限系统")
    if type(enabled) is not bool:
        raise ValueError("enabled 必须是布尔值")
    store = Store()
    with store.transaction() as connection:
        store.lock_version(connection)
        changed = store.execute(connection, "UPDATE {s}.state SET enforcement_enabled = %s WHERE singleton "
                                "AND enforcement_enabled <> %s RETURNING singleton", (enabled, enabled)).fetchone()
        if changed:
            store.bump(connection)
    return {"enabled": enabled}


def _open_for(actor: str) -> bool:
    return _signed_in(actor) and not enforcement_enabled()


def paper_catalog_access(actor: str, cursor: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the next permission cursor and Paper IDs to recheck with the normal read policy."""
    from .paper_catalog import page

    return page(actor, cursor, active() if _signed_in(actor) and enforcement_enabled() else None)


def forget_implementation() -> None:
    """Load the PAR implementation afresh at the next question (tests, process store resets)."""
    from .access.identity_store import forget_account_reads

    global _IMPLEMENTATION, _defaults
    forget_account_reads()
    _IMPLEMENTATION = None
    _defaults = {}


def _principal(actor: Any):
    from management_common.principal.principal_core import actor_principal

    try:
        return actor_principal(str(actor or "").strip())
    except ValueError:
        return None


def _signed_in(actor: Any) -> bool:
    """A User or Resident, or the Portal itself: accepted at the Portal entry point."""
    principal = _principal(actor)
    return principal is not None and (principal.kind in {"user", "resident"}
                                      or (principal.kind == "service" and principal.id == "portal"))


# -- entry checks ---------------------------------------------------------------


def _upload_read(declaration, arguments, context):
    """Upload handles have the upload owner's authenticated-file read rule.

    This domain does not contain formal resource IDs or permission-tree nodes.
    Ordinary addresses continue through the configured PAR decision below.
    """
    if declaration.name not in {"ReadResource", "ResolveResource"}:
        return False
    from management_portal.permission_system.access import file_access_policy

    if file_access_policy.file_reference(arguments.get("address")) is None:
        return False
    file_access_policy.authorize(arguments["address"], actor=context.caller)
    return True


def authorize_instruction(declaration: Any, arguments: Mapping[str, Any], context: Any, *, instruction_id: str = "") -> None:
    """Raise InstructionError when the caller may not run this HATG call."""
    if _upload_read(declaration, arguments, context):
        return None
    if declaration.name == "SetPermissionSystemEnabled":
        if not administrators.is_administrator(context.caller):
            raise PermissionError("仅 Portal 管理员可切换权限系统")
        return None
    if _open_for(context.caller):
        if not administrators.when_disabled(context.caller, declaration.name):
            raise PermissionError("权限系统关闭时，平台管理操作仅限 Portal 管理员")
        return None
    if administrators.passes(context.caller, declaration.name, arguments):
        return None
    return active(read_only=declaration.name in PREVIEW_INSTRUCTIONS).authorize_instruction(declaration, arguments, context, instruction_id=instruction_id)


def authorize_reads(declaration: Any, arguments: list[Mapping[str, Any]], context: Any) -> list[Any]:
    """One refusal (or ``None``) per argument set of a read instruction, in order."""
    if declaration.name in {"ReadResource", "ResolveResource"}:
        results, remaining, positions = [None] * len(arguments), [], []
        from management_portal.hatg.contracts import normalize_error

        for index, item in enumerate(arguments):
            try:
                handled = _upload_read(declaration, item, context)
            except (ValueError, PermissionError) as error:
                results[index] = normalize_error(error)
                continue
            if not handled:
                positions.append(index)
                remaining.append(item)
        if remaining:
            decisions = ([None] * len(remaining) if _open_for(context.caller) else
                         active().authorize_reads(declaration, remaining, context))
            for index, decision in zip(positions, decisions):
                results[index] = decision
        return results
    if _open_for(context.caller):
        if not administrators.when_disabled(context.caller, declaration.name):
            from management_portal.hatg.contracts import InstructionError
            return [InstructionError("instruction.forbidden", "平台管理操作仅限 Portal 管理员")
                    for _ in arguments]
        return [None] * len(arguments)
    return active(read_only=declaration.name in PREVIEW_INSTRUCTIONS).authorize_reads(declaration, arguments, context)


def persistent_entry_versions(context, triples):
    """Yield (scheme, versions by entry ID, read error) in request order, without UI projections."""
    from management_portal.hatg.catalog import declaration
    from management_portal.hatg.contracts import normalize_error
    from .schemes import ENTRY_MAX

    listing = declaration("ListPermissionEntries")
    for start in range(0, len(triples), ENTRY_MAX):
        batch = triples[start:start + ENTRY_MAX]
        queries = [{"p": p, "a": a, "r": r, "temporary": False} for p, a, r in batch]
        matches, scheme_id = {}, ""
        errors = [None] * len(batch)
        try:
            errors = authorize_reads(listing, queries, context)
            allowed = [key for key, error in zip(batch, errors, strict=True) if error is None]
            if allowed:
                backend = active()
                with backend.store.read() as connection:
                    scheme_id = backend.schemes.active(connection)
                    matches = backend.store.scoped(scheme_id).persistent_entry_versions(connection, allowed)
        except Exception as exc:
            # A failed read must never be reported as an empty (successful) deletion.
            failure = normalize_error(exc)
            errors = [error or failure for error in errors]
        for key, error in zip(batch, errors, strict=True):
            yield scheme_id, matches.get(key, {}), error


def readable_ids(instruction: str, parameter: str, identifiers: Iterable[str], *, actor: str, entry: str = "web") -> set[str]:
    """The identifiers whose exact read ``instruction`` would allow ``actor``."""
    if _open_for(actor):
        return set(identifiers) if administrators.when_disabled(actor, instruction) else set()
    return active().readable_ids(instruction, parameter, identifiers, actor=actor, entry=entry)


def instruction_requirement(name: str) -> dict[str, Any]:
    """What a call of ``name`` needs under the active scheme, as GetInstructionSchema shows it.

    ``portal_admin`` states the Portal 管理员 guarantee (§3.1) for the instructions it covers,.
    """
    found = dict(active().instruction_requirement(name))
    guarantee = administrators.requirement(name)
    return {**found, "portal_admin": guarantee} if guarantee else found


# -- questions from business code ------------------------------------------------


def allows(actor: str, instruction: str, arguments: Mapping[str, Any] | None = None) -> bool:
    """Whether ``actor`` would pass the permission check of ``instruction`` called with ``arguments``.

    For a button or a setting guarded by one instruction, such as whether to
    show the account management page (``CreateUser``).
    """
    if instruction == "SetPermissionSystemEnabled":
        return administrators.is_administrator(actor)
    if _open_for(actor):
        return administrators.when_disabled(actor, instruction)
    if administrators.passes(actor, instruction, arguments):
        return True
    return active(read_only=instruction in PREVIEW_INSTRUCTIONS).allows(actor, instruction, dict(arguments or {}))


def allows_roles(actor: str, requirements: Iterable[tuple[str, str]]) -> bool:
    """Check explicit domain roles without inventing an ISA instruction.

    Callers provide the authenticated actor and exact resource roots. This is
    an internal permission port for domains whose operation runs in a script.
    It does not grant roles or resolve a host process into a user identity.
    """
    items = list(requirements)
    if not items or any(not action.startswith("@") or not resource for action, resource in items):
        return False
    return _open_for(actor) or active().allows_roles(actor, items)


def allows_elements(actor: str, requirements: Iterable[tuple[str, str]]) -> bool:
    """Domain owner recheck of registered A elements and actual resources, retaining custom rules."""
    items = list(requirements)
    if not items or any(not action or action.startswith("@") or not resource for action, resource in items):
        return False
    if _open_for(actor):
        return all(administrators.when_disabled(actor, action) for action, _ in items)
    return active().allows_elements(actor, items)


def allows_calls(actor, instruction, arguments):
    """Evaluate each complete call with its actual argument-dependent permission targets."""
    if not arguments:
        return []
    if instruction == "SetPermissionSystemEnabled":
        return [administrators.is_administrator(actor)] * len(arguments)
    if _open_for(actor):
        return [administrators.when_disabled(actor, instruction)] * len(arguments)
    decisions = active().allows_calls(actor, instruction, arguments)
    if instruction in administrators.REQUIREMENTS:
        return [allowed or administrators.passes(actor, instruction, args)
                for allowed, args in zip(decisions, arguments, strict=True)]
    return decisions


def element_decisions(actor, pairs):
    """Independent registered element decisions in input order, from a single scheme snapshot."""
    if not pairs:
        return []
    if _open_for(actor):
        return [administrators.when_disabled(actor, action) for action, _ in pairs]
    return active().element_decisions(actor, pairs)


def button_decisions(actor: str, calls: list[tuple[str, Mapping[str, Any] | None]]) -> tuple[bool, list[bool]]:
    """The stored switch and the individual page flags observed in this batch."""
    return active().button_decisions(actor, calls)


def allows_each(actor: str, instructions: Iterable[str], arguments: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Check each named button of one object, preserving declaration order."""
    names = list(dict.fromkeys(instructions))
    if not names:
        return {}
    _, allowed = button_decisions(actor, [(name, arguments) for name in names])
    return dict(zip(names, allowed, strict=True))


def permitted(
    actor: str, instruction: str, parameter: str, resource_ids: Iterable[str], *, batch: int = 500,
) -> Iterator[tuple[str, bool]]:
    """``(resource_id, allowed)`` in order: whether ``instruction`` would pass with ``parameter`` naming each resource.

    The requirements the scheme maps to ``parameter`` are decided (their
    resource types are not checked), together with its requirements on fixed
    R nodes; an instruction the scheme does not map asks its unmapped
    request, and requirements on other parameters pass.  Callers that need
    only the first answer stop iterating early.
    """
    if _open_for(actor):
        allowed = administrators.when_disabled(actor, instruction)
        for resource_id in resource_ids:
            yield resource_id, allowed
        return
    yield from active().permitted(actor, instruction, parameter, resource_ids, batch=batch)


def permitted_ids(actor: str, instruction: str, parameter: str, resource_ids: Iterable[str]) -> set[str]:
    """The resources among ``resource_ids`` on which ``permitted`` answers yes."""
    return {resource_id for resource_id, allowed in permitted(actor, instruction, parameter, resource_ids) if allowed}


def users_permitted(instruction: str, parameter: str, resource_id: str) -> list[str]:
    """Active Users with lasting grants for this instruction and resource."""
    return active().users_permitted(instruction, parameter, resource_id)


def user_categories() -> dict[str, str]:
    """The category of every User that is not a 一般用户 (``member``), in the active scheme."""
    from .categories import categories

    return categories().all()


def user_category(username: str) -> str:
    """``portal_admin``, ``member`` or ``intern``."""
    from .categories import categories

    return categories().of(str(username or "").strip())


def set_user_category(username: str, category: str, *, actor: str) -> bool:
    """Write a User's category into the account record (UpdateUser changes.category, the first administrator).

    Returns whether it changed.  The category and its P node change in the account transaction.
    """
    from .categories import accounts, category_name

    username, category = str(username or "").strip(), category_name(category)

    def place(connection: Any) -> None:
        active().sync_user(username, category=category, connection=connection)
    return accounts().set_category(username, category, actor=actor, before_commit=place)


def creation_fields(actor: str) -> dict[str, str]:
    """The creator fields a store writes into a new object's record: ``created_by`` and, when it applies, ``created_for``.

    An object created without an actor (an import) gets neither.
    """
    creator = str(actor or "").strip()
    behalf = on_behalf_of(creator) if creator else ""
    return {**({"created_by": creator} if creator else {}), **({"created_for": behalf} if behalf else {})}


# -- keeping the instance current -------------------------------------------------


def sync_resource(record: Mapping[str, Any], *, resource_type: str, connection: Any = None) -> bool:
    """An object was created or changed (or marked deleted); returns whether its permission facts changed.

    ``connection`` is the caller's open transaction on the Portal database,
    in which the object's own record is written: the object and its place in
    the trees commit together (decision_b820faf42218 §5.7).  Every fact comes
    from ``record``: its creator is ``created_by`` (and ``created_for``, see
    ``on_behalf_of``).
    """
    return active().sync_resource(record, resource_type=resource_type, connection=connection)


def register_project_permissions(record: Mapping[str, Any], users: list[str] | None, *, connection: Any) -> None:
    """Snapshot initial user grants in the same transaction as project creation."""
    active().register_project_permissions(record, users, connection=connection)


def on_behalf_of(actor: str) -> str:
    """The User whose input the running execution of Resident ``actor`` works on, or "".

    A store creating an object for ``actor`` records this User as the
    object's ``created_for``: a Resident creating while working on a User's
    input creates for that User too (decision_600ae27b0538 §4).  The
    execution is the one the current instruction call belongs to; it counts
    only while it is that Resident's running execution.
    """
    from management_common.execution.association import current_execution_id
    from management_common.principal.principal_core import actor_principal

    execution_id = current_execution_id()
    try:
        principal = actor_principal(str(actor or "").strip())
    except ValueError:
        return ""
    if principal.kind != "resident" or not execution_id:
        return ""
    return runtime_ports.society_facts().execution_initiator(principal.id, execution_id)



def unregister_resources(resource_ids: Iterable[str], *, connection: Any = None) -> list[str]:
    """Deleted objects leave the trees with every entry that names them."""
    return active().unregister_resources(list(resource_ids), connection=connection)


def sync_user(username: str, *, deleted: bool = False, connection: Any = None) -> None:
    """A User account was created or deleted, in ``connection``: the account's transaction (decision_b820faf42218 §5.7)."""
    return active().sync_user(username, deleted=deleted, connection=connection)


def rename_element(connection: Any, old_id: str, new_id: str, *, apply: bool) -> int:
    """Enlist typed Project nodes, credentials and member targets in the rename.

    Applies to every saved scheme.
    Returns the number of changed P/R paths; evidence and declarations stay put.
    """
    from .inline import rename_paths

    return rename_paths(connection, old_id, new_id, apply=apply)


def activate_prepared_task_credentials(connection: Any, resident_id: str, message_id: str) -> int:
    """Society only: enable staged grants inside canonical input acceptance, before wakeup.

    This internal hook does not prove admission. Its caller has validated the
    stored issuer/intent and inserted the input in this same transaction.
    It is not a public permission instruction and never initializes storage.
    """
    from .inline import activate_prepared

    return activate_prepared(connection, str(resident_id or "").strip(), str(message_id or "").strip())


def activate_approved_task_credentials(connection: Any, *, issuer: str, resident_id: str,
                                       message_id: str, credentials: list[dict[str, str]],
                                       source_resident_id: str = "", source_digest: str = "") -> int:
    """Society approval admission: verify the stored exact scope and enable it in this TX.

    The caller proves the durable question, issuer, final recipient and exact
    answer input. This owner checks the whole credential set and current issuer
    rights. A failure must abort admission. All-active exact retries return zero;
    missing, revoked, expired or changed grants are never recreated.
    """
    from .temporary import activate_approved

    return activate_approved(connection, issuer=issuer, resident_id=resident_id,
                             message_id=message_id, credentials=credentials,
                             source_resident_id=source_resident_id, source_digest=source_digest)


def end_task_credentials(connection: Any, resident_id: str, message_id: str) -> int:
    """A Resident's input ended (completed, failed, cancelled): the temporary credentials lent with that message end too.

    ``connection`` records the input's end.
    """
    from .inline import end_with_input

    return end_with_input(connection, str(resident_id or "").strip(), str(message_id or "").strip())


def maintain() -> None:
    """Periodic cleanup: expired temporary credentials."""
    return active().maintain()


# -- permission instructions ------------------------------------------------------


def request_permission(connection: Any, *, issuer: str, resident_id: str, message_id: str,
                       credentials: list[dict[str, str]], source_digest: str,
                       bound_input_message_id: str, execution_id: str, source_resident_id: str,
                       expires_in_seconds: int | None = None) -> dict[str, Any]:
    """Society's authenticated current-input proof, in its locked transaction."""
    from . import inline, user_authorization
    from .personal_ama import owner_of
    from .schemes import instruction_errors
    from management_portal.permission_system.access.identity_store import lock_active_user

    principal = _principal(issuer)
    if principal is None or principal.kind not in {"user", "resident"}:
        raise PermissionError("授权来源必须是已认证的 User 或 Resident")
    implementation = active()
    _scheme, initial_engine, _instance = implementation.current()
    with instruction_errors():
        with initial_engine.store.transaction(connection) as connection:
            inline.lock(connection, bound_input_message_id)
            if principal.kind == "user":
                lock_active_user(connection, issuer)
            else:
                owner = owner_of(issuer)
                if owner:
                    lock_active_user(connection, owner)
            initial_engine.store.lock_version(connection)
            # The scheme may have changed before we acquired the version lock.
            scheme, engine, _instance = implementation.current()
            return user_authorization.request(
                engine, scheme, connection, issuer=issuer, resident_id=resident_id,
                message_id=message_id, credentials=credentials, source_digest=source_digest,
                bound_input_message_id=bound_input_message_id, execution_id=execution_id,
                source_resident_id=source_resident_id, expires_in_seconds=expires_in_seconds,
            )


PREVIEW_INSTRUCTIONS = frozenset({
    "GetPermissionSchemeCreatePreview", "GetPermissionSchemeUpdatePreview", "GetPermissionSchemeActivationPreview",
    "GetLineageChangesPreview", "GetTemplateCreatePreview", "GetTemplateUpdatePreview", "GetTemplateApplyPreview",
})


def manage(instruction: str, arguments: Mapping[str, Any], *, actor: str, collect_facts: Callable[[], list] | None = None,
           expected_version: Any = None, derive_arguments: Callable[..., Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Answer a permission instruction (schemes, nodes, entries, checks, temporary credentials).

    ``expected_version`` is the call envelope's version token for the scheme or entry the call targets.
    ``derive_arguments`` is an application-supplied read-only owner port for
    instruction checks: (instruction, arguments, *, actor, principal_id).
    ``actor`` is the authenticated reader; ``principal_id`` is only the subject
    being checked. The port must not run the operation or impersonate its subject.
    """
    if not _signed_in(actor):
        from management_portal.hatg.contracts import InstructionError
        raise InstructionError("instruction.forbidden", "需要已登录的 User 或 Resident")
    return active(read_only=instruction in PREVIEW_INSTRUCTIONS).manage(instruction, dict(arguments), actor=actor, collect_facts=collect_facts,
                           expected_version=expected_version, derive_arguments=derive_arguments)


OFF_PROMPT_RULE = "权限系统当前关闭：业务操作不按权限方案检查，平台管理操作仅限 Portal 管理员；个人 AMA 归所有者等领域规则照常生效。"


def prompt_rule() -> str:
    """One sentence telling a Resident how its calls are checked."""
    return active().prompt_rule() if enforcement_enabled() else OFF_PROMPT_RULE
