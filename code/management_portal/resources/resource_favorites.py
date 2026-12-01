"""Personal resource bookmarks backed by the presentation store, never grants."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from management_common.resource.identity import get_resource_type_registry
from management_portal.identity import presentation_store
from management_portal.resources.address import AddressParser

_REFERENCE_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix='favorite-reference')
SHARED_SURFACES = ('paper', 'resident', 'workbench')


def canonical_address(address):
    return AddressParser(get_resource_type_registry()).parse(address).value


def storage_key(address):
    root, separator, _ = address.partition('/')
    if not separator:
        for surface in SHARED_SURFACES:
            if root.startswith(surface + '_'):
                return surface, root
        if root.startswith('lineage_'):
            return 'lineage', 'lineage:' + root
    return 'resource', address


def addresses(actor):
    if not actor:
        raise PermissionError('需要登录后操作收藏')
    result = presentation_store.favorite_ids(actor, 'resource')
    for surface in (*SHARED_SURFACES, 'lineage'):
        for value in presentation_store.favorite_ids(actor, surface):
            if surface == 'lineage':
                if not value.startswith('lineage:'):
                    continue
                value = value.split(':', 1)[1]
            result.append(value)
    return list(dict.fromkeys(result))


def set_favorite(actor, address, favorite, reference):
    if not actor:
        raise PermissionError('需要登录后操作收藏')
    if type(favorite) is not bool:
        raise ValueError('favorite must be a boolean')
    address = canonical_address(address)
    if favorite:
        reference(address, actor)
    surface, target = storage_key(address)
    presentation_store.set_favorite(actor, surface, target, favorite)
    return {'address': address, 'favorite': favorite}


def list_favorites(actor, reference):
    def resolve(address):
        try:
            item = reference(address, actor)
            return {**item, 'address': address, 'status': 'available'}
        except PermissionError:
            return {'address': address, 'status': 'denied'}
        except (KeyError, FileNotFoundError, ValueError):
            return {'address': address, 'status': 'missing'}

    targets = addresses(actor)
    if len(targets) < 2:
        return {'items': [resolve(address) for address in targets]}
    result = []
    for offset in range(0, len(targets), 4):
        reads = [_REFERENCE_READS.submit(copy_context().run, resolve, address)
                 for address in targets[offset:offset + 4]]
        result.extend(read.result() for read in reads)
    return {'items': result}
