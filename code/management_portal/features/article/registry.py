"""Article registry records: matching, merging and reading records, and the manuscript
root and paths a record's operations work in.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Iterator

from management_common.clock import utc_now_iso
from management_common.text_values import stripped_text, unique_texts
from management_portal.features.article import discovery as article_discovery, tex as article_tex; from management_portal.resources import registry_sync
from management_portal.resources import get_resource_service
from management_portal.resources.registry_store import get_registry_store


REGISTRY_SCHEMA = "tfi.article.v1"
ARTICLE_COLLECTION = "article"


def _record_match_keys(record: dict[str, Any]) -> Iterator[tuple[str, ...]]:
    for root in record.get("roots") or []:
        if isinstance(root, dict) and root.get("path"):
            yield ("path", registry_sync.resolved_path(root.get("path")))
    fingerprints = unique_texts(
        [*record.get("title_fingerprints", []), article_tex.title_fingerprint(record.get("title"))]
    )
    for project_id in record.get("project_ids") or [""]:
        for fingerprint in fingerprints:
            yield ("title", stripped_text(project_id).casefold(), fingerprint)


def _root_match_keys(item: dict[str, Any]) -> Iterator[tuple[str, ...]]:
    """A manuscript root belongs to the record holding its path or, within one
    project, the record whose title it shares."""
    yield ("path", registry_sync.resolved_path(item["path"]))
    fingerprint = stripped_text(item.get("title_fingerprint"))
    for project_id in item.get("project_ids") or [""]:
        yield ("title", stripped_text(project_id).casefold(), fingerprint)


ARTICLE_REGISTRY = registry_sync.RegistrySync(
    resource_type="article",
    collection=ARTICLE_COLLECTION,
    location="article root",
    record_keys=_record_match_keys,
    location_keys=_root_match_keys,
    path_fields=("canonical_root",),
    locations_field="roots",
    location_path_fields=("path",),
)
_validated_article = ARTICLE_REGISTRY.validated


def load_article_records() -> list[dict[str, Any]]:
    return list(ARTICLE_REGISTRY.records().values())


def is_article_storage_path(
    path: str | Path,
) -> bool:
    candidate = Path(path).expanduser().resolve(strict=False)
    for record in load_article_records():
        for root in record.get("roots") or []:
            if not isinstance(root, dict) or not root.get("path"):
                continue
            try:
                candidate.relative_to(
                    Path(stripped_text(root.get("path"))).resolve(strict=False)
                )
            except ValueError:
                continue
            return True
    for ancestor in (candidate, *candidate.parents):
        if not ancestor.is_dir() or not article_discovery._is_article_directory(ancestor):
            continue
        try:
            if article_discovery._primary_manuscript(ancestor) is not None:
                return True
        except OSError:
            continue
    return False


def get_article_record(article_id: str) -> dict[str, Any]:
    if not get_resource_service().is_valid_id(article_id, "article"):
        raise ValueError(f"invalid article address: {article_id}")
    record = get_registry_store().get(ARTICLE_COLLECTION, article_id)
    if record is None:
        raise KeyError(article_id)
    return _validated_article(article_id, record)


def _article_root_role(path: str) -> str:
    lowered = path.casefold()
    if "arxiv" in lowered:
        return "arxiv"
    if any(token in lowered for token in ("camera_ready", "camera-ready", "submission")):
        return "submission"
    return "canonical"


def _select_root(roots: list[dict[str, Any]]) -> dict[str, Any]:
    rank = {"canonical": 0, "submission": 1, "arxiv": 2, "variant": 3}
    available = [item for item in roots if Path(stripped_text(item.get("path"))).is_dir()]
    pool = available or roots
    if not pool:
        raise FileNotFoundError("article has no manuscript root")
    return min(
        pool,
        key=lambda item: (
            rank.get(stripped_text(item.get("role")), 9),
            len(stripped_text(item.get("path"))),
            stripped_text(item.get("path")).casefold(),
        ),
    )


def _root_entry(item: dict[str, Any]) -> dict[str, Any]:
    path = registry_sync.resolved_path(item["path"])
    return {
        "path": path,
        "role": _article_root_role(path),
        "present": Path(path).is_dir(),
        "primary_file": stripped_text(item.get("primary_file")),
        "title": stripped_text(item.get("title")),
        "title_fingerprint": stripped_text(item.get("title_fingerprint")),
    }


def _merge_record(
    existing: dict[str, Any] | None,
    article_id: str,
    group: list[dict[str, Any]],
    explicit_project_ids: Iterable[str] = (),
) -> dict[str, Any]:
    previous = dict(existing or {})
    roots = registry_sync.merge_locations(previous.get("roots") or [], map(_root_entry, group))
    from ...resources.directory.registrations import owned_locations
    owned_locations(roots, article_id)
    canonical = _select_root(roots)
    title = stripped_text(canonical.get("title")) or stripped_text(previous.get("title")) or article_id
    project_ids = unique_texts(
        [
            *previous.get("project_ids", []),
            *explicit_project_ids,
            *[project for item in group for project in item.get("project_ids") or []],
        ]
    )
    fingerprints = unique_texts(
        [
            *previous.get("title_fingerprints", []),
            article_tex.title_fingerprint(previous.get("title")),
            *[item.get("title_fingerprint") for item in roots],
        ]
    )
    now = utc_now_iso()
    return {
        "schema": REGISTRY_SCHEMA,
        "id": article_id,
        "type": "article",
        "title": title,
        "status": stripped_text(previous.get("status")) or "active",
        "project_ids": project_ids,
        "canonical_root": stripped_text(canonical.get("path")),
        "primary_file": stripped_text(canonical.get("primary_file")),
        "roots": roots,
        "title_fingerprints": fingerprints,
        "created_at": stripped_text(previous.get("created_at")) or now,
        "updated_at": now,
        # Source discovery can update the manuscript, but recovery provenance
        # belongs to the existing registration, never to a discovered file.
        **({"recovery": deepcopy(previous["recovery"])} if "recovery" in previous else {}),
    }


def _article_source_context(
    article_id: str,
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    record = get_article_record(article_id)
    root_item = _select_root(
        [item for item in record.get("roots") or [] if isinstance(item, dict)]
    )
    article_root = Path(stripped_text(root_item.get("path"))).resolve(strict=False)
    if not article_root.is_dir():
        raise FileNotFoundError(article_root)
    return record, root_item, article_root


def _article_target_path(
    article_id: str,
    raw_path: str,
    *,
    allow_root: bool = False,
) -> tuple[Path, Path]:
    _record, _root_item, article_root = _article_source_context(
        article_id
    )
    if allow_root and not stripped_text(raw_path):
        return article_root, article_root
    relative_path = article_tex._safe_relative_path(stripped_text(raw_path))
    target = (article_root / relative_path).resolve(strict=False)
    try:
        target.relative_to(article_root)
    except ValueError as exc:
        raise ValueError("article path escapes the article root") from exc
    return article_root, target


def reconcile_legacy_project_roots(old_projects: Path, project_renames: dict[str, str], *, apply: bool) -> dict[str, Any]:
    """Retire missing Article aliases when their current registered root proves identity.

    This uses the Article registry's writer, preserving the resource identity and
    updating its directory dependencies in the same transaction.
    """
    import os
    from management_common.instance.manifest import current_instance

    if not old_projects.is_absolute() or old_projects.exists() or old_projects.is_symlink():
        raise ValueError('Expected the missing former projects area')
    projects = current_instance().area('projects')
    result = {'updated': [], 'unresolved': []}
    with get_registry_store().writer(ARTICLE_COLLECTION) as writer:
        for article_id, record in writer.documents(ARTICLE_COLLECTION).items():
            roots = record.get('roots', [])
            registered = {Path(entry['path']): entry for entry in roots}
            obsolete = set()
            for source, entry in registered.items():
                if not source.is_relative_to(old_projects):
                    continue
                parts = source.relative_to(old_projects).parts
                if not parts or os.path.lexists(source):
                    result['unresolved'].append(str(source))
                    continue
                target = projects / project_renames.get(parts[0], parts[0]) / Path(*parts[1:])
                current = registered.get(target)
                if (not current or current.get('primary_file') != entry.get('primary_file')
                        or record.get('canonical_root') == str(source)):
                    result['unresolved'].append(str(source))
                    continue
                obsolete.add(source)
            if obsolete:
                result['updated'].append({'id': article_id, 'removed_aliases': len(obsolete)})
                if apply:
                    writer.put(ARTICLE_COLLECTION, article_id, {**record,
                               'roots': [entry for entry in roots if Path(entry['path']) not in obsolete]})
    # The resource index reconciles against the committed collection revision.
    return result


def reconcile_moved_article_root(article_id: str, source: Path, target: Path, *, apply: bool) -> dict[str, Any]:
    """Correct a moved manuscript registration after verifying its identity on disk."""
    from management_common.instance.manifest import current_instance
    if not source.is_absolute() or not target.is_absolute() or source == target:
        raise ValueError('Article correction requires two distinct absolute roots')
    try:
        source.lstat()
    except FileNotFoundError:
        if not source.parent.is_dir():
            raise ValueError(f'Former Article parent is unavailable: {source.parent}') from None
    else:
        raise ValueError(f'Former Article root still exists: {source}')
    projects = current_instance().area('projects')
    if target.resolve() != target or not source.is_relative_to(projects) or not target.is_relative_to(projects):
        raise ValueError('Article correction requires real roots in the projects area')
    if source.relative_to(projects).parts[:1] != target.relative_to(projects).parts[:1]:
        raise ValueError('Article correction cannot change its project')
    with get_registry_store().writer(ARTICLE_COLLECTION) as writer:
        records = writer.documents(ARTICLE_COLLECTION)
        record = records[article_id]
        roots = record.get('roots', [])
        previous = next((entry for entry in roots if Path(entry['path']) == source), None)
        if previous is None and any(Path(entry['path']) == target for entry in roots):
            return {'id': article_id, 'changed': False}
        if previous is None:
            raise ValueError(f'Expected current Article registration at {source}')
        for registered_id, other in records.items():
            if any(Path(entry['path']).resolve() == target for entry in other.get('roots', [])):
                raise ValueError(f'Target already belongs to Article {registered_id}')
        discovered = article_discovery.inspect_article_root(target, primary_file=previous['primary_file'])
        if (discovered['primary_file'] != previous['primary_file'] or not discovered['title_fingerprint']
                or discovered['title_fingerprint'] != previous.get('title_fingerprint')):
            raise ValueError('Article primary file and title must match the old registration')
        if apply:
            replacement = {**previous, **_root_entry(discovered), 'role': previous['role']}
            updated = {**record, 'roots': [replacement if entry is previous else entry for entry in roots]}
            if Path(record['canonical_root']) == source:
                updated['canonical_root'] = str(target)
            writer.put(ARTICLE_COLLECTION, article_id, updated)
    return {'id': article_id, 'changed': True}


def content_roots():
    for row in load_article_records():
        for root in row.get("roots", ()):
            if root.get("path"):
                yield row["id"], Path(root["path"])
