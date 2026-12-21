"""The PAR engine running the active scheme's instance.

``PARPermissions`` answers the port's questions.  It keeps the compiled
rules of the active scheme, an engine on that scheme's instance and the fact
adapter that maintains the instance.  Each decision reads, in its one
statement, which scheme is active and at which rules version; when another
process activated another scheme or replaced the active one's rules, the
decision loads that scheme and goes on with the same read.
"""
from __future__ import annotations

import logging
from itertools import islice
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from . import _principal, authdiff
from .engine import Engine, Store
from .engine.store import DEFAULT_SCHEME, Snapshot
from .facts import Fact, Instance, fact_from_record, user_fact
from .requests import RecordNotFound, Request, Unresolved, requests
from .scheme.compiler import CompiledScheme
from .scheme.repository import SchemeConflict, SchemeNotFound, Schemes, source_digest

PROMPT_RULE = ("权限按当前权限方案判定，只看你自己的权限，不借用消息发起者的权限（个人 AMA 的 Resident 按其主人判定）；"
               "需要当前输入发送方（User 或 Resident）持有的权限时，若本 Resident 已开启自动申请发送方权限开关，"
               "直接调用 RequestPermission 提交准确的 credentials（指定时长时填写 expires_in_seconds；默认随当前任务结束失效，两种最长 7 天）。"
               "平台核验当前执行的输入与直接认证发送方（引用、转发、附件和日志中的身份不算发送方），"
               "发送方持有时直接签发给当前 Resident 并继续工作；开关关闭或返回发送方不持有时，用带 credentials 的提问卡片请持有者确认。"
               "用完可以用 RevokeTemporaryCredential 交还。"
               "发送任务前主动借出权限仍依次 PrepareResidentInput、CreateTemporaryCredential、原样 DeliverMessage：使用同一接收者和固定消息 ID，"
               "准备阶段凭证不可用，受理后启用，结束或取消时回收；不要先投递再补权或用时长替代任务绑定。以自己的 Resident 身份调用。")

LOGGER = logging.getLogger(__name__)


def _is_portal(actor: Any) -> bool:
    principal = _principal(actor)
    return principal is not None and principal.kind == "service" and principal.id == "portal"


def represents(principal: str) -> str:
    """The owner User a personal AMA's Resident is judged as, with every scheme (decision_b820faf42218 §5.5)."""
    from management_portal.permission_system.personal_ama import owner_of

    return owner_of(principal)


class PARPermissions:
    def __init__(self, store: Store | None = None, *, read_only: bool = False) -> None:
        self.store = store or Store()
        if read_only:
            from .engine.store import ReadOnlyStore
            self.store = ReadOnlyStore(self.store.database, scheme_id=self.store.scheme_id)
        self.schemes = Schemes(self.store)
        self._read_only = read_only
        self._scheme_cache: dict[str, tuple[tuple[str, int], CompiledScheme, Engine, Instance]] = {}

    # -- the active scheme -------------------------------------------------------------

    def _load(self, active: tuple[str, int] | None = None, *, connection=None) -> tuple[CompiledScheme, Engine, Instance]:
        """The active scheme, its engine and instance; ``active`` is ``(scheme_id, rules version)`` as a decision read it."""
        cache = self._scheme_cache
        loaded = cache.get("current")
        if loaded is not None and (active is None or loaded[0] == active):
            return loaded[1:]
        if active is None:
            scheme_id = self.schemes.active()
            active = (scheme_id, self.schemes.version(scheme_id))
        try:
            scheme = self.schemes.compiled(active[0], connection)
        except SchemeNotFound:
            scheme = self.schemes.compiled(DEFAULT_SCHEME, connection)
        # Rules a release changed keep working on the saved instance until it is generated again.
        store = self.store.scoped(scheme.scheme_id)
        represent = represents
        if self._read_only:
            from .personal_ama import readonly_owners_of
            represent = lambda principal: readonly_owners_of([principal]).get(principal, "")
        engine = Engine(scheme.trees, store, represents=represent)
        instance = Instance(scheme, store)
        cache["current"] = (active, scheme, engine, instance)
        return scheme, engine, instance

    def current(self) -> tuple[CompiledScheme, Engine, Instance]:
        """The active scheme as it is now (one read of which scheme is active)."""
        scheme_id = self.schemes.active()
        return self._load((scheme_id, self.schemes.version(scheme_id)))

    def forget(self) -> None:
        self._scheme_cache = {}

    def _decide(self, principal: str, items: list[tuple[str, str]], *, trace=None):
        """Decisions under the active scheme for fixed ``(action, resource)`` items."""
        scheme, _items, decisions = self._decide_built(principal, lambda _scheme: items, trace=trace)
        return scheme, decisions

    def _decide_built(self, principal: str, build: Callable[[CompiledScheme], list[tuple[str, str]]], *, deny_only=None, trace=None):
        """Decisions for the items ``build`` makes from the active scheme's instruction map.

        One read gives the version number, the active scheme and the paths.
        When it shows another scheme or rules version than this process holds,
        that scheme is loaded and the items are made again from its map; only
        then are the paths read a second time, from its instance.
        """
        held = self._load()[0]
        items = build(held)
        if not items:
            return held, items, []
        snapshot: Snapshot = self.store.snapshot(principal, list(dict.fromkeys(resource for _action, resource in items)),
                                                 active=True)
        scheme, engine, _instance = self._load((snapshot.scheme_id, snapshot.scheme_version))
        if scheme is not held or scheme.scheme_id != snapshot.scheme_id:
            items = build(scheme)
            snapshot = engine.snapshot(principal, [resource for _action, resource in items])
        guards = deny_only() if deny_only is not None else frozenset()
        decisions = engine.decide(principal, items, snapshot=snapshot, deny_only=guards, trace=trace)
        return scheme, items, decisions

    # -- entry checks -------------------------------------------------------------------

    def _request_builder(self, scheme: CompiledScheme, name: str, *, caller: str):
        """Bind one published declaration. Each call still resolves its own arguments and records."""
        from .operation_elements import arguments as operation_arguments

        self.schemes.require_current_declaration(name)
        readers = self._readers() if any(slot.via for slot in scheme.slots(name)) else None

        def build(arguments: Mapping[str, Any]) -> list[Request]:
            return requests(scheme, name, operation_arguments(name, arguments), readers=readers, caller=caller)

        return build

    def _scoped_request_builder(self, scheme, instruction, caller, arguments):
        """Bind the same resource scopes for batch enforcement and the permission inspector."""
        from . import resource_scopes

        make_requests = self._request_builder(scheme, instruction, caller=caller)
        if instruction not in resource_scopes.TODO_OPERATIONS:
            return make_requests
        users = resource_scopes.targets(instruction, arguments)

        def build(args):
            return resource_scopes.requests(
                instruction, args, caller, users, make_requests(args),
                actions=scheme.source.get("mailbox_todo_actions"),
                scope=scheme.source.get("mailbox_todo_scope", "user"))

        return build

    def _requests(self, scheme: CompiledScheme, name: str, arguments: Mapping[str, Any], *, caller: str = "") -> list[Request]:
        return self._request_builder(scheme, name, caller=caller)(arguments)

    def _readers(self) -> dict[str, Any]:
        """Who reads each record a ``via`` slot names (vocabulary.RECORDS): the code that keeps it."""
        from .runtime_ports import backend_readers
        from management_portal.hatg.kernel import receipt_scopes

        return {"permission_entry": self._entries, "instruction_execution": receipt_scopes,
                **backend_readers()}

    def _entries(self, entry_ids: list[str], arguments: Mapping[str, Any]) -> dict[str, dict[str, str]]:
        """Saved entries of the scheme the call names (the active one when omitted), for ``via: permission_entry.r``."""
        scheme_id = str(arguments.get("scheme_id") or "").strip() or self.schemes.active()
        store = self.store.scoped(scheme_id)
        with store.read() as connection:
            found = store.entries(connection, where="entry_id = ANY(%s)", parameters=(entry_ids,))
        return {entry.entry_id: {"r": entry.r} for entry in found}

    def authorize_instruction(self, declaration, arguments, context, *, instruction_id=""):
        error = self._check(declaration, [arguments], context)[0]
        if error is not None:
            raise error

    def authorize_reads(self, declaration, arguments, context):
        if declaration.mutates:
            raise ValueError("authorize_reads only accepts read instructions")
        return self._check(declaration, arguments, context)

    def _check(self, declaration, arguments, context, *, log: bool = True) -> list[Any]:
        """One refusal (or None) per argument set; all requests are decided in one engine call."""
        from management_portal.hatg.contracts import InstructionError, normalize_error

        if not arguments:
            return []
        if _is_portal(context.caller):
            return [None] * len(arguments)
        errors: list[Any] = [None] * len(arguments)
        per_call: list[list[Request]] = []
        # A scoped veto and an ordinary positive requirement can name the same
        # action and resource. Keep those decisions separate. Presentation and
        # error targets remain per call even when the decision is shared.
        flat: dict[tuple[str, str, bool], int] = {}

        def key(request: Request):
            return request.action, request.resource, request.deny_only

        def build(scheme: CompiledScheme) -> list[tuple[str, str]]:
            errors[:] = [None] * len(arguments)
            per_call.clear()
            flat.clear()
            try:
                make_requests = self._scoped_request_builder(scheme, declaration.name, context.caller, arguments)
            except (PermissionError, ValueError, KeyError) as exc:
                errors[:] = [normalize_error(exc) for _ in arguments]
                return []
            for index, args in enumerate(arguments):
                try:
                    per_call.append(make_requests(args))
                except Unresolved as exc:
                    errors[index] = InstructionError("instruction.invalid_arguments", str(exc))
                    per_call.append([])
                except RecordNotFound as exc:
                    errors[index] = InstructionError("instruction.not_found", str(exc))
                    per_call.append([])
                except (PermissionError, ValueError, KeyError) as exc:
                    errors[index] = normalize_error(exc)
                    per_call.append([])
            for items in per_call:
                for request in items:
                    flat.setdefault(key(request), len(flat))
            return [(action, resource) for action, resource, _ in flat]

        scheme, _items, decisions = self._decide_built(
            context.caller, build,
            deny_only=lambda: frozenset(index for (_, _, guard), index in flat.items() if guard))
        if not flat:
            return errors
        for index, items in enumerate(per_call):
            for request in items:
                decision = decisions[flat[key(request)]]
                if decision.allowed:
                    continue
                errors[index] = self._denied(declaration, request, decision, scheme)
                # One line per refusal, so a refused instruction can be traced to its rule.
                if log:
                    LOGGER.warning("permission refused: caller=%s instruction=%s target=%s a=%s reason=%s",
                                   context.caller, declaration.name, request.resource,
                                   request.slot.a if request.slot is not None else "", decision.reason)
                break
        return errors

    @staticmethod
    def _denied(declaration, request: Request, decision, scheme: CompiledScheme):
        """A denied read looks like a missing object (decision_898b8911a2ff "返回格式")."""
        from management_portal.hatg.contracts import InstructionError

        a = request.slot.a if request.slot is not None else ""
        node = scheme.trees["A"].nodes.get(a)
        needed = (node.title or a) if node is not None else a
        target = request.display_resource or request.resource
        message = (f"无权对 {target} 执行 {declaration.name}" + (f"：需要 {needed}" if needed else "")
                   + ("（命中 deny 表项）" if decision.reason == "denied" else ""))
        details = {"target_id": target, "action": request.action, "reason": decision.reason}
        if a:
            details["a"] = a
        if decision.deny is not None:
            details["deny_entry_id"] = decision.deny.entry_id
        code = "instruction.forbidden" if declaration.mutates else "instruction.not_found"
        return InstructionError(code, message, details=details)

    def readable_ids(self, instruction, parameter, identifiers, *, actor, entry="web"):
        from management_portal.tools.tool_contracts import permission_declaration as declaration
        from management_portal.hatg.contracts import InstructionContext
        from management_portal.permission_system.access.portal_access_control import is_active_user_or_resident

        ids = list(dict.fromkeys(str(value) for value in identifiers if value))
        if not ids or not is_active_user_or_resident(actor):
            return set()
        # A filter, not a refused call: what it leaves out is not logged.
        errors = self._check(declaration(instruction), [{parameter: value} for value in ids],
                             InstructionContext(caller=actor, entry=entry), log=False)
        return {value for value, error in zip(ids, errors) if error is None}

    def instruction_requirement(self, name):
        return self._load()[0].describe(name)

    # -- questions ------------------------------------------------------------------

    def allows(self, actor, instruction: str, arguments: Mapping[str, Any]) -> bool:
        if _is_portal(actor):
            return True
        principal = _principal(actor)
        if principal is None or principal.kind not in {"user", "resident"}:
            return False
        return self.passes(principal.id, instruction, arguments)

    def button_decisions(self, actor, calls):
        """Share reads across ordinary buttons without combining their requirements."""
        from . import PREVIEW_INSTRUCTIONS, administrators, enforcement_enabled, resource_scopes

        enabled = enforcement_enabled()
        principal = _principal(actor)
        signed_in = principal is not None and principal.kind in {"user", "resident"}
        portal = _is_portal(actor)
        answers = [False] * len(calls)
        checks = []
        for index, (name, arguments) in enumerate(calls):
            if name == "SetPermissionSystemEnabled":
                answers[index] = administrators.is_administrator(actor)
            elif not enabled and (signed_in or portal):
                answers[index] = administrators.when_disabled(actor, name)
            elif portal or administrators.passes(actor, name, arguments):
                answers[index] = True
            elif signed_in:
                args = arguments or {}
                if name in PREVIEW_INSTRUCTIONS:
                    answers[index] = PARPermissions(self.store, read_only=True).passes(principal.id, name, args)
                elif resource_scopes.applies(name, args):
                    answers[index] = self.passes(principal.id, name, args)
                else:
                    checks.append((index, name, args))
        if checks:
            self._ordinary_checks(principal.id, checks, answers)
        return enabled, answers

    def allows_roles(self, actor, items: list[tuple[str, str]]) -> bool:
        principal = _principal(actor)
        if principal is None or principal.kind not in {"user", "resident"}:
            return _is_portal(actor)
        scheme, decisions = self._decide(principal.id, items)
        # A missing role must not fall through to the scheme's default node.
        return (bool(items) and all(action in scheme.trees["A"].nodes for action, _ in items)
                and len(decisions) == len(items) and all(item.allowed for item in decisions))

    def allows_elements(self, actor, items: list[tuple[str, str]]) -> bool:
        return bool(items) and all(self.element_decisions(actor, items))

    def element_decisions(self, actor, items):
        principal = _principal(actor)
        if principal is None or principal.kind not in {"user", "resident"} or not items:
            return [_is_portal(actor)] * len(items)
        admitted = set()
        for name in {action.split(":", 1)[0] for action, _ in items}:
            try:
                self.schemes.require_current_declaration(name)
            except PermissionError:
                continue
            admitted.add(name)
        scheme, decisions = self._decide(principal.id, items)
        elements = {slot.element for name in admitted for slot in scheme.slots(name)}
        return [action in elements and action.split(":", 1)[0] in admitted and decision.allowed
                for (action, _), decision in zip(items, decisions, strict=True)]

    def allows_calls(self, actor, instruction, arguments):
        from management_portal.tools.tool_contracts import permission_declaration
        from management_portal.hatg.contracts import InstructionContext
        principal = _principal(actor)
        if not arguments or principal is None or principal.kind not in {"user", "resident"}:
            return [_is_portal(actor)] * len(arguments)
        errors = self._check(permission_declaration(instruction), arguments,
                             InstructionContext(caller=principal.id, entry="web"), log=False)
        return [error is None for error in errors]

    def _elements(self, scheme: CompiledScheme, instruction: str, parameter: str) -> list[str] | None:
        """The A elements deciding ``parameter`` of ``instruction``; ``None`` when nothing does."""
        slots = scheme.slots(instruction)
        if not slots:
            return [instruction]
        # A via slot's argument names records, a place slot's a type: neither is the resource asked about here.
        return [slot.element for slot in slots if slot.argument == parameter and not slot.via and not slot.place] or None

    def permitted(self, actor, instruction: str, parameter: str, resource_ids, *, batch) -> Iterator[tuple[str, bool]]:
        principal = _principal(actor)
        if _is_portal(actor) or principal is None or principal.kind not in {"user", "resident"}:
            allowed = _is_portal(actor)
            for resource_id in resource_ids:
                yield resource_id, allowed
            return
        from . import resource_scopes

        if batch <= 0:
            raise ValueError("batch must be positive")
        iterator = iter(resource_ids)
        scoped = resource_scopes.TODO_RESOURCE_ARGUMENTS.get(instruction) == parameter
        while chunk := list(islice(iterator, batch)):
            if scoped and any(resource_scopes.resource_id(instruction, {parameter: item}) for item in chunk):
                # The scoped path binds and checks the declaration in _check.
                allowed = self.allows_calls(principal.id, instruction, [{parameter: item} for item in chunk])
                yield from zip(chunk, allowed, strict=True)
            else:
                yield from self._permitted_chunk(principal.id, instruction, parameter, chunk)

    def _permitted_chunk(self, principal, instruction, parameter, chunk):
        shape = {}

        def build(scheme: CompiledScheme) -> list[tuple[str, str]]:
            self.schemes.require_current_declaration(instruction)
            slots = scheme.slots(instruction)
            fixed = ([(slot.element, slot.resource) for slot in slots
                      if slot.resource and not (slot.fallback_for and slot.fallback_for == parameter)] if slots
                     else [(instruction, scheme.unmapped_resource)])
            elements = [slot.element for slot in slots if slot.argument == parameter and not slot.via and not slot.place]
            shape.update(fixed=len(fixed), elements=len(elements))
            return fixed + [(element, resource_id) for resource_id in chunk for element in elements]

        try:
            _scheme, _items, decisions = self._decide_built(principal, build)
        except PermissionError:
            yield from ((item, False) for item in chunk)
            return
        fixed_allowed = all(decision.allowed for decision in decisions[:shape["fixed"]])
        answers = decisions[shape["fixed"]:]
        width = shape["elements"]
        for offset, resource_id in enumerate(chunk):
            yield resource_id, fixed_allowed and all(
                decision.allowed for decision in answers[offset * width:(offset + 1) * width])

    def users_permitted(self, instruction: str, parameter: str, resource_id: str) -> list[str]:
        """Active Users whose own enabled permits reach every element deciding ``parameter`` on the resource or an ancestor.

        A permit on a User category's node speaks for each User of that category;
        permits on the nodes above (every User, every principal) name nobody in particular.
        """
        from management_portal.permission_system.access.portal_access_control import get_portal_access_store

        from .categories import DEFAULT, categories

        try:
            self.schemes.require_current_declaration(instruction)
        except PermissionError:
            return []
        scheme, engine, _instance = self._load()
        store = engine.store
        elements = self._elements(scheme, instruction, parameter) or []
        if not scheme.slots(instruction):
            resource_id = scheme.unmapped_resource
        path = engine.path("R", resource_id, store.paths("R", [resource_id]).get(resource_id))
        access = get_portal_access_store()
        category_nodes = set(scheme.user_categories.values())
        stored = categories().all() if category_nodes else {}

        def members(node: str) -> set[str]:
            names = {username for username, category in stored.items() if scheme.user_categories.get(category) == node}
            if scheme.user_categories.get(DEFAULT) == node:
                # 一般用户 are the Users without a stored category.
                names |= {username for username in access.snapshot()["users"] if username not in stored}
            return names

        found: set[str] | None = None
        for element in elements:
            a_path = engine.a_path(element)
            with store.read() as connection:
                rows = store.execute(
                    connection, "SELECT DISTINCT p_node FROM {s}.scheme_entries WHERE scheme_id = %s AND effect = 'permit'"
                    " AND NOT disabled AND r_node = ANY(%s) AND a_node = ANY(%s) AND (expires_at IS NULL OR expires_at > now())",
                    (store.scheme_id, list(path), list(a_path))).fetchall()
            holders = {row["p_node"] for row in rows}
            for node in holders & category_nodes:
                holders |= members(node)
            found = holders if found is None else found & holders
        users = []
        for node in sorted(found or ()):
            principal = _principal(node)
            if principal is not None and principal.kind == "user" and access.is_active(principal.id):
                users.append(principal.id)
        return users

    # -- the instance -------------------------------------------------------------------

    # Instance writers use the selected scheme on each write.

    def sync_resource(self, record: Mapping[str, Any], *, resource_type: str, connection=None) -> bool:
        return self.current()[2].sync([fact_from_record(record, resource_type)], connection=connection)

    def register_project_permissions(self, record: Mapping[str, Any], users: list[str] | None, *, connection: Any) -> None:
        """Snapshot initial user grants in the same transaction as project creation."""
        scheme, _, instance = self.current()
        fact = fact_from_record(record, "project")
        instance.sync([fact], connection=connection)
        if not scheme.source.get("new_project_admins"):
            if users is not None:
                raise ValueError("当前方案未开启项目初始授权")
            return
        store = instance.store
        if users is None:
            selected = set()
            cursor = ""
            while True:
                page = store.children("P", scheme.user_categories["portal_admin"], after=cursor, connection=connection)
                if not page:
                    break
                selected.update(row["id"] for row in page if row["kind"] == "user")
                cursor = page[-1]["id"]
            # Include the creating User, never a Resident of a different project.
            paths = store.paths("P", fact.creators, connection)
            selected.update(u for u, path in paths.items() if path[-2] in scheme.user_categories.values())
        else:
            if not isinstance(users, list) or any(not isinstance(u, str) or not u.strip() for u in users):
                raise ValueError("project_users 必须是用户名数组")
            selected = set(users)
            paths = store.paths("P", selected, connection)
            if selected != {u for u, path in paths.items() if path[-2] in scheme.user_categories.values()}:
                raise ValueError("project_users 包含无效用户")
        store.add_contents(connection, [("permit", user, "@full", fact.id) for user in sorted(selected)])

    def unregister_resources(self, resource_ids: Iterable[str], *, connection=None) -> list[str]:
        from .requests import resource_type

        instance = self.current()[2]
        unregistered = []
        for resource_id in resource_ids:
            unregistered += instance.unregister(resource_type(resource_id), [resource_id], connection=connection)
        return unregistered

    def sync_user(self, username: str, *, deleted: bool = False, category: str = "", connection=None) -> None:
        """Place (or take out) a User; ``category`` defaults to the one its account record holds."""
        from .categories import categories

        self.current()[2].sync([user_fact(username, active=not deleted, category=category or categories().of(username))],
                             connection=connection)

    def _context(self, collect_facts=None, *, expected_version: Any = None):
        from .schemes import Context

        return Context(self.schemes, collect_facts=collect_facts,
                       buttons=self.button_decisions,
                       changed=self.forget, expected_version=expected_version)

    def prepare_active(self, facts: Iterable[Fact]) -> dict[str, Any]:
        """Synchronize the active scheme's instance with all known resource facts."""
        from .facts import flatten
        from .schemes import prepare

        scheme_id = self.schemes.active()
        report = prepare(self._context(), scheme_id, flatten(facts), dry_run=False)
        self.forget()
        return {"scheme_id": scheme_id, **report}

    def complete_active(self, facts: Iterable[Fact], *, max_removed: int | None = None) -> dict[str, Any] | None:
        """补齐 the active scheme's saved instance from ``facts``, keeping every row (§5.7); None when it has none.

        Repairs what a sync after commit missed.  It never generates: an
        instance generated from other rules stays as it is.
        """
        scheme_id = self.schemes.active()
        # The instance's rules before its scheme's: an automatic merge in between is caught under the lock.
        saved = self.store.scoped(scheme_id).instance()
        if saved is None:
            return None
        instance = Instance(self.schemes.compiled(scheme_id), self.store)
        report = instance.complete(facts, max_removed=max_removed, rules_digest=saved["rules_digest"])
        self.forget()
        return {"scheme_id": scheme_id, **report}

    def follow_sources(self, collect_facts: Callable[[], list], *, max_removed: int | None = None) -> dict[str, Any]:
        """Merge into every copy of a built-in scheme the changes a release made to its source (§5.11).

        Three-way per unit of the rules (``scheme.merge``): what the copy left
        as it was takes the source's new version; what both changed keeps the
        copy's and is a conflict.  The source record moves to the source's
        rules.  The instance stays when only instruction mappings or
        descriptions changed; otherwise it is generated again, keeping the
        rows people wrote (``Instance.regenerate_keeping_edits``).  Conflicts
        and rows not written back are kept for the editor
        (GetPermissionScheme ``source.last_merge``).  One scheme failing does
        not stop the others; it is reported with ``error`` and nothing of it is
        written.  Returns ``{scheme_id: report}`` for the copies merged.
        """
        reports: dict[str, Any] = {}
        for scheme_id, source in sorted(self.schemes.sources().items()):
            if not source["outdated"] or not self.schemes.builtin(source["scheme_id"]):
                continue
            try:
                report = self._follow(scheme_id, collect_facts, max_removed=max_removed)
            except Exception as exc:  # noqa: BLE001 - reported per scheme, the others still merge
                LOGGER.exception("permission scheme %s: merging its source failed", scheme_id)
                report = {"error": f"{exc.__class__.__name__}: {exc}"}
            if report is not None:
                reports[scheme_id] = report
        if reports:
            self.forget()
        return reports

    def _follow(self, scheme_id: str, collect_facts: Callable[[], list], *, max_removed: int | None) -> dict[str, Any] | None:
        from .schemes import DIFF_LIMIT, merge_owners
        from .scheme.merge import merge

        # Plan from committed reads. Both discovery and AMA ownership can
        # call other owners, so finish them before taking any write lock.
        base = self.schemes.source(scheme_id)
        if not base or not base["outdated"] or not self.schemes.builtin(base["scheme_id"]):
            return None
        current = self.schemes.get(base["scheme_id"])["rules"]
        to_digest = source_digest(current)
        found = self.schemes.get(scheme_id)
        merged, conflicts = merge(base["rules"], current, found["rules"])
        previous = self.schemes.compile(found["rules"], saved=True)
        rules = self.schemes.compile(merged)
        scoped = self.store.scoped(scheme_id)
        target = Instance(rules, self.store)
        with scoped.read() as reader:
            saved = scoped.instance(reader)
            regenerate = saved is not None and saved["rules_digest"] != rules.rules_digest
            # Incremental sync does not change the instance generation. Compare
            # this scheme's placements and relations under the regeneration lock.
            applied = target.applied_facts(reader) if regenerate else None
        facts = collect_facts() if regenerate else None
        represents = merge_owners(previous, rules, scoped, facts)

        with self.store.transaction() as connection:
            record = self.schemes.locked_source(scheme_id, connection)
            if record is None or record["scheme_id"] != base["scheme_id"]:
                return None
            if record["digest"] == to_digest:
                return None  # another process merged it meanwhile
            if (record["digest"] != base["digest"] or found != self.schemes.get(scheme_id, connection)
                    or saved != scoped.instance(connection)):
                raise SchemeConflict("权限方案或实例刚刚改变；请重试合并")
            version = found["version"]
            instance = None
            if regenerate:
                instance = target.regenerate_keeping_edits(
                    facts, previous, max_removed=max_removed, auth_limit=DIFF_LIMIT, connection=connection,
                    represents=represents, expected_facts=applied)
            if merged != found["rules"]:
                version = self.schemes.update(scheme_id, merged, expected_version=version, actor="portal", connection=connection)
            self.schemes.record_source(scheme_id, record["scheme_id"], connection=connection)
            unrestored = instance.pop("unrestored") if instance else []
            if unrestored:
                raise SchemeConflict("来源合并会丢失实例授权，请先处理失效表项")
            deleted_again = instance.pop("deleted_again") if instance else []
            # What the merge granted and took away (§5.12); the editor's last-merge panel shows it.
            auth_diff = instance.pop("auth_diff") if instance else authdiff.kept(
                previous, rules, scoped, limit=DIFF_LIMIT, connection=connection, represents=represents)
            self.schemes.record_merge(scheme_id, record["scheme_id"], from_digest=record["digest"], to_digest=to_digest,
                                      conflicts=conflicts, unrestored=unrestored, deleted_again=deleted_again,
                                      merged_by="portal", auth_diff=auth_diff, regenerated=instance is not None,
                                      connection=connection)
        return {"source_scheme_id": record["scheme_id"], "from_digest": record["digest"], "to_digest": to_digest,
                "version": version, "conflicts": conflicts, "instance": instance, "unrestored": unrestored,
                "deleted_again": deleted_again, "auth_diff": auth_diff}

    def stale_builtin(self) -> list[str]:
        """Built-in schemes whose saved instance a release left behind their rules (§5.11).

        A built-in scheme's rules follow its installed publication: when a release changes
        them, its own instance takes the new rules (``follow_release``) and no
        other scheme is touched.  One never generated waits until it is
        activated or copied, unless it is active already.  An instance saved
        before the whole rules were kept with it, and still on the current
        ones, keeps them now as the basis of the next release.
        """
        active = self.schemes.active()
        stale = []
        for scheme_id in self.schemes.builtin_ids():
            store = self.store.scoped(scheme_id)
            saved = store.instance()
            if saved is None and scheme_id != active:
                continue
            rules = self.schemes.compiled(scheme_id)
            if saved is None or saved["rules_digest"] != rules.rules_digest:
                stale.append(scheme_id)
                continue
            basis = store.basis()
            if basis is None:
                with store.transaction() as connection:
                    store.set_basis(connection, dict(rules.source))
            elif source_digest(basis) != source_digest(rules.source):
                # The release changed what the instance is not generated from (instruction classifications, titles).
                stale.append(scheme_id)
        return stale

    def follow_release(self, scheme_id: str, facts: Iterable[Fact], *, max_removed: int | None = None) -> dict[str, Any] | None:
        """Give a built-in scheme's instance the rules a release changed, keeping the edits made in it (§5.11).

        ``schemes.follow_release``; activating the scheme or turning the
        system on before this ran writes back the same way (``schemes.prepare``).
        Returns the report in the shape of a merge, or None when another
        process applied the rules meanwhile.
        """
        from .schemes import follow_release

        report = follow_release(self.schemes, self.store, scheme_id, list(facts), max_removed=max_removed)
        self.forget()
        return report

    def regenerate(self, facts: Iterable[Fact], scheme_id: str | None = None) -> dict[str, Any]:
        """Generate a scheme's instance (the active one when omitted) again from its rules and ``facts``."""
        scheme_id = scheme_id or self.schemes.active()
        report = Instance(self.schemes.compiled(scheme_id), self.store).generate(facts)
        self.forget()
        return {"scheme_id": scheme_id, **report}

    def maintain(self) -> None:
        from . import temporary

        temporary.expire(self.store)

    def passes(self, actor: str, instruction: str, arguments: Mapping[str, Any] | None = None) -> bool:
        """Whether ``actor`` passes ``instruction`` called with ``arguments`` under the active scheme."""
        from .administrators import passes as administrator_passes

        if _is_portal(actor):
            return True
        from . import resource_scopes
        if resource_scopes.applies(instruction, arguments or {}):
            from management_portal.tools.tool_contracts import permission_declaration
            from management_portal.hatg.contracts import InstructionContext
            return self._check(permission_declaration(instruction), [arguments or {}],
                               InstructionContext(caller=actor, entry="web"), log=False)[0] is None
        if administrator_passes(actor, instruction, arguments):
            return True

        answers = [False]
        self._ordinary_checks(actor, [(0, instruction, arguments or {})], answers)
        return answers[0]

    def _ordinary_checks(self, actor, calls, answers):
        """Resolve each instruction independently, including on a scheme reload."""
        spans = {}

        def build(scheme):
            spans.clear()
            items = []
            builders = {}
            for index, name, arguments in calls:
                try:
                    if name not in builders:
                        builders[name] = self._request_builder(scheme, name, caller=actor)
                    required = builders[name](arguments)
                except (Unresolved, RecordNotFound, PermissionError):
                    continue
                start = len(items)
                items.extend((req.action, req.resource) for req in required)
                spans[index] = slice(start, len(items))
            return items

        _scheme, _items, decisions = self._decide_built(actor, build)
        for index, span in spans.items():
            answers[index] = all(d.allowed for d in decisions[span])

    def manage(self, instruction: str, arguments: Mapping[str, Any], *, actor: str, collect_facts=None,
               expected_version: Any = None, derive_arguments=None) -> dict[str, Any]:
        """Answer a permission instruction; rule problems keep their JSON paths in the error details.

        """
        from . import schemes
        from .management import ACTIONS, Management

        if instruction in schemes.ACTIONS:
            context = self._context(collect_facts, expected_version=expected_version)
            return schemes.manage(context, instruction, arguments, actor=actor)
        with schemes.instruction_errors():
            return getattr(Management(self, derive_arguments=derive_arguments), ACTIONS[instruction])(actor, arguments)

    def prompt_rule(self) -> str:
        return PROMPT_RULE
