"""Bounded, actor-scoped resolution of heterogeneous resource addresses."""
import logging
from contextlib import ExitStack

from .discovery_store import KINDS
from .resource_types import batch_deployment
from .service_index import discovery_records, reference_records

MAX_ADDRESSES = 100


def validate(addresses):
    if not isinstance(addresses, list) or len(addresses) > MAX_ADDRESSES:
        raise ValueError("addresses must be an array of at most 100 addresses")


def principal_favorites(service, selections, actor):
    """Typed navigation targets include Project names outside the resource ID grammar."""
    from management_common.feature_contributions import contributions
    from .project_registry import registered_project_ids

    validate(selections)
    groups = {"project": {}, "lineage": {}}
    for selection in selections:
        if not isinstance(selection, str):
            raise ValueError("Expected a Project or Lineage bookmark")
        kind, _, identifier = selection.partition(":")
        if kind not in groups or not identifier or len(identifier) > 256:
            raise ValueError("Expected a Project or Lineage bookmark")
        if kind == "lineage":
            service.validate_id(identifier, kind)
        groups[kind][identifier] = selection

    items = {}
    with service._access.reference_batch(set(groups["lineage"]) | set(groups["project"]), actor=actor):
        for kind, targets in groups.items():
            allowed = set()
            for rid, selection in targets.items():
                if service._access.can_read({"resource_id": rid}, actor=actor):
                    allowed.add(rid)
                else:
                    items[selection] = {"status": "denied"}
            if not allowed:
                continue
            try:
                if kind == "lineage":
                    records, invalid, _ = discovery_records(service, {"lineage": allowed}, actor)
                else:
                    if not any("project" in providers for _, providers in contributions("resource.authoritative_records")):
                        raise RuntimeError("Project authority not installed")
                    records = {rid: {"title": rid} for rid in registered_project_ids(allowed)}
                    invalid = set()
            except Exception as error:
                logging.getLogger(__name__).warning("bookmark %s read failed (%s)", kind, type(error).__name__)
                records, invalid = {}, allowed
            for rid in allowed:
                record = records.get(rid)
                if record is None:
                    row = {"status": "unavailable" if rid in invalid else "missing"}
                else:
                    row = {"status": "available", "title": str(record.get("title") or ""),
                           "leader_resident_id": str((record.get("attributes") or {}).get("leader_resident_id") or "")}
                items[targets[rid]] = row
    return {"items": items}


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
    lineages = {}
    workspaces = {}
    todos = {}
    tools = {}
    for address in unique:
        try:
            parsed = service.parse_address(address)
            roots.add(parsed.root_id)
            if parsed.resource_type == "lineage" and not parsed.suffix:
                lineages[address] = parsed
            if parsed.resource_type == "workspace" and not parsed.suffix:
                workspaces[address] = parsed.root_id
            if parsed.resource_type == "mailbox_todo" and not parsed.suffix:
                todos[address] = parsed.root_id
            if parsed.resource_type == "tool" and not parsed.suffix:
                tools[address] = parsed.root_id
            if parsed.resource_type in KINDS and not parsed.suffix:
                grouped.setdefault(parsed.resource_type, set()).add(parsed.root_id)
        except ValueError:
            # Upload references and provider-specific addresses still use the single reader.
            continue
    reads = {address: {"status": "unavailable"} for address in lineages}

    def read_roots(kind, targets, reference_roots):
        ids = set(targets.values())
        if len(ids) < 2:
            return
        try:
            # End the scope before reading any files, even under the same roots.
            with reference_roots(service, ids, actor):
                reads.update({address: read(address) for address in targets})
        except Exception as error:
            # The single reader below still enforces both permission layers.
            logging.getLogger(__name__).warning("%s batch failed (%s)", kind, type(error).__name__)

    with batch_deployment(), ExitStack() as scope:
        if roots:
            try:
                scope.enter_context(service._access.reference_batch(roots, actor=actor))
            except Exception as error:
                logging.getLogger(__name__).warning("resolve failed (%s)", type(error).__name__)
                # Keep ordinary per-item permission checks if bulk evaluation is unavailable.
            else:
                if len(todos) > 1:
                    from .providers.mailbox_todo import reference_roots as todo_roots

                    read_roots("Todo", todos, todo_roots)
                if len(workspaces) > 1:
                    from .providers.workspace import reference_roots as workspace_roots

                    read_roots("Workspace", workspaces, workspace_roots)
                if len(tools) > 1:
                    from .providers.tool import reference_roots as tool_roots

                    read_roots("Tool", tools, tool_roots)
                if grouped:
                    from .service_reads import lineage_reference

                    try:
                        visible, failed = scope.enter_context(reference_records(service, grouped, actor))
                    except Exception as error:
                        logging.getLogger(__name__).warning("batch projection failed (%s)", type(error).__name__)
                    else:
                        for address, parsed in lineages.items():
                            rid = parsed.root_id
                            if rid in visible:
                                try:
                                    ref = lineage_reference(service, parsed, visible[rid], actor)
                                except (KeyError, ValueError, RuntimeError, OSError):
                                    continue
                                reads[address] = {"status": "available", "reference": ref}
                            elif rid not in failed:
                                reads[address] = {"status": "missing"}
        reads.update({a: read(a) for a in unique if a not in reads})
        return {"items": [reads[a] if isinstance(a, str) and a in reads else {"status": "missing"}
                          for a in addresses]}
