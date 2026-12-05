"""Every name a Portal function reads resolves to something its module defines.

A function that calls a name its module never imports or defines fails only
when that line runs, with ``NameError``.  Tests that replace the function, or
never reach the branch, pass anyway: ``execution_client.reset_provider_context``
called ``get_agent_data_store`` without importing it, and clearing a
Resident's context on Session restart failed while the restart tests, which
stub that function, passed.

The check reads each source file's symbol table.  A name a function reads as
a global must be assigned or imported at module level, or be a builtin.
Annotations are not checked: with ``from __future__ import annotations`` they
are never evaluated.  Modules with ``import *`` are skipped, since their
globals cannot be known without importing.

"""
from __future__ import annotations

import builtins
import symtable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("management_portal", "management_common", "knowledge_board_lan", "skill_board_lan", "scripts", "tests")
MODULE_NAMES = {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__builtins__", "__path__", "__annotations__"}
KNOWN = set(dir(builtins)) | MODULE_NAMES


def python_files(root: Path = ROOT) -> list[Path]:
    return sorted(
        path for source in SOURCES for path in (root / source).rglob("*.py")
        if not {"node_modules", "__pycache__", "vendor"} & set(path.parts)
    )


def _undefined_names(path: Path) -> list[str]:
    return undefined_names(path.read_text(encoding="utf-8"), str(path))


def undefined_names(source: str, path: str) -> list[str]:
    if "import *" in source:
        return []
    module = symtable.symtable(source, str(path), "exec")
    defined = {symbol.get_name() for symbol in module.get_symbols()
               if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()} | KNOWN
    def global_bindings(table):
        for child in table.get_children():
            for symbol in child.get_symbols():
                if symbol.is_declared_global() and (symbol.is_assigned() or symbol.is_imported()):
                    yield symbol.get_name()
            yield from global_bindings(child)

    defined.update(global_bindings(module))
    found = [f"<module> reads {symbol.get_name()}" for symbol in module.get_symbols()
             if symbol.is_referenced() and symbol.get_name() not in defined]

    def visit(table: symtable.SymbolTable) -> None:
        for symbol in table.get_symbols():
            if (symbol.is_global() and symbol.is_referenced()
                    and symbol.get_name() not in defined):
                found.append(f"{table.get_name()} reads {symbol.get_name()}")
        for child in table.get_children():
            visit(child)

    for child in module.get_children():
        visit(child)
    return found


def main() -> int:
    undefined = [
        f"{path.relative_to(ROOT)}: {problem}"
        for path in python_files() for problem in _undefined_names(path)
    ]
    for problem in undefined:
        print(problem)
    return int(bool(undefined))


if __name__ == "__main__":
    raise SystemExit(main())
