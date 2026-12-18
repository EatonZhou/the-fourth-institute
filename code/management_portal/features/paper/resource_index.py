"""Paper-owned resource index adapters; loaded only by the Paper feature hook."""
from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any, Iterable

import yaml

from management_common.scan_cancellation import check_scan_cancelled, walk_paths
from management_common.text_values import stripped_text
from management_portal.features.paper import reviews as paper_reviews, state_store, store as paper_store
from management_portal.resources.resource_index_adapters import _PathsAdapter, _known_path, _resolved_path, _resolved_root, _watch_tree
from management_portal.resources.resource_index_records import ChangeSet, RESOURCE_IDENTITY, _path_modified_at, _timestamp_iso, resource_record
from management_portal.resources.schema import resource_relation

_REVIEW_DB_BASELINE = "paper-review-db:baseline"
_MANIFEST_FILES = ("paper.pdf", "analysis.md", "summary.md")


def _parts(path: Path) -> tuple[str, ...] | None:
    root = _resolved_root(paper_store.PAPER_STORE.items_root)
    return path.relative_to(root).parts if path.is_relative_to(root) else None


def _previous_sources(previous):
    project = getattr(previous, "projected_records", None)
    records = project((("source", "path"), ("resource_id",))) if project else previous
    return {_known_path(record["source"]["path"]): record for record in records}


def _subtree_sources(path, previous, pattern):
    sources = {source for source in previous if source.is_relative_to(path)}
    if path.is_dir():
        for candidate in path.glob(pattern):
            check_scan_cancelled()
            if candidate.is_file():
                sources.add(candidate)
    return sources


def _has_conflicts(state):
    return any("duplicate" in str(item.get("error", "")).lower()
               for item in state.get("resource_errors", ()))


_PAPER_ATTRIBUTE_FIELDS = {
    "authors",
    "venue",
    "year",
    "session",
    "folder",
    "tags",
    "project_ids",
    "workload",
    "platform",
    "architecture",
    "optimization",
    "status",
    "created_by",
    "created_at",
    "updated_at",
    "has_pdf",
    "has_analysis",
    "has_summary",
    "category_tags",
    "tag_count",
}


def _paper_store_path(path: Path) -> Path:
    """A real path under the Paper items root, written as a full scan finds
    it (through the configured, possibly symlinked, items root)."""
    items_root = Path(paper_store.PAPER_STORE.items_root)
    try:
        return items_root / path.relative_to(_resolved_root(items_root))
    except ValueError:
        return path


def _paper_watch_directories() -> list[Path]:
    root = _resolved_root(Path(paper_store.PAPER_STORE.items_root))
    directories = set(_watch_tree(root, max_depth=2))
    for paper_dir in tuple(directories):
        try:
            depth = len(paper_dir.relative_to(root).parts)
        except ValueError:
            continue
        reviews = paper_dir / "reviews"
        if depth == 2 and reviews.is_dir():
            directories.add(reviews.resolve(strict=False))
    return sorted(directories, key=str)


def _manifest_changes(previous_state):
    from management_common.instance.locations import located_path
    from management_common.state import changes
    after = previous_state.get("paper_db_revision")
    with state_store.database().database.snapshot() as db:
        page = changes.page(db, "paper-projection", after=after)
        paths = []
        while not page.reset:
            paths.extend(str(located_path(key)) for key, _, _ in page.items)
            if page.cursor >= page.head:
                break
            page = changes.page(db, "paper-projection", after=page.cursor)
        if page.reset:
            paths = [str(paper_store.PAPER_STORE.items_root)]
        return paths, {"paper_db_revision": page.head}


class PaperManifestAdapter(_PathsAdapter):
    name = "paper"
    reconcile_source_changes = staticmethod(_manifest_changes)
    projection_version = "3"
    incremental_directories = True

    def owns_path(self, path):
        parts = _parts(_resolved_path(path))
        return parts is not None and (len(parts) <= 2 or (
            len(parts) == 3 and parts[-1] in _MANIFEST_FILES))

    resource_types = frozenset({"paper"})
    protect_existing_sources = True

    def protects_missing_source(self, record, source_path):
        from ...resources.directory.registrations import excluded_from_scan
        return not excluded_from_scan(record.get('resource_id'), source_path)

    @property
    def roots(self) -> tuple[Path, ...]:
        return (Path(paper_store.PAPER_STORE.items_root),)

    def source_scope(self) -> dict[str, Any]:
        """Each package's manifest and the files named beside it (packages
        live at items/<year>/<package>)."""
        return {
            "trees": [{
                "root": str(_resolved_root(self.roots[0])),
                "max_depth": 2,
                "files": list(_MANIFEST_FILES),
            }],
            "files": [],
        }

    watch_directories = staticmethod(_paper_watch_directories)

    def _record_for_paper(self, paper: dict[str, Any]) -> dict[str, Any]:
        paper_id = stripped_text(paper.get("id"))
        manifest_path = stripped_text(paper.get("_store_root"))
        if manifest_path:
            manifest_path = str(_paper_store_path(_known_path(manifest_path)))
        attributes = {
            key: value for key, value in paper.items() if key in _PAPER_ATTRIBUTE_FIELDS
        }
        attributes['directory'] = paper.get('directory', {})
        search_terms: list[object] = [
            paper.get("slug"),
            paper.get("authors"),
            paper.get("venue"),
            paper.get("year"),
            paper.get("abstract"),
        ]
        for key in (
            "tags",
            "project_ids",
            "workload",
            "platform",
            "architecture",
            "optimization",
        ):
            search_terms.extend(paper.get(key) or [])
        record = resource_record(
            resource_id=paper_id,
            resource_type="paper",
            title=paper.get("title") or paper_id,
            summary=paper.get("abstract"),
            adapter=self.name,
            path=manifest_path,
            modified_at=_timestamp_iso(paper.get("updated_at")),
            facets=["paper"],
            attributes=attributes,
            search_terms=search_terms,
        )
        from management_portal.features.paper.search import _paper_search_text

        # Project the exact keyword corpus on source change, outside Paper LOCK.
        search_row = {**paper, "title": record["title"], "abstract": record["summary"]}
        record["_paper_keyword_text"] = _paper_search_text(search_row).replace("\x00", "\ufffd")
        # CCF registration writes these identifiers to the manifest. Keep
        # them out of public attributes and out of the keyword corpus.
        identifiers = paper.get("_identifiers") or {}
        keys = {name: identifiers[name] for name in ("doi", "dblp", "dblp_key", "dblp_url")
                if isinstance(identifiers.get(name), str) and identifiers[name].strip()}
        if keys:
            record["_paper_identifiers"] = keys
        return record

    def _record_for_manifest(self, manifest_path: Path) -> dict[str, Any] | None:
        with paper_store.LOCK:
            manifest = paper_store.PAPER_STORE.read_manifest(manifest_path)
            if not manifest:
                raise ValueError(f"invalid Paper manifest: {manifest_path}")
            paper = paper_store._paper_public(
                paper_store.PAPER_STORE.manifest_to_paper(manifest, manifest_path)
            )
        from ...resources.directory.registrations import register_owned
        registration = register_owned('paper', paper['id'], [paper['_store_root']], scanning=True)
        if registration is None:
            return None
        paper['directory'] = registration['directory']
        return self._record_for_paper(paper)

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        _, cursor = _manifest_changes({})
        records: list[dict[str, Any]] = []
        resource_errors: list[dict[str, str]] = []
        for manifest_path in paper_store.PAPER_STORE.manifest_paths():
            check_scan_cancelled()
            try:
                record = self._record_for_manifest(manifest_path)
                if record is not None:
                    records.append(record)
            except Exception as exc:
                resource_errors.append(
                    {
                        "path": str(manifest_path),
                        "error": str(exc)[:1000],
                    }
                )
        return records, {
            **cursor,
            "manifest_count": len(records),
            "resource_errors": resource_errors,
        }

    def scan_changes(
        self,
        paths: Iterable[str],
        previous: Iterable[dict[str, Any]],
        _source_state: dict[str, Any],
    ) -> ChangeSet | None:
        if _has_conflicts(_source_state):
            return None
        changed_paths = tuple(paths)
        previous_by_manifest = _previous_sources(previous)
        owners = {record["resource_id"]: path for path, record in previous_by_manifest.items()}
        manifests: set[Path] = set()
        for raw_path in changed_paths:
            path = _known_path(raw_path)
            parts = _parts(path)
            if parts is None:
                continue
            if len(parts) < 2:
                manifests.update(p for p in previous_by_manifest if p.is_relative_to(path))
                manifests.update(_known_path(str(p)) for p in paper_store.PAPER_STORE.manifest_paths()
                                 if _known_path(str(p)).is_relative_to(path))
            elif len(parts) == 2:
                manifests.add(path)
            elif len(parts) == 3 and parts[-1] in _MANIFEST_FILES:
                manifests.add(path.parent)

        upserts: list[dict[str, Any]] = []
        deletes: list[str] = []
        resource_errors: list[dict[str, str]] = []
        for manifest_path in sorted(manifests, key=str):
            previous_record = previous_by_manifest.get(manifest_path)
            if not paper_store.PAPER_STORE.read_manifest(_paper_store_path(manifest_path)):
                if previous_record:
                    deletes.append(stripped_text(previous_record.get("resource_id")))
                continue
            try:
                record = self._record_for_manifest(_paper_store_path(manifest_path))
                if record is not None:
                    identity = record["resource_id"]
                    owner = owners.get(identity)
                    if owner and owner != manifest_path:
                        if paper_store.PAPER_STORE.read_manifest(_paper_store_path(owner)):
                            return None
                        deletes.append(identity)
                    owners[identity] = manifest_path
                    if previous_record and previous_record["resource_id"] != identity:
                        deletes.append(previous_record["resource_id"])
                    upserts.append(record)
                elif previous_record:
                    deletes.append(stripped_text(previous_record.get('resource_id')))
            except Exception as exc:
                resource_errors.append(
                    {
                        "resource_id": stripped_text(
                            (previous_record or {}).get("resource_id")
                        ),
                        "path": str(manifest_path),
                        "error": str(exc)[:1000],
                    }
                )
        return ChangeSet(
            adapter=self.name,
            upserts=tuple(upserts),
            deletes=tuple(sorted(set(deletes) - {row["resource_id"] for row in upserts})),
            source_state={
                "last_incremental_path_count": len(changed_paths),
                "resource_errors": resource_errors,
            },
        )


class PaperReviewAdapter(_PathsAdapter):
    name = "paper_review"
    projection_version = "2"
    incremental_directories = True

    def reconcile_source_changes(self, previous_state):
        cursor = previous_state.get("review_db_revision")
        revision, ids, reset = state_store.review_projection_changes(cursor, include_existing=cursor is None)
        changed = set(ids)
        paths = [f"paper-review-db:{identity}" for identity in ids]
        paths.extend(error["path"] for error in previous_state.get("resource_errors", ())
                     if error.get("resource_id") in changed and error.get("path"))
        if reset:
            paths.append(_REVIEW_DB_BASELINE)
        packages, cursor = _manifest_changes(previous_state)
        return paths + packages, {"review_db_revision": revision, **cursor}

    resource_types = frozenset({"review"})
    protect_existing_sources = True

    @staticmethod
    def _markdown_paths() -> list[Path]:
        items_root = Path(paper_store.PAPER_STORE.items_root)
        if not items_root.is_dir():
            return []
        return sorted(
            (path for path in walk_paths(items_root)
             if path.parent.name == "reviews" and fnmatch.fnmatchcase(path.name, "review_*.md")),
            key=str,
        )

    def source_scope(self) -> dict[str, Any]:
        """Every package's reviews/review_*.md.

        Manifest edits affect the paper title and projects embedded in reviews.
        Database changes are reconciled independently by review ID.
        """
        return {
            "trees": [{
                "root": str(_resolved_root(paper_store.PAPER_STORE.items_root)),
                "max_depth": 3,
                "only": {"3": ["reviews"]},
                "files": ["review_*.md"],
            }],
        }

    watch_directories = staticmethod(_paper_watch_directories)

    def owns_path(self, path: Path) -> bool:
        parts = _parts(_resolved_path(path))
        return parts is not None and (
            len(parts) <= 2 or
            (len(parts) == 3 and parts[-1] == "reviews") or
            (len(parts) == 4 and parts[-2] == "reviews" and fnmatch.fnmatchcase(parts[-1], "review_*.md"))
        )

    @staticmethod
    def _markdown_review(path: Path) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        metadata: dict[str, Any] = {}
        body_start = 0
        if lines and lines[0].strip() == "---":
            end = next(
                (index for index, line in enumerate(lines[1:400], start=1) if line.strip() == "---"),
                None,
            )
            if end is not None:
                loaded = yaml.safe_load("\n".join(lines[1:end])) or {}
                if not isinstance(loaded, dict):
                    raise ValueError(f"invalid Paper review frontmatter: {path}")
                metadata = dict(loaded)
                body_start = end + 1
        review_id = stripped_text(metadata.get("review_id"))
        paper_id = stripped_text(metadata.get("paper_id"))
        RESOURCE_IDENTITY.validate(review_id, "review")
        RESOURCE_IDENTITY.validate(paper_id, "paper")

        body = lines[body_start:]
        title = next(
            (line[2:].strip() for line in body if line.startswith("# ") and line[2:].strip()),
            review_id,
        )
        summary_lines: list[str] = []
        started = False
        for line in body:
            clean = line.strip()
            if not started:
                if not clean or clean.startswith("#"):
                    continue
                started = True
            if not clean or clean.startswith("#") or clean.startswith("```"):
                if summary_lines:
                    break
                continue
            summary_lines.append(clean)
        return {
            **metadata,
            "review_id": review_id,
            "paper_id": paper_id,
            "title": title,
            "summary": " ".join(summary_lines),
            "_path": path,
        }

    def _record_for_review(self, review: dict[str, Any], path: Path) -> dict[str, Any]:
        review_id = stripped_text(review.get("review_id"))
        paper_id = stripped_text(review.get("paper_id"))
        RESOURCE_IDENTITY.validate(review_id, "review")
        RESOURCE_IDENTITY.validate(paper_id, "paper")
        if not path.is_file():
            raise ValueError(f"Paper review source is missing: {path}")
        paper = paper_store._paper_by_id(paper_id) or {}
        if not paper:
            raise ValueError(f"Paper review references a missing Paper: {paper_id}")
        return resource_record(
            resource_id=review_id,
            resource_type="review",
            title=review.get("title") or review_id,
            summary=review.get("summary"),
            adapter=self.name,
            path=path,
            modified_at=_path_modified_at(path, review.get("created_at")),
            facets=["review", "paper"],
            attributes={
                "project_ids": list(paper.get("project_ids") or []),
                "created_by": stripped_text(review.get("created_by")),
                "relations": [resource_relation("review_of", paper_id)],
                "status": stripped_text(review.get("status")),
                "created_at": review.get("created_at") or 0,
                "paper_id": paper_id,
                "overall_recommendation": stripped_text(review.get("overall_recommendation")),
                "confidence": stripped_text(review.get("confidence")),
            },
            search_terms=[
                paper_id,
                paper.get("title"),
                review.get("overall_recommendation"),
                review.get("confidence"),
            ],
        )

    def scan_changes(
        self,
        paths: Iterable[str],
        previous: Iterable[dict[str, Any]],
        _source_state: dict[str, Any],
    ) -> ChangeSet | None:
        """Re-read the changed review files.

        A review ID that another file or the stored review list places
        elsewhere needs the whole scan.
        """
        if _has_conflicts(_source_state):
            return None
        previous_by_path = _previous_sources(previous)
        if hasattr(previous, "__len__") and len(previous_by_path) != len(previous):
            # A DB row and a Markdown identity can refer to the same file.
            return None
        previous_by_id = {record["resource_id"]: record for record in previous_by_path.values()}
        markdown_paths: set[Path] = set()
        database_rows = {}
        paths = set(paths)
        if _REVIEW_DB_BASELINE in paths:
            # Revisit legacy IDs even when their DB override was deleted before
            # the change journal existed. A surviving Markdown file wins then.
            paths.remove(_REVIEW_DB_BASELINE)
            paths.update(f"paper-review-db:{identity}" for identity in previous_by_id)
            paths.update(error["path"] for error in _source_state.get("resource_errors", ())
                         if error.get("path") and error.get("resource_id") in previous_by_id)
        for raw_path in sorted(paths):
            if raw_path.startswith("paper-review-db:"):
                identity = raw_path.split(":", 1)[1]
                if any(error.get("resource_id") == identity and not error.get("path")
                       for error in _source_state.get("resource_errors", ())):
                    return None
                old = previous_by_id.get(identity)
                if old:
                    markdown_paths.add(_known_path(old["source"]["path"]))
                live = state_store.get("reviews", identity)
                if live:
                    try:
                        current = _known_path(paper_reviews._review_markdown_path(live))
                        markdown_paths.add(current)
                        database_rows[current] = live
                    except ValueError:
                        return None
                continue
            path = _known_path(raw_path)
            parts = _parts(path)
            if parts is None:
                continue
            if len(parts) <= 2:
                pattern = "*/" * (2 - len(parts)) + "reviews/review_*.md"
                markdown_paths.update(_subtree_sources(path, previous_by_path, pattern))
            elif len(parts) == 3 and path.name == "reviews":
                markdown_paths.update(_subtree_sources(path, previous_by_path, "review_*.md"))
            elif self.owns_path(path):
                markdown_paths.add(path)
        upserts: list[dict[str, Any]] = []
        deletes: list[str] = []
        resource_errors: list[dict[str, str]] = []
        with paper_store.LOCK:
            seen = set()
            for path in sorted(markdown_paths, key=str):
                previous_record = previous_by_path.get(path)
                previous_id = stripped_text((previous_record or {}).get("resource_id"))
                if not path.is_file():
                    live = database_rows.get(path) or next(iter(paper_reviews._all_reviews(previous_id or path.stem)), None)
                    if live:
                        try:
                            live_path = paper_reviews._review_markdown_path(live)
                        except ValueError:
                            live_path = None
                        if live_path is not None and _known_path(live_path) == path:
                            resource_errors.append({"resource_id": live["review_id"], "path": str(path),
                                                    "error": f"Paper review source is missing: {path}"})
                            continue
                    if previous_id:
                        deletes.append(previous_id)
                    continue
                try:
                    review = self._markdown_review(path)
                except Exception as exc:
                    resource_errors.append(
                        {"resource_id": previous_id, "path": str(path), "error": str(exc)[:1000]}
                    )
                    # The DB row can independently describe an existing file.
                    live = database_rows.get(path) or next(iter(paper_reviews._all_reviews(path.stem)), None)
                    if not live:
                        continue
                    try:
                        if _known_path(paper_reviews._review_markdown_path(live)) != path:
                            continue
                    except ValueError:
                        continue
                    review = live
                review_id = stripped_text(review.get("review_id"))
                if path.stem != review_id and state_store.get("reviews", path.stem):
                    return None
                owner = previous_by_id.get(review_id)
                if owner is not None and owner is not previous_record:
                    old_path = _known_path(owner["source"]["path"])
                    if old_path.is_file():
                        return None
                if review_id in seen:
                    return None
                seen.add(review_id)
                live = database_rows.get(path)
                if live is not None and live["review_id"] != review_id:
                    return None
                live = live or next(iter(paper_reviews._all_reviews(review_id)), None)
                record_path = _paper_store_path(path)
                if live is not None:
                    try:
                        live_path = paper_reviews._review_markdown_path(live)
                    except Exception as exc:
                        # As in the full scan, the file alone stands for it.
                        resource_errors.append(
                            {"resource_id": review_id, "path": str(path), "error": str(exc)[:1000]}
                        )
                    else:
                        if live_path.resolve(strict=False) != path:
                            return None
                        record_path = live_path
                        review = {**review, **live}
                try:
                    upserts.append(self._record_for_review(review, record_path))
                except Exception as exc:
                    resource_errors.append(
                        {"resource_id": review_id, "path": str(path), "error": str(exc)[:1000]}
                    )
                    continue
                if previous_id and previous_id != review_id:
                    deletes.append(previous_id)
        return ChangeSet(
            adapter=self.name,
            upserts=tuple(upserts),
            deletes=tuple(sorted(set(deletes) - {row["resource_id"] for row in upserts})),
            source_state={
                "last_incremental_path_count": len(markdown_paths),
                "resource_errors": resource_errors,
            },
        )

    def scan(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        _, cursor = _manifest_changes({})
        revision, _, _ = state_store.review_projection_changes(None)
        with paper_store.LOCK:
            live_reviews = [
                dict(item)
                for item in paper_reviews._all_reviews()
                if isinstance(item, dict)
            ]
            reviews_by_id: dict[str, tuple[dict[str, Any], Path]] = {}
            rejected_ids: set[str] = set()
            resource_errors: list[dict[str, str]] = []
            markdown_paths = self._markdown_paths()
            for path in markdown_paths:
                check_scan_cancelled()
                try:
                    review = self._markdown_review(path)
                except Exception as exc:
                    resource_errors.append(
                        {"path": str(path), "error": str(exc)[:1000]}
                    )
                    continue
                review_id = stripped_text(review.get("review_id"))
                if review_id in reviews_by_id:
                    reviews_by_id.pop(review_id, None)
                    rejected_ids.add(review_id)
                    resource_errors.append(
                        {
                            "resource_id": review_id,
                            "path": str(path),
                            "error": f"duplicate Paper review ID: {review_id}",
                        }
                    )
                    continue
                if review_id in rejected_ids:
                    continue
                reviews_by_id[review_id] = (review, path)
            for review in live_reviews:
                check_scan_cancelled()
                review_id = stripped_text(review.get("review_id"))
                try:
                    RESOURCE_IDENTITY.validate(review_id, "review")
                    path = paper_reviews._review_markdown_path(review)
                except Exception as exc:
                    resource_errors.append(
                        {
                            "resource_id": review_id,
                            "error": str(exc)[:1000],
                        }
                    )
                    continue
                if review_id in rejected_ids:
                    continue
                persisted = reviews_by_id.get(review_id)
                if persisted and persisted[1].resolve(strict=False) != path.resolve(strict=False):
                    reviews_by_id.pop(review_id, None)
                    rejected_ids.add(review_id)
                    resource_errors.append(
                        {
                            "resource_id": review_id,
                            "path": str(path),
                            "error": f"duplicate Paper review ID: {review_id}",
                        }
                    )
                    continue
                merged = {**(persisted[0] if persisted else {}), **review}
                reviews_by_id[review_id] = (merged, path)
            records: list[dict[str, Any]] = []
            for review, path in reviews_by_id.values():
                check_scan_cancelled()
                try:
                    records.append(self._record_for_review(review, path))
                except Exception as exc:
                    resource_errors.append(
                        {
                            "resource_id": stripped_text(review.get("review_id")),
                            "path": str(path),
                            "error": str(exc)[:1000],
                        }
                    )
        return records, {
            **cursor,
            "review_db_revision": revision,
            "review_count": len(records),
            "live_review_count": len(live_reviews),
            "markdown_review_count": len(markdown_paths),
            "resource_errors": resource_errors,
        }


ADAPTERS = (PaperManifestAdapter, PaperReviewAdapter)
