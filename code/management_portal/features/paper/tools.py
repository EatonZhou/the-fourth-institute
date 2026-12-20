"""Web handlers for Paper tools."""

from . import favorites, page_tools, reader_tools

OWNER = "web"


def export_paper_bibtex(inv):
    from management_portal.features.paper.bibtex import export_request
    return export_request(inv.call.arguments, actor=inv.caller)


def get_translation_binding(inv):
    from management_portal.features.paper.translation_binding import inspect_binding
    return inspect_binding(inv.caller)


def list_archives(inv):
    return {"archives": favorites.archives(inv.caller, **inv.arguments)}


def create_archive(inv):
    return favorites.create_archive(inv.caller, inv.argument("archive"), owner=inv.argument("owner"))


def create_folder(inv):
    return favorites.create_folder(inv.caller, inv.argument("archive"), inv.argument("parent_id", ""),
                                   inv.argument("name"), owner=inv.argument("owner"))


def place_paper(inv):
    return favorites.place_paper(inv.caller, inv.argument("archive"), inv.argument("paper_id"),
                                 inv.argument("folder_id", ""), owner=inv.argument("owner"))


HANDLERS = {
    "ListPaperArchives": list_archives,
    "GetPaperArchiveTree": lambda inv: favorites.archive_tree(inv.caller, **inv.arguments),
    "CreatePaperArchive": create_archive,
    "CreatePaperArchiveFolder": create_folder,
    "PlacePaperInArchive": place_paper,
    "SetPaperFavorite": lambda inv: favorites.set_favorite(inv.caller, **inv.arguments),
    "ExportPaperBibtex": export_paper_bibtex,
    "GetPaperTranslationBinding": get_translation_binding,
    **page_tools.HANDLERS,
    **reader_tools.HANDLERS,
}

REPLAY_VIEWS = {"CommitPaperAnnotations": reader_tools.replay_annotation_commit}
