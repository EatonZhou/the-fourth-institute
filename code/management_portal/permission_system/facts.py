"""The fact adapter: Portal objects become elements of a scheme's trees (decision_b820faf42218 §3.3).

A ``Fact`` is what the permission system needs to know about one Portal
object: its type, the objects it is related to (the Project of a Lineage,
the Lineage of a Resident, the owner User of a personal AMA …), who created
it and the relations rules read (a Family's steward, a chatroom's members, a
User's category).  Every fact is read from the object's own record; the
permission system keeps none of its own (decision_b820faf42218 §5.7).
``Instance`` keeps the instance saved with one permission scheme in step with
the facts:

- a new object is placed under its related object in the P and R trees, and
  the rows the scheme's rules give that object are written, in the
  transaction that creates it (the caller passes its connection);
- an object that moves changes position only; its rows stay as they are, so
  rows edited by hand keep their edits;
- a Family that changes steward, or a chatroom that changes members, loses
  the rows the old relation gave and gets the rows of the new one;
- a deleted object leaves the trees with every row naming it.

``generate`` writes the whole instance from the rules (a scheme is created,
or its rules change: hand edits are dropped); ``complete`` brings a saved
instance up to date with objects created, moved or deleted while it was not
maintained (a scheme is activated, or the permission system is turned on),
keeping every row it already has.  ``regenerate_keeping_edits`` generates
from new rules and writes the hand edits back (a copy takes a release's
changes to its built-in source).

A record names its creator in ``created_by`` (``author`` for a post) and,
when a Resident created it while working on a User's input, that User in
``created_for``; both are creators.

A personal AMA Lineage has its owner User and that User's personal space as
related objects, and no Project.  Where it goes is the scheme's: the default
scheme places Lineages under each personal space (R), so the owner's
personal-space permission covers the whole AMA; in P a scheme may place them
under the owner User (``under: user``), the default scheme does not.  Its
Residents hold every permission the owner holds under any scheme: the
engine judges them as the owner (``par.represents``).  Nothing here places a
personal AMA by itself (decision_b820faf42218 §5.5).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from .authdiff import View, compare
from .categories import DEFAULT as DEFAULT_CATEGORY
from .engine.store import Content, Relation, Store
from .fact_projection import (
    CHANGING as CHANGING,
    Fact,
    FactProjection,
    creator_owners,
    fact_text as _text,
    personal_space,
    principal_id,
)
from .scheme.compiler import CompiledScheme
from .scheme.vocabulary import OWNERS, PERSONAL_SPACE


# -- reading facts from Portal records -------------------------------------------------


def _related(record: Mapping[str, Any], kind: str) -> list[str]:
    """IDs of ``kind`` a record names: ``<kind>_id``/``<kind>_ids`` fields, also under attributes, and relations."""
    attributes = record.get("attributes") if isinstance(record.get("attributes"), Mapping) else {}
    found: list[str] = []
    for source in (record, attributes):
        found.append(_text(source.get(f"{kind}_id")))
        values = source.get(f"{kind}_ids")
        if isinstance(values, list):
            found.extend(_text(item) for item in values)
        if kind == "project":
            found.append(_text(source.get("project")))
    for relation in record.get("relations") or []:
        if isinstance(relation, Mapping) and relation.get("kind") == kind:
            found.append(_text(relation.get("target_id")))
    return list(dict.fromkeys(item for item in found if item))


def fact_from_record(record: Mapping[str, Any], kind: str) -> Fact:
    """The fact a resource descriptor or index record states (the first related object it names wins)."""
    attributes = record.get("attributes") if isinstance(record.get("attributes"), Mapping) else {}
    resource_id = _text(record.get("resource_id") or record.get("id"))
    if not resource_id:
        raise ValueError("A permission fact needs the resource ID")
    if kind == "knowledge_tags":
        if resource_id != "knowledge_tags_7d4e9a2c6f10" or record.get("resource_type") != kind:
            raise ValueError("Knowledge tags permission facts must name the registered singleton")
        # No creator/Project relations can turn the shared configuration into
        # a project-owned or personal object.
        return Fact(kind, resource_id, {})
    creator = principal_id(attributes.get("created_by") or record.get("created_by") or record.get("author"))
    created_for = principal_id(attributes.get("created_for") or record.get("created_for")) if creator else ""
    owners = {}
    directory = attributes.get("directory") or record.get("directory")
    if kind == "workspace" and isinstance(directory, Mapping) and directory.get("owner_id"):
        # Directory ownership is authoritative. A self-owned workspace has no parent object.
        from .requests import resource_type

        owner_id = _text(directory["owner_id"])
        if owner_id and owner_id != resource_id:
            owner_kind = resource_type(owner_id, named="project")
            if owner_kind in OWNERS["workspace"]:
                owners[owner_kind] = owner_id
    elif kind == "report":
        owners = creator_owners(creator)
    elif kind == "lineage" and _text(attributes.get("lineage_membership")).lower() == "personal":
        # A personal AMA belongs to its owner User, not to a Project.
        if creator and not creator.startswith("resident_"):
            owners = {PERSONAL_SPACE: personal_space(creator), "user": creator}
    else:
        for owner in OWNERS.get(kind, ()):
            if kind == "lineage" and owner != "project":
                continue
            related = _related(record, owner)
            if related:
                owners[owner] = related[0]
    dependents: tuple[Fact, ...] = ()
    steward = members = None
    if kind == "resident":
        workspace = _text(attributes.get("owned_workspace_id"))
        if workspace:
            dependents = (Fact("workspace", workspace, {"resident": resource_id}),)
    if kind == "family":
        steward = principal_id(attributes.get("steward_resident_id"))
    if kind == "chatroom":
        members = tuple(sorted({principal_id(item.get("actor") if isinstance(item, Mapping) else item)
                                for item in record.get("members") or []} - {""}))
    grantees: tuple[str, ...] = ()
    if kind == "aibackend":
        named = attributes.get("grantees") if "grantees" in attributes else record.get("grantees")
        grantees = tuple(sorted({_text(item) for item in named or [] if isinstance(item, str)} - {""}))
    return Fact(kind, resource_id, owners, creator=creator, steward=steward or "", members=members or (), dependents=dependents,
                on_behalf_of=created_for if created_for != creator else "", grantees=grantees)


def user_fact(username: str, *, active: bool = True, category: str = DEFAULT_CATEGORY) -> Fact:
    return Fact("user", username, {}, active, category=category or DEFAULT_CATEGORY,
                dependents=(Fact(PERSONAL_SPACE, personal_space(username), {"user": username}, active),))


# -- turning facts into an instance ----------------------------------------------------


class TooManyRemoved(RuntimeError):
    """An unattended 补齐 would take out more objects than it may; nothing was written."""

    def __init__(self, count: int, sample: Sequence[str]) -> None:
        super().__init__(f"补齐将移出 {count} 个对象，超过上限，未写入；例如：{', '.join(sample)}")
        self.count = count
        self.sample = list(sample)


class InstanceReplaced(RuntimeError):
    """The instance was generated from other rules while a 补齐 waited for it (an automatic merge); nothing was written."""


class Instance(FactProjection):
    """Keeps the saved instance of one permission scheme in step with Portal facts."""

    def __init__(self, scheme: CompiledScheme, store: Store) -> None:
        super().__init__(scheme)
        self.store = store.scoped(scheme.scheme_id)

    def _parent_path(self, connection, tree: str, fact: Fact) -> list[str] | None:
        """Where ``fact`` goes in ``tree``, or None when the scheme does not place its type there.

        The related object it goes under is in the tree already: an object
        commits with its place, so the object it belongs to came first
        (decision_b820faf42218 §5.7).  One that is missing sends the object to
        the place its pattern gives objects without that relation.
        """
        if tree == "P" and fact.kind == "user" and self.scheme.user_categories:
            return self._category_path(fact.category)
        pattern = self.scheme.pattern_of(tree, fact.kind, fact.owners)
        if pattern is None:
            return None
        related = fact.owners.get(pattern.under, "") if pattern.under else ""
        stored = self.store.paths(tree, [related], connection).get(related) if related else None
        return list(stored) if stored else list(self.scheme.trees[tree].path(pattern.fallback))

    # -- incremental changes ----------------------------------------------------------

    def sync(self, facts: Iterable[Fact], *, connection=None) -> bool:
        """Bring the objects' places and rows in line with their facts; returns whether anything changed."""
        changed = False
        with self.store.transaction(connection) as connection:
            # Whole-instance writers lock nodes before objects. Reserve the node
            # write lock before reading objects FOR UPDATE so a rebuild cannot
            # hold nodes while waiting for this transaction's object lock.
            self.store.execute(connection, "LOCK TABLE {s}.scheme_nodes IN ROW EXCLUSIVE MODE")
            for fact in facts:
                changed = self._sync(connection, fact) or changed
        return changed

    def _workspace_delta(self, fact, parent, creators):
        """Only change derived rows when crossing the standalone/owned boundary."""
        pattern = self.scheme.pattern_of("R", "workspace", {})
        if not pattern or (parent == pattern.fallback) == (not fact.owners):
            return set(), set()
        standalone = set(self.derive(replace(fact, owners={}), creators))
        if fact.owners:
            owned = set(self.derive(fact, creators))
        else:
            from .requests import resource_type
            previous = replace(fact, owners={resource_type(parent, named="project"): parent})
            owned = set(self.derive(previous, creators))
        before, after = (standalone, owned) if fact.owners else (owned, standalone)
        return before - after, after - before

    def _sync(self, connection, fact: Fact) -> bool:
        if not fact.active:
            return self._unregister(connection, fact)
        changed = False
        known = self.store.objects(connection, [fact.id], lock=True)
        if fact.kind == "workspace" and fact.id in known and fact.creators:
            previous = self.store.paths("R", [fact.id], connection).get(fact.id, ())
            if len(previous) >= 2:
                removed, added = self._workspace_delta(fact, previous[-2], self._principals(connection, fact.creators))
                if removed or added:
                    self.store.delete_contents(connection, removed)
                    self.store.add_contents(connection, added)
                    changed = True
        for tree in ("R", "P"):
            parent_path = self._parent_path(connection, tree, fact)
            if parent_path is not None and self.store.place(connection, tree, fact.id, parent_path, kind=fact.kind):
                changed = True
        def personal(lineage: str) -> bool:
            path = self.store.paths("R", [lineage], connection).get(lineage, ())
            return any(item.startswith(PERSONAL_SPACE + ":") for item in path)

        relations = self.object_relations(fact, personal)
        if fact.id not in known:
            # A new object: the rules apply to it, and to nothing else.
            self.store.add_contents(connection, self.derive(fact, self._principals(connection, fact.creators))
                                    + self.relation_rows(relations))
            self.store.set_objects(connection, {fact.id: relations})
            changed = True
        else:
            if known[fact.id] != relations:
                before, after = set(self.relation_rows(known[fact.id])), set(self.relation_rows(relations))
                self.store.delete_contents(connection, before - after)
                self.store.add_contents(connection, after - before)
                self.store.set_objects(connection, {fact.id: relations})
                changed = True
        for dependent in fact.dependents:
            changed = self._sync(connection, dependent) or changed
        return changed

    def _principals(self, connection, creators: Sequence[str]) -> list[str]:
        """The creators that are principals of the instance (placed in its P tree): an import script gets no rows."""
        if not creators or not any(rule.relation == "creator" for rule in self._object_rules):
            return []
        placed = self.store.paths("P", creators, connection)
        return [creator for creator in creators if creator in placed]

    def _unregister(self, connection, fact: Fact) -> bool:
        removed = []
        for tree in ("R", "P"):
            removed += self.store.remove(connection, tree, fact.id)
        forgotten = self.store.forget_objects(connection, [fact.id])
        if forgotten:
            # The rows its relations gave that name neither it nor its place: a steward's row on the Lineage.
            removed += self.store.delete_contents(connection, self.relation_rows(forgotten[fact.id]))
        changed = bool(removed or forgotten)
        dependents = list(fact.dependents)
        if fact.kind == "user" and not any(d.kind == PERSONAL_SPACE for d in dependents):
            dependents.append(Fact(PERSONAL_SPACE, personal_space(fact.id), active=False))
        for dependent in dependents:
            changed = self._unregister(connection, dependent) or changed
        return changed

    def unregister(self, kind: str, resource_ids: Iterable[str], *, connection=None) -> list[str]:
        unregistered = []
        with self.store.transaction(connection) as connection:
            for resource_id in resource_ids:
                if self._unregister(connection, Fact(kind, resource_id, active=False)):
                    unregistered.append(resource_id)
        return unregistered

    # -- the whole instance -------------------------------------------------------------

    def _lock(self, connection) -> None:
        # Incremental changes wait until the whole instance is written; readers see the old instance until it commits.
        self.store.execute(connection, "LOCK TABLE {s}.scheme_nodes, {s}.scheme_entries, {s}.scheme_objects IN EXCLUSIVE MODE")

    def _revise_all(self, connection) -> None:
        """A new version number: every process drops its decision cache."""
        self.store.bump(connection)

    def generate(self, facts: Iterable[Fact], *, connection=None) -> dict[str, int]:
        """Write the whole instance from the rules and ``facts``; rows edited by hand are dropped, temporary credentials stay."""
        active = {fact.id: fact for fact in _flatten(facts) if fact.active}
        with self.store.transaction(connection) as connection:
            self._lock(connection)
            creators = self.creators(active)
            targets = self.targets(active)
            self.store.clear(connection, keep_temporary=True)
            self.store.insert_nodes(connection, [(tree, element, *place) for (tree, element), place in targets.items()])
            rows = self.generated(active.values(), creators)
            self.store.add_contents(connection, rows)
            personal = self.personal_lineages(active.values())
            self.store.set_objects(connection, {fact.id: self.object_relations(fact, personal.__contains__)
                                                for fact in active.values()})
            self._revise_all(connection)
            self.store.set_instance(connection, self.scheme.rules_digest, dict(self.scheme.source))
        return {"nodes": len(targets), "entries": len(rows)}

    def regenerate_keeping_edits(self, facts: Iterable[Fact], previous: CompiledScheme, *, max_removed: int | None = None,
                                 changes: bool = False, auth_limit: int | None = None, dry_run: bool = False,
                                 connection=None, represents=None, expected_facts=None) -> dict[str, Any]:
        """Generate the instance from these rules, writing back what people did to the one ``previous`` gave (§5.11).

        Automatic merges and merges saved with ``source_digest`` both come here.
        ``changes`` adds the rows the instance gains and loses (``added``,
        ``removed``); ``auth_limit`` adds the authorization difference from
        the instance as it was to the new one (``auth_diff``, at most that many
        groups); ``dry_run`` computes the merge from stored rows and facts
        without running a write transaction.

        The instance is first brought up to date under ``previous``, the rules
        it was generated from, so every row those rules give the live objects
        is known; what differs from them is a person's edit.  After the new
        rules are applied:

        - a row they did not give (written by hand) and a disabled row come
          back with their ID, version and disabled flag when their P, A and R
          nodes are all in the new instance; the others are ``unrestored``;
        - a row they gave and a person deleted stays deleted; those the new
          rules give again are ``deleted_again``;
        - a temporary credential stays when its nodes are in the new
          instance; the others are revoked and ``unrestored``.
        """
        if dry_run:
            return self.preview_regeneration(facts, previous, max_removed=max_removed, changes=changes,
                                             auth_limit=auth_limit, connection=connection)
        facts = list(facts)
        active = {fact.id: fact for fact in _flatten(facts) if fact.active}
        before = Instance(previous, self.store)
        with self.store.transaction(connection) as connection:
            self._lock(connection)
            present = self.store.contents(connection) if changes or auth_limit else {}
            was = View(previous, self.store.nodes(connection), present) if auth_limit else None
            before.complete(facts, max_removed=max_removed, connection=connection, expected_facts=expected_facts)
            baseline = before.generated(active.values(), self.creators(active))
            lasting = self.store.entries(connection, where="expires_at IS NULL")
            temporary = self.store.entries(connection, where="expires_at IS NOT NULL")
            edited = [entry for entry in lasting if entry.disabled or _content(entry) not in baseline]
            deleted = baseline - {_content(entry) for entry in lasting}
            report = self.generate(facts, connection=connection)
            stored = self.store.nodes(connection)

            def missing(entry) -> list[str]:
                return [tree for tree, node in (("P", entry.p), ("A", entry.a), ("R", entry.r))
                        if node not in self.scheme.trees[tree].nodes and (tree, node) not in stored]

            unrestored = [{**_listed(entry), "missing": missing(entry)} for entry in [*edited, *temporary] if missing(entry)]
            gone = {item["entry_id"] for item in unrestored}
            restored = [entry for entry in edited if entry.entry_id not in gone]
            # A generated row with the content of a restored one gives way to it.
            self.store.delete_contents(connection, [_content(entry) for entry in restored])
            self.store.add(connection, restored)
            redeleted = self.store.delete_contents(connection, deleted)
            revoked = [entry.entry_id for entry in temporary if entry.entry_id in gone]
            if revoked:
                self.store.delete(connection, where="entry_id = ANY(%s)", parameters=(revoked,))
            result = {**report, "restored_entries": len(restored), "revoked_credentials": len(revoked),
                      "unrestored": unrestored,
                      "deleted_again": [{"effect": entry.effect, "p": entry.p, "a": entry.a, "r": entry.r}
                                        for entry in sorted(redeleted, key=_content)]}
            if changes or auth_limit:
                after = self.store.contents(connection)
            if changes:
                result["added"] = [(*item, after[item]) for item in sorted(after.keys() - present.keys())]
                result["removed"] = [(*item, present[item]) for item in sorted(present.keys() - after.keys())]
            if auth_limit:
                result["auth_diff"] = compare(was, View(self.scheme, self.store.nodes(connection), after),
                                              limit=auth_limit, represents=represents)
        return result

    def preview_regeneration(self, facts: Iterable[Fact], previous: CompiledScheme, *, max_removed=None,
                             changes=False, auth_limit=None, connection=None) -> dict[str, Any]:
        """Compute the merge from stored rows and facts; never execute a write, even rolled back."""
        facts = list(facts)
        active = {fact.id: fact for fact in _flatten(facts) if fact.active}
        before = Instance(previous, self.store)
        with self.store.read(connection) as connection:
            present = self.store.contents(connection)
            was = View(previous, self.store.nodes(connection), present)
            completed = before.complete(facts, dry_run=True, preview=True, max_removed=max_removed,
                                        connection=connection)["preview"]
            entries = self.store.entries(connection)
        baseline = before.generated(active.values(), self.creators(active))
        targets = self.targets(active)
        generated = self.generated(active.values(), self.creators(active))

        def missing(entry, scheme, nodes):
            return [tree for tree, node in (("P", entry.p), ("A", entry.a), ("R", entry.r))
                    if node not in scheme.trees[tree].nodes and (tree, node) not in nodes]

        lasting = [entry for entry in entries if not entry.temporary and entry.content in completed.entries]
        edited = [entry for entry in lasting if entry.disabled or entry.content not in baseline]
        deleted = baseline - completed.entries.keys()
        temporary = [entry for entry in entries if entry.temporary
                     and not any(tree in {"P", "R"} for tree in missing(entry, previous, completed.nodes))]
        unrestored = [{**_listed(entry), "missing": missing(entry, self.scheme, targets)}
                      for entry in [*edited, *temporary] if missing(entry, self.scheme, targets)]
        gone = {row["entry_id"] for row in unrestored}
        restored = [entry for entry in edited if entry.entry_id not in gone]
        after = dict.fromkeys(generated, False)
        after.update({entry.content: entry.disabled for entry in restored})
        redeleted = after.keys() & deleted
        for content in redeleted:
            after.pop(content)
        result = {"nodes": len(targets), "entries": len(generated), "restored_entries": len(restored),
                  "revoked_credentials": sum(entry.entry_id in gone for entry in temporary),
                  "unrestored": unrestored,
                  "deleted_again": [dict(zip(("effect", "p", "a", "r"), content)) for content in sorted(redeleted)],
                  "preview": View(self.scheme, targets, after)}
        if changes:
            result["added"] = [(*item, after[item]) for item in sorted(after.keys() - present.keys())]
            result["removed"] = [(*item, present[item]) for item in sorted(present.keys() - after.keys())]
        if auth_limit:
            from .personal_ama import readonly_owners_of
            result["auth_diff"] = compare(was, result["preview"], limit=auth_limit,
                                          represents=readonly_owners_of)
        return result

    def applied_facts(self, connection):
        """The scheme's current placements and relations, excluding editable grants."""
        return self.store.nodes(connection), self.store.objects(connection)

    def complete(self, facts: Iterable[Fact], *, dry_run: bool = False, max_removed: int | None = None,
                 rules_digest: str | None = None, preview: bool = False, connection=None,
                 expected_facts=None) -> dict[str, Any]:
        """补齐: bring the saved instance up to date with ``facts``, keeping every row it already has.

        Objects new to the instance are placed and get the rows the rules give
        them; objects that moved change position; objects that are gone leave
        with every row naming them; changed stewards and members swap their
        rows.  ``dry_run`` only counts; with ``preview`` it also gives the
        instance it would leave (``preview``, a ``View``).  ``max_removed`` guards an unattended
        run: when more objects would leave than that, nothing is written and
        ``TooManyRemoved`` says how many (the facts were probably read short).
        ``rules_digest`` is the instance's when the caller chose these rules:
        if the instance was generated from other rules by the time the tables
        are locked, nothing is written and ``InstanceReplaced`` is raised.
        """
        active = {fact.id: fact for fact in _flatten(facts) if fact.active}
        # Worked out from the facts alone, before the instance tables are locked.
        creators = self.creators(active)
        targets = self.targets(active)
        with (self.store.read(connection) if dry_run else self.store.transaction(connection)) as connection:
            if not dry_run:
                self._lock(connection)
                saved = self.store.instance(connection)
                if rules_digest is not None and (saved or {}).get("rules_digest") != rules_digest:
                    raise InstanceReplaced(f"方案 {self.scheme.scheme_id} 的实例已按其他规则重新生成，本次补齐未写入")
            stored, known = self.applied_facts(connection)
            if expected_facts is not None and (stored, known) != expected_facts:
                raise InstanceReplaced(f"方案 {self.scheme.scheme_id} 在发现对象期间已同步新事实，请重试合并")
            new_nodes = [(tree, element, *place) for (tree, element), place in targets.items() if (tree, element) not in stored]
            moved = [(tree, element, *place) for (tree, element), place in targets.items()
                     if (tree, element) in stored and stored[(tree, element)] != place]
            gone = [key for key in stored if key not in targets]
            leaving = sorted({element for _tree, element in gone})
            if max_removed is not None and len(leaving) > max_removed:
                raise TooManyRemoved(len(leaving), leaving[:20])
            adds: set[Content] = set()
            removals: set[Content] = set()
            objects: dict[str, frozenset[Relation]] = {}
            personal = self.personal_lineages(active.values())
            for fact in active.values():
                if fact.kind == "workspace" and fact.id in known and ("R", fact.id) in stored:
                    removed, added = self._workspace_delta(fact, stored["R", fact.id][0], creators.get(fact.id, ()))
                    removals.update(removed)
                    adds.update(added)
                relations = self.object_relations(fact, personal.__contains__)
                if fact.id not in known:
                    adds.update(self.derive(fact, creators.get(fact.id, ())))
                    adds.update(self.relation_rows(relations))
                    objects[fact.id] = relations
                elif known[fact.id] != relations:
                    before, after = set(self.relation_rows(known[fact.id])), set(self.relation_rows(relations))
                    adds |= after - before
                    removals |= before - after
                    objects[fact.id] = relations
            departed = [object_id for object_id in known if object_id not in active]
            for object_id in departed:
                removals.update(self.relation_rows(known[object_id]))
            removals -= adds
            if dry_run:
                present = self.store.contents(connection)
                gone_ids = {"P": [key[1] for key in gone if key[0] == "P"], "R": [key[1] for key in gone if key[0] == "R"]}
                named = self.store.count(connection, where="p_node = ANY(%s) OR r_node = ANY(%s)",
                                         parameters=(gone_ids["P"], gone_ids["R"])) if gone else 0
                counted = {"added_nodes": len(new_nodes), "moved_nodes": len(moved), "removed_nodes": len(gone),
                           "added_entries": len(adds - present.keys()),
                           "removed_entries": named + len(removals & present.keys())}
                if preview:
                    # What the writes below would leave: the elements where the facts put them, rows naming departed ones gone.
                    leaving_p, leaving_r = set(gone_ids["P"]), set(gone_ids["R"])
                    rows = {content: disabled for content, disabled in present.items()
                            if content not in removals and content[1] not in leaving_p and content[3] not in leaving_r}
                    rows.update(dict.fromkeys(adds - rows.keys(), False))
                    counted["preview"] = View(self.scheme, targets, rows)
                return counted
            removed = self.store.delete_nodes(connection, gone)
            self.store.update_nodes(connection, moved)
            self.store.insert_nodes(connection, new_nodes)
            removed += len(self.store.delete_contents(connection, removals))
            added = self.store.add_contents(connection, adds)
            self.store.forget_objects(connection, departed)
            self.store.set_objects(connection, objects)
            self._revise_all(connection)
            if self.store.instance(connection) is None:
                self.store.set_instance(connection, self.scheme.rules_digest, dict(self.scheme.source))
        return {"added_nodes": len(new_nodes), "moved_nodes": len(moved), "removed_nodes": len(gone),
                "added_entries": added, "removed_entries": removed}


def _flatten(facts: Iterable[Fact]) -> Iterable[Fact]:
    for fact in facts:
        yield fact
        yield from _flatten(fact.dependents)


def flatten(facts: Iterable[Fact]) -> list[Fact]:
    """The facts with their dependents, live ones only."""
    return [fact for fact in _flatten(facts) if fact.active]


def _content(entry) -> Content:
    return (entry.effect, entry.p, entry.a, entry.r)


def _listed(entry) -> dict[str, Any]:
    listed = {"entry_id": entry.entry_id, "effect": entry.effect, "p": entry.p, "a": entry.a, "r": entry.r,
              "disabled": entry.disabled}
    if entry.expires_at is not None:
        listed.update(issued_by=entry.issued_by, expires_at=entry.expires_at, message_id=entry.message_id)
    return listed


# -- every current Portal object, for a rebuild -------------------------------------------


def collect_portal_facts(service=None, *, read_only: bool = False,
                         resident_workspaces: Callable[[], Mapping[str, str]] | None = None,
                         index_snapshot: Callable[[], Mapping[str, Any]] | None = None) -> list[Fact]:
    """Read authoritative facts through the Resource owner selected at startup."""
    from .runtime_ports import resource_facts

    if read_only:
        if resident_workspaces is None:
            raise ValueError("Read-only permission facts require the Society workspace reader")
        if index_snapshot is None:
            raise ValueError("Read-only permission facts require the resource index reader")
        return assemble_portal_facts(**resource_facts().readonly_records(
            resident_workspaces=resident_workspaces, index_snapshot=index_snapshot))
    if service is None:
        raise ValueError("Ordinary permission fact collection requires ResourceService")
    return assemble_portal_facts(**resource_facts().live_records(service))


def assemble_portal_facts(*, users, stored_categories, projects, collaboration, owned,
                         workspace_records, feature_records, index_snapshot) -> list[Fact]:
    """Assemble policy facts from snapshots of the authoritative domain stores."""

    facts: dict[str, Fact] = {}
    for username in sorted(users):
        facts[username] = user_fact(username, category=stored_categories.get(username, DEFAULT_CATEGORY))
    for project in projects:
        project_id = _text(project.get("id")) if isinstance(project, Mapping) else ""
        if project_id:
            facts[project_id] = fact_from_record({**project, "resource_id": project_id}, "project")
    for kind in ("lineage", "resident", "family"):
        for record in collaboration[kind]:
            fact = fact_from_record(record, kind)
            if kind == "resident" and not fact.dependents and owned.get(fact.id):
                fact = replace(fact, dependents=(Fact("workspace", owned[fact.id], {"resident": fact.id}),))
            facts[fact.id] = fact
    for record in feature_records:
        fact = fact_from_record(record, _text(record["resource_type"]))
        facts[fact.id] = fact
    # A Resident's own Workspace is placed with that Resident; the index record does not name its owner.
    placed = set(facts) | {dependent.id for fact in _flatten(facts.values()) for dependent in fact.dependents}
    for record in workspace_records:
        resource_id = _text(record.get("resource_id"))
        if resource_id and resource_id not in placed:
            fact = fact_from_record(record, "workspace")
            facts[resource_id] = fact
            placed.add(resource_id)
    for record in index_snapshot().get("records") or []:
        resource_id, kind = _text(record.get("resource_id")), _text(record.get("resource_type"))
        if resource_id and kind and resource_id not in placed and kind not in {"user", "project", "lineage", "resident", "family"}:
            fact = fact_from_record(record, kind)
            facts[resource_id] = fact
    return list(facts.values())
