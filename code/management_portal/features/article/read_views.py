"""Article catalog projection shared by HTTP and instruction readers."""
from datetime import datetime
from urllib.parse import quote

from . import registry, build_results


def list_articles(actor, *, resource_service):
    # Filter before reading build results: PDF existence is private metadata too.
    visible = {str(item.get("resource_id") or "") for item in
               resource_service.query(resource_types=["article"], actor=actor, limit=5000).get("resources") or []}
    articles = []
    for record in registry.load_article_records():
        article_id = str(record.get("id") or "")
        if article_id not in visible:
            continue
        item = dict(record)
        try:
            path = build_results.compiled_article_pdf(article_id)
            stat = path.stat()
            item["compiled_pdf"] = {
                "available": True, "size": stat.st_size, "pdf_version": build_results.pdf_version(stat),
                "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
                "url": f"/api/articles/{quote(article_id, safe='')}/pdf",
            }
        except FileNotFoundError:
            item["compiled_pdf"] = {"available": False}
        articles.append(item)
    return {"articles": articles}
