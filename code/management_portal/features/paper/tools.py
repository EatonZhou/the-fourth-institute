"""Web handlers for Paper tools."""

from . import page_tools, reader_tools

OWNER = "web"


def export_paper_bibtex(inv):
    from management_portal.features.paper.bibtex import export_request
    return export_request(inv.call.arguments, actor=inv.caller)


def get_translation_binding(inv):
    from management_portal.features.paper.translation_binding import inspect_binding
    return inspect_binding(inv.caller)


HANDLERS = {
    "ExportPaperBibtex": export_paper_bibtex,
    "GetPaperTranslationBinding": get_translation_binding,
    **page_tools.HANDLERS,
    **reader_tools.HANDLERS,
}

REPLAY_VIEWS = {"CommitPaperAnnotations": reader_tools.replay_annotation_commit}
