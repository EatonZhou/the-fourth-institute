"""Derive permission rows and tree placements from an in-memory set of facts."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .account_categories import DEFAULT as DEFAULT_CATEGORY
from .engine.store import Content, Relation
from .scheme.compiler import CompiledScheme
from .scheme.vocabulary import EVERYONE, PERSONAL_SPACE

# Relations an object can change after it is created (its steward, its members, its use scope): their rows are
# swapped on change.
CHANGING = ("steward", "personal_steward", "members", "grantees")


def fact_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def personal_space(username: str) -> str:
    """The R element that holds one User's personal resources."""
    return f"{PERSONAL_SPACE}:{username}"


def principal_id(value: Any) -> str:
    """The User or Resident ``value`` names, or "" (import scripts and services are not creators)."""
    from management_common.principal.principal_core import actor_principal

    text = fact_text(value)
    if not text:
        return ""
    try:
        principal = actor_principal(text)
    except ValueError:
        return ""
    return principal.id if principal.kind in {"user", "resident"} else ""


def creator_owners(actor: str) -> dict[str, str]:
    """The authenticated creator's Resident or personal space; never payload fields."""
    creator = principal_id(actor)
    if not creator:
        return {}
    if creator.startswith("resident_"):
        return {"resident": creator}
    return {PERSONAL_SPACE: personal_space(creator)}


@dataclass(frozen=True)
class Fact:
    """One Portal object as the permission system sees it.

    ``owners`` maps a related type to the related object's ID.  ``dependents``
    are objects placed with this one (a Resident's own Workspace, a User's
    personal space).  ``on_behalf_of`` is the User a Resident creator created
    the object for; it is a creator too.  ``category`` is a User's category.
    ``grantees`` is an AI backend's use scope: P elements, or ``EVERYONE``.
    """

    kind: str
    id: str
    owners: Mapping[str, str] = field(default_factory=dict)
    active: bool = True
    creator: str = ""
    steward: str = ""
    members: tuple[str, ...] = ()
    dependents: tuple["Fact", ...] = ()
    on_behalf_of: str = ""
    category: str = DEFAULT_CATEGORY
    grantees: tuple[str, ...] = ()

    @property
    def creators(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item for item in (self.creator, self.on_behalf_of) if item))

    def relations(self) -> frozenset[Relation]:
        """``(relation, principal, target)`` the steward and members rules read: a steward manages its Family's Lineage."""
        found = {("members", member, self.id) for member in self.members}
        found.update(("grantees", grantee, self.id) for grantee in self.grantees)
        lineage = self.owners.get("lineage", "")
        if self.kind == "family" and self.steward and lineage:
            found.add(("steward", self.steward, lineage))
        return frozenset(found)


class FactProjection:
    """The same rules drive both stored instance updates and authorization previews."""

    def __init__(self, scheme: CompiledScheme) -> None:
        self.scheme = scheme
        self._object_rules = tuple(rule for rule in scheme.rules if rule.relation not in CHANGING)
        self._relation_rules = {name: tuple(rule for rule in scheme.rules if rule.relation == name) for name in CHANGING}

    # -- the rows the rules give ------------------------------------------------------

    def fixed(self) -> list[Content]:
        """The rows of the rules that name class nodes only."""
        return [(rule.effect, rule.p, rule.a, rule.r) for rule in self.scheme.fixed]

    def _owner_user(self, fact: Fact) -> str:
        if fact.kind == PERSONAL_SPACE:
            return fact.owners.get("user", "")
        return ""

    def _principals_of(self, relation: str, fact: Fact, creators: Sequence[str]) -> Sequence[str]:
        """The principals ``relation`` names for one object (decision_b820faf42218 §5.8)."""
        if relation in ("self", "belongs"):
            # The account or Resident itself; for a Project or Lineage, its P element holding the Residents that belong to it.
            return [fact.id]
        if relation == "owner":
            return [self._owner_user(fact)]
        if relation == "creator":
            return creators
        return ()

    def derive(self, fact: Fact, creators: Sequence[str] | None = None) -> list[Content]:
        """The rows the relation rules give one object, without the rows of its changing relations.

        ``creators`` default to the fact's own.
        """
        r_pattern = self.scheme.pattern_of("R", fact.kind, fact.owners)
        if r_pattern is None:
            return []
        made_by = fact.creators if creators is None else tuple(creators)
        return [(rule.effect, principal, rule.a, fact.id) for rule in self._object_rules if rule.r == r_pattern.node
                for principal in self._principals_of(rule.relation, fact, made_by) if principal]

    def object_relations(self, fact: Fact, personal: Callable[[str], bool]) -> frozenset[Relation]:
        """Keep the scoped relationship in the applied facts so deletion and steward replacement work."""
        relations = fact.relations()
        if self._relation_rules["personal_steward"] and fact.kind == "family":
            relations |= frozenset(("personal_steward", principal, target)
                                   for name, principal, target in relations if name == "steward" and personal(target))
        return relations

    @staticmethod
    def personal_lineages(facts: Iterable[Fact]) -> set[str]:
        return {f.id for f in facts if f.kind == "lineage" and f.owners.get(PERSONAL_SPACE)}

    def relation_rows(self, relations: Iterable[Relation]) -> list[Content]:
        """The rows the steward, members and use scope rules give for these relations."""
        everyone = self.scheme.trees["P"].root
        return [(rule.effect, everyone if relation == "grantees" and principal == EVERYONE else principal, rule.a, target)
                for relation, principal, target in sorted(relations) for rule in self._relation_rules.get(relation, ())]

    def generated(self, facts: Iterable[Fact], creators: Mapping[str, Sequence[str]]) -> set[Content]:
        """Every row the rules give for ``facts`` (flattened, active ones), computed without touching the database."""
        rows = set(self.fixed())
        facts = tuple(facts)
        personal = self.personal_lineages(facts)
        for fact in facts:
            rows.update(self.derive(fact, creators.get(fact.id, ())))
            rows.update(self.relation_rows(self.object_relations(fact, personal.__contains__)))
        return rows

    # -- placement -------------------------------------------------------------------

    def _category_path(self, category: str) -> list[str]:
        """The P path a User of ``category`` sits under: its category's node, else the tree's default parent."""
        p_tree = self.scheme.trees["P"]
        return list(p_tree.path(self.scheme.user_categories.get(category) or p_tree.default_parent))

    @staticmethod
    def creators(active: Mapping[str, Fact]) -> dict[str, list[str]]:
        """The creators each live object's record names, kept while they are live Users or Residents."""
        principals = {fact.id for fact in active.values() if fact.kind in ("user", "resident")}
        return {fact.id: [item for item in fact.creators if item in principals] for fact in active.values() if fact.creators}

    def targets(self, active: Mapping[str, Fact]) -> dict[tuple[str, str], tuple[str, str, tuple[str, ...]]]:
        """Where every live object belongs: ``(tree, id) -> (parent, kind, path)``."""
        found = {}
        for tree in ("R", "P"):
            paths: dict[str, list[str]] = {}
            if tree == "P" and self.scheme.user_categories:
                # Users sit under their category; objects placed under their owner User are placed from these.
                paths.update({fact.id: [*self._category_path(fact.category), fact.id]
                              for fact in active.values() if fact.kind == "user"})
            for fact in active.values():
                path = self._target_path(tree, fact, active, paths, ())
                if path is not None:
                    found[(tree, fact.id)] = (path[-2], fact.kind, tuple(path))
        return found

    def _target_path(self, tree: str, fact: Fact, active: Mapping[str, Fact], paths: dict[str, list[str]], seen: tuple[str, ...]) -> list[str] | None:
        if fact.id in paths:
            return paths[fact.id]
        pattern = self.scheme.pattern_of(tree, fact.kind, fact.owners)
        if pattern is None:
            return None
        parent = list(self.scheme.trees[tree].path(pattern.fallback))
        related_id = fact.owners.get(pattern.under, "") if pattern.under else ""
        if related_id and related_id not in seen:
            related = active.get(related_id)
            if related is not None and related.kind == pattern.under:
                parent = self._target_path(tree, related, active, paths, (*seen, fact.id)) or parent
        paths[fact.id] = [*parent, fact.id]
        return paths[fact.id]
