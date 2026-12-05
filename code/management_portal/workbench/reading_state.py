"""Keep the page SDK's document shape while storing progress with its reader."""
from copy import deepcopy


# The progress panel has used both the reading document and product v1.
_PRODUCT = ('panels', 'progress', 'progress', 'product', 'v1')
PATHS = (('panels', 'progress', 'reading'), *(
    _PRODUCT + (key,) for key in (
        'read_report_refs', 'read_item_keys', 'seen_report_refs', 'reading_position', 'last_viewed_at'
    )
))


def split(document):
    preferences = deepcopy(document)
    progress = {}
    for path in PATHS:
        parent = preferences
        for part in path[:-1]:
            parent = parent.get(part) if isinstance(parent, dict) else None
        if isinstance(parent, dict) and path[-1] in parent:
            progress['/'.join(path)] = parent.pop(path[-1])
    return preferences, progress


def restore(document, progress):
    result = deepcopy(document)
    for path in PATHS:
        key = '/'.join(path)
        if key in progress:
            parent = result
            for part in path[:-1]:
                parent = parent.setdefault(part, {})
            parent[path[-1]] = progress[key]
    return result
