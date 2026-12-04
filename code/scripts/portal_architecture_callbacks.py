"""Report deferred work in source and reconciliation coverage in the installed kernel."""
import ast
from importlib import import_module

CALLBACKS = {"after_commit", "defer_until_state_unlock"}


def _callers(path, source):
    tree = ast.parse(source, filename=path)
    aliases = {alias.asname or alias.name: alias.name for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom) for alias in node.names if alias.name in CALLBACKS}
    rows = []

    def visit(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = (*scope, node.name)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                name = func.attr
            elif isinstance(func, ast.Name):
                name = aliases.get(func.id, func.id)
            else:
                name = None
            if name in CALLBACKS:
                rows.append({"callback": name, "path": path, "line": node.lineno,
                             "caller": ".".join(scope) or "<module>"})
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return rows


def observe_callbacks(repo):
    rows, errors = [], {}
    try:
        for path in repo.scan_paths():
            if not path.endswith(".py"):
                continue
            try:
                source = repo.read(path)
                if any(name in source for name in CALLBACKS):
                    rows.extend(_callers(path, source))
            except Exception as exc:
                errors[path] = type(exc).__name__
    except Exception as exc:
        errors["source_inventory"] = type(exc).__name__
    return {"source_commit": repo.commit or None, "callers": rows, "unavailable": errors}


def observe_reconciliation():
    """Use real bindings, including registrations supplied by installed features."""
    from management_portal.hatg.catalog import instruction_catalog

    catalog = instruction_catalog()
    missing, errors = [], {}
    owners = {item.owner for item in catalog.values() if item.mutates}
    modules = {"lineage": "society_service.isa", "execution": "execution.isa",
               "resource": "resources.isa", "web": "web.web_isa"}
    for owner in sorted(owners):
        try:
            binding = import_module("management_portal." + modules[owner]).binding()
            missing.extend(name for name, item in catalog.items()
                           if item.owner == owner and item.mutates and name not in binding.recover_interrupted)
        except Exception as exc:
            errors[owner] = type(exc).__name__
    return {"source": "installed_instruction_catalog", "without_reconciliation": sorted(missing),
            "unavailable": errors}
