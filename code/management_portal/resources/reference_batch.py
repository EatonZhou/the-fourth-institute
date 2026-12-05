"""Bounded, actor-scoped resolution of heterogeneous resource addresses."""
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import ExitStack

MAX_ADDRESSES = 100
_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="resource-reference")


def validate(addresses):
    if not isinstance(addresses, list) or len(addresses) > MAX_ADDRESSES:
        raise ValueError("addresses must be an array of at most 100 addresses")


def resolve(service, addresses, actor):
    validate(addresses)

    def read(address):
        try:
            return {"status": "available", "reference": service.reference(address, actor=actor)}
        except PermissionError:
            return {"status": "denied"}
        except (KeyError, FileNotFoundError, ValueError):
            return {"status": "missing"}
        except Exception as error:
            logging.getLogger(__name__).warning("read failed (%s)", type(error).__name__)
            # A failed domain provider cannot suppress unrelated references.
            return {"status": "unavailable"}

    unique = dict.fromkeys(a for a in addresses if isinstance(a, str) and a.strip())
    roots = set()
    for address in unique:
        try:
            roots.add(service.parse_address(address).root_id)
        except ValueError:
            # Upload references and provider-specific addresses still use the single reader.
            continue
    with ExitStack() as scope:
        if roots:
            try:
                scope.enter_context(service._access.reference_batch(roots, actor=actor))
            except Exception as error:
                logging.getLogger(__name__).warning("resolve failed (%s)", type(error).__name__)
                # Keep ordinary per-item permission checks if bulk evaluation is unavailable.
                pass
        reads = {a: _workers.submit(copy_context().run, read, a) for a in unique}
        return {"items": [reads[a].result() if isinstance(a, str) and a in reads else {"status": "missing"}
                          for a in addresses]}
