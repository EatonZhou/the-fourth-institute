"""Identify source locations that write task rows outside the task store."""
from __future__ import annotations

import ast
import re

_VERB = r'UPDATE|INSERT\s+INTO|DELETE\s+FROM|MERGE\s+INTO|COPY|TRUNCATE(?:\s+TABLE)?'
_NAME = r'(?:"[^"]+"|\{[^{}]+\}|\w+)'
_DML = re.compile(rf'\b(?:{_VERB})\s+(?:ONLY\s+)?(?P<target>{_NAME}(?:\s*\.\s*{_NAME})?)', re.I)
_COPY_FROM = re.compile(r'\s*(?:\([^)]*\)\s*)?FROM\b', re.I)
_TASK = re.compile(r'(?:^|\.)"?tasks"?$', re.I)
_IDENTITY = re.compile(r'\b(?:task_id|lease_owner|next_attempt_at|cancel_requested_at|order_key|result_ref|progress|payload)\b', re.I)


def _sql(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join("{" + ast.unparse(part.value) + "}" if isinstance(part, ast.FormattedValue)
                       else part.value for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _sql(node.left) + _sql(node.right)
    return ""


def _strings(tree):
    # Table helpers are visible across functions. Local variables with the same
    # name can refer to different tables in different functions.
    helpers = {n.name + "()" for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
               and any(isinstance(stmt, ast.Return) and _TASK.search(_sql(stmt.value)) for stmt in n.body)}

    def visit(node, aliases):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            aliases = aliases.copy()
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = _sql(node.value)
            for target in targets:
                name = ast.unparse(target)
                if node.value and (_TASK.search(value) or ast.unparse(node.value) in aliases):
                    aliases.add(name)
                else:
                    aliases.discard(name)
        if isinstance(node, (ast.Constant, ast.JoinedStr)) or isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            yield node.lineno, _sql(node), aliases
        else:
            for child in ast.iter_child_nodes(node):
                yield from visit(child, aliases)

    yield from visit(tree, helpers)


def task_write_lines(source, *, python):
    if not _DML.search(source):
        return []
    locations = set()
    for line, sql, aliases in (_strings(ast.parse(source)) if python else [(1, source, set())]):
        for match in _DML.finditer(sql):
            if match[0].upper().startswith("COPY") and not _COPY_FROM.match(sql, match.end()):
                continue
            target = re.sub(r'\s+', '', match["target"])
            dynamic = target.strip('"')
            task_relation = bool(_TASK.search(target))
            if dynamic.startswith("{") and dynamic.endswith("}"):
                expression = dynamic[1:-1]
                # SQL string literals such as 'in progress' are values, not task columns.
                fields = re.sub(r"'(?:[^']|'')*'", "''", sql[match.end():].split(";", 1)[0])
                task_relation = (expression in aliases or re.search(r'\b(?:task_table|tasks)\(\)$', expression)
                                 or _IDENTITY.search(fields) and re.search(r'\bkind\b', fields, re.I))
            if task_relation:
                locations.add(line + sql.count("\n", 0, match.start()))
    return sorted(locations)
