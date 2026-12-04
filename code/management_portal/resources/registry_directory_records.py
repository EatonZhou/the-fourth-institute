"""Directory facts extracted by the resource registry owner.

Registry documents remain authoritative. These descriptors enlist only their
common derived relation rows in the authoritative writer's transaction.
"""

COLLECTIONS = ('repo', 'article', 'paper', 'knowledge', 'report')
# The trigger condition of the directory-dependency source guard; the text is
# part of the installed trigger definition and must stay as it is.
GUARD_CONDITION = "NEW.collection IN ('article','repo','paper','knowledge','report')"


def locations(collection, document):
    if collection == 'repo':
        entries = document.get('checkouts') or []
        canonical = document.get('canonical_checkout')
    elif collection == 'article':
        entries = document.get('roots') or []
        canonical = document.get('canonical_root')
    elif collection in {'paper', 'knowledge', 'report'}:
        return document.get('directories') or []
    else:
        raise ValueError('Registry collection has not declared its directory locations')
    result = [entry for entry in entries if entry.get('path')]
    if canonical and canonical not in {entry['path'] for entry in result}:
        result.append({'path': canonical, 'owner_id': document['id']})
    return result



def refresh_directory_dependency(connection, collection, resource_id, document, *, registration_paths=None):
    if collection not in COLLECTIONS:
        return
    from management_common.directory import dependencies as deps
    from management_common.directory.paths import cleanup_path
    entries = [] if document is None else [
        (str(index), resource_id, cleanup_path(entry['path']), 'protected')
        for index, entry in enumerate(locations(collection, document))]
    deps.replace(connection, 'resource', collection + ':' + resource_id, entries, registration_paths=registration_paths)

