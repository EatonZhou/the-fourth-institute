"""Bounded, actor-scoped resolution of heterogeneous resource addresses."""
import logging
from contextlib import ExitStack

from .discovery_store import KINDS
from .service_index import reference_records

MAX_ADDRESSES = 100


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
    grouped = {}
    for address in unique:
        try:
            parsed = service.parse_address(address)
            roots.add(parsed.root_id)
            if parsed.resource_type in KINDS and not parsed.suffix:
                grouped.setdefault(parsed.resource_type, set()).add(parsed.root_id)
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
            else:
                if grouped:
                    try:
                        scope.enter_context(reference_records(service, grouped, actor))
                    except Exception as error:
                        # A bad descriptor or failed provider affects only its own item.
                        logging.getLogger(__name__).warning("batch projection failed (%s)", type(error).__name__)
        reads = {a: read(a) for a in unique}
        return {"items": [reads[a] if isinstance(a, str) and a in reads else {"status": "missing"}
                          for a in addresses]}
