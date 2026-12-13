"""What an article build leaves: the compiled PDF, the build cache, the parsed LaTeX
diagnostics and the stored build report.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

from management_common.portal.paths import path as portal_path
from management_common.latex.diagnostics import parse_latex_diagnostics
from management_portal.features.article import build_store as article_build_store
from management_portal.resources import get_resource_service


# Compiled PDFs and LaTeX intermediates are a cache: compiling again rebuilds them.
DEFAULT_BUILD_ROOT = portal_path("cache") / "article_builds"


def pdf_version(stat) -> str:
    # Each successful build atomically replaces the published file.
    return f"{stat.st_ino:x}-{stat.st_mtime_ns:x}-{stat.st_size:x}"


def article_build_pdf_path(
    article_id: str,
    *,
    build_root: str | Path | None = None,
) -> Path:
    if not get_resource_service().is_valid_id(article_id, "article"):
        raise ValueError(f"invalid article id: {article_id}")
    root = Path(build_root or DEFAULT_BUILD_ROOT).expanduser().resolve(strict=False)
    return root / f"{article_id}.pdf"


def article_build_cache_path(
    article_id: str,
    *,
    primary_file: str | None = None,
    build_root: str | Path | None = None,
) -> Path:
    if not get_resource_service().is_valid_id(article_id, "article"):
        raise ValueError(f"invalid article id: {article_id}")
    root = Path(build_root or DEFAULT_BUILD_ROOT).expanduser().resolve(strict=False)
    cache = root / "cache" / article_id
    if primary_file is not None:
        cache /= sha256(primary_file.encode("utf-8")).hexdigest()
    return cache


def compiled_article_pdf(
    article_id: str,
    *,
    build_root: str | Path | None = None,
) -> Path:
    path = article_build_pdf_path(article_id, build_root=build_root)
    if not path.is_file():
        raise FileNotFoundError(article_id)
    return path


def matches_compiled_pdf_version(*, actor: str, article_id: str, expected_version: str) -> bool:
    """Check current read access before inspecting the published PDF.

    Only a readable, present PDF can return a version mismatch. Missing
    resources, denied access and missing builds keep their own errors.
    """
    if not actor or not actor.strip():
        raise PermissionError("Article reader required")
    get_resource_service().get(article_id, actor=actor)
    return pdf_version(compiled_article_pdf(article_id).stat()) == expected_version


def load_article_build_report(
    article_id: str,
    *,
    build_root: str | Path | None = None,
) -> dict[str, Any]:
    output = article_build_pdf_path(article_id, build_root=build_root)
    report = article_build_store.report(article_id)
    if report is None:
        report = {
            "schema": "tfi.article-build",
            "id": article_id,
            "status": "idle",
            "diagnostics": [],
            "counts": {"all": 0, "error": 0, "warning": 0, "info": 0},
            "log": "",
        }
    try:
        stat = output.stat()
    except FileNotFoundError:
        report["pdf_available"] = False
    else:
        report.update(pdf_available=True, pdf_size=stat.st_size, pdf_version=pdf_version(stat))
    return report


def _save_article_build_report(
    article_id: str,
    report: dict[str, Any],
    *,
    build_root: str | Path | None = None,
) -> dict[str, Any]:
    diagnostics = (
        report.get("diagnostics")
        if isinstance(report.get("diagnostics"), list)
        else []
    )
    counts = {
        "all": len(diagnostics),
        "error": sum(
            1 for item in diagnostics if item.get("severity") == "error"
        ),
        "warning": sum(
            1 for item in diagnostics if item.get("severity") == "warning"
        ),
        "info": sum(
            1 for item in diagnostics if item.get("severity") == "info"
        ),
    }
    payload = {
        "schema": "tfi.article-build",
        "id": article_id,
        **report,
        "counts": counts,
    }
    output = article_build_pdf_path(article_id, build_root=build_root)
    if report.get("status") in {"success", "warning"}:
        payload["pdf_build"] = {
            "primary_file": report["primary_file"], "compile_mode": report["compile_mode"],
            "version": pdf_version(output.stat()),
        }
    elif output.is_file():
        previous = article_build_store.report(article_id) or {}
        if "pdf_build" in previous:
            payload["pdf_build"] = previous["pdf_build"]
        elif previous.get("status") in {"success", "warning"} and previous.get("primary_file"):
            # Preserve SyncTeX for a published PDF from the previous cache layout.
            payload["pdf_build"] = {key: previous.get(key) for key in ("primary_file", "compile_mode")}
    article_build_store.save_report(article_id, payload)
    return load_article_build_report(article_id, build_root=build_root)
