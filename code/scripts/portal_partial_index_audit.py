"""Inventory partial indexes and compare their predicates with literal read SQL.

This is source evidence, not a planner or a SQL evaluator. Only positive,
explicit conjuncts in a flat SELECT are recognized as present.
"""

from __future__ import annotations

import ast
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath


def index_catalog(connection):
    names = defaultdict(set)
    for schema, table in connection.execute("""
        SELECT n.nspname,t.relname FROM pg_catalog.pg_class t
        JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
        WHERE t.relkind IN ('r','p','m','v','f') AND n.nspname !~ '^pg_'
          AND n.nspname<>'information_schema'"""):
        names[table].add(schema)
    indexes = [
        dict(row)
        for row in connection.execute("""
        SELECT n.nspname AS schema,t.relname AS relation,i.relname AS name,
               pg_catalog.pg_get_expr(x.indpred,x.indrelid) AS predicate, x.indisvalid AS valid
        FROM pg_catalog.pg_index x JOIN pg_catalog.pg_class i ON i.oid=x.indexrelid
        JOIN pg_catalog.pg_class t ON t.oid=x.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace
        WHERE x.indpred IS NOT NULL AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
        ORDER BY 1,2,3""")
    ]
    return indexes, names


def statement_statistics(connection):
    from psycopg import sql

    row = connection.execute("""SELECT n.nspname FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON e.extnamespace=n.oid WHERE e.extname='pg_stat_statements'""").fetchone()
    if not row:
        return {"unavailable": "extension_not_installed"}
    rows = connection.execute(
        sql.SQL("""SELECT queryid::text, query, sum(calls) AS calls,
            sum(shared_blks_read)::float8 / sum(calls) AS mean_shared_pages_read,
            sum(shared_blks_hit)::float8 / sum(calls) AS mean_shared_pages_hit
        FROM {}.pg_stat_statements WHERE dbid=(SELECT oid FROM pg_catalog.pg_database
            WHERE datname=current_database()) AND calls>0
        GROUP BY queryid,query ORDER BY queryid,query""").format(sql.Identifier(row[0]))
    )
    return {"rows": [dict(row) for row in rows]}


# PostgreSQL operators, quoted tokens, parameters and comments must stay atomic:
# e.g. a quoted 'WHERE a IS NULL' does not supply a predicate.
TOKEN = re.compile(
    r"""--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|\$\d+|%s|::|->>|->|<>|<=|>=|!=|[\w$]+|[^\s]""", re.DOTALL
)
IDENT = re.compile(r"^[a-z_][\w$]*$")
DYNAMIC = "__dynamic_sql__"
RESERVED = {
    "join", "inner", "left", "right", "full", "cross", "natural", "outer",
    "on", "where", "group", "order", "limit", "offset", "fetch", "union",
    "intersect", "except", "for", "having", "window", "using", "returning", "as",
}


def tokens(statement):
    return [
        t if t.startswith(("'", '"')) else t.lower()
        for t in TOKEN.findall(statement)
        if not t.startswith(("--", "/*"))
    ]


def identifier(token):
    if token.startswith('"'):
        return token[1:-1].replace('""', '"')
    return token if IDENT.fullmatch(token) else ""


def references(words):
    """Potential FROM/JOIN references, even for statements too complex to classify."""
    for i, word in enumerate(words[:-1]):
        if word not in ("from", "join"):
            continue
        j = i + 1
        schema, table = "", identifier(words[j])
        if not table:
            continue
        j += 1
        if words[j : j + 1] == ["."] and j + 1 < len(words):
            schema, table = table, identifier(words[j + 1])
            j += 2
        if words[j : j + 1] == ["as"]:
            j += 1
        alias = identifier(words[j]) if j < len(words) and words[j] not in RESERVED else ""
        yield schema, table, alias or table


def split_at(words, separators):
    chunks, depth, start = [], 0, 0
    for i, word in enumerate(words):
        if depth == 0 and word in separators:
            chunks.append(words[start:i])
            start = i + 1
        depth += (word == "(") - (word == ")")
    return chunks + [words[start:]]


def strip_outer(words):
    while len(words) >= 2 and words[0] == "(" and words[-1] == ")":
        depth = 0
        for word in words[:-1]:
            depth += (word == "(") - (word == ")")
            if not depth:
                return words
        words = words[1:-1]
    return words


def conjuncts(words):
    words = strip_outer(words)
    parts = split_at(words, {"and"})
    if len(parts) == 1:
        return [words]
    return [item for part in parts for item in conjuncts(part)]


def canonical_atom(words, alias=""):
    clean = []
    i = 0
    while i < len(words):
        word = words[i]
        if alias and identifier(word) == alias and words[i + 1 : i + 2] == ["."]:
            i += 2
            continue
        clean.append(word)
        i += 1
        if word.startswith("'") and words[i : i + 2] == ["::", "text"]:
            i += 2
    return tuple(clean)


def predicate_evidence(words, predicate, alias, multiple):
    required = conjuncts(tokens(predicate))
    # Discard nested SELECTs for the outer comparison. Dynamic fragments and
    # references found only inside a subquery remain explicitly unresolved.
    outer = []
    depth, skipped = 0, None
    for i, word in enumerate(words):
        if word == "(":
            depth += 1
            if skipped is None and words[i + 1 : i + 2] in (["select"], ["with"]):
                skipped = depth
                outer.append(DYNAMIC)
        if skipped is None:
            outer.append(word)
        if word == ")":
            if skipped == depth:
                skipped = None
            depth -= 1
    outer_aliases = {ref[2] for ref in references(outer)}
    # Only WHERE and inner-JOIN ON supply restrictions on their input. For an
    # outer join collect WHERE evidence only, since ON can preserve one side.
    allow_on = not set(outer) & {"left", "right", "full"}
    filters, part, reading, depth = [], [], False, 0
    for word in outer:
        if depth == 0 and word in RESERVED and word != "as":
            if reading:
                filters.extend(conjuncts(part))
            reading, part = word == "where" or (word == "on" and allow_on), []
        elif reading:
            part.append(word)
        depth += (word == "(") - (word == ")")
    if reading:
        filters.extend(conjuncts(part))
    atoms = {
        canonical_atom(f, alias)
        for f in filters
        if not multiple or any(identifier(w) == alias and f[i + 1 : i + 2] == ["."] for i, w in enumerate(f))
    }
    missing = [" ".join(p) for p in required if canonical_atom(p) not in atoms]
    if (
        alias not in outer_aliases
        or outer[0] != "select"
        or set(outer) & {"union", "except", "intersect", "or", "between", "using", "natural"}
    ):
        return "undetermined", "query_scope_or_boolean_expression", missing
    if any(DYNAMIC in w or "$$" in w or "{" in w for w in words):
        return "undetermined", "generated_sql", missing
    if not missing:
        return "explicit", None, []
    # Strict scalar comparisons on an ordinary column require a non-null
    # operand. This common filter need not repeat the index's IS NOT NULL.
    # Restrict the proof to literal/parameter operands and simple columns.
    strict = {"=", "<", ">", "<=", ">=", "<>", "!="}

    def nonnull_comparison(column):
        return any(
            len(a) == 3
            and a[0] == column
            and a[1] in strict
            and (a[2].startswith("'") or a[2].isdecimal() or a[2] == "%s" or re.fullmatch(r"\$\d+", a[2]))
            for a in atoms
        )

    terms = [canonical_atom(p) for p in required]
    if all(
        term in atoms
        or (len(term) == 4 and term[1:] == ("is", "not", "null") and nonnull_comparison(term[0]))
        for term in terms
    ):
        return "implied_by_comparison", None, []
    if any(
        len(term) == 3
        and any(
            len(a) == 3 and a[:2] == term[:2] and (a[2] == "%s" or re.fullmatch(r"\$\d+", a[2]))
            for a in atoms
        )
        for term in terms
    ):
        return "undetermined", "parameter_values", missing
    if not allow_on or words.count("select") > 1 or (multiple and any("." not in f for f in filters)):
        return "undetermined", "join_or_subquery_scope", missing
    return "missing_explicit_predicate", None, missing


def shape(words):
    # The PostgreSQL statistics extension substitutes parameters for constants.
    return tuple(
        "?" if w.startswith("'") or w.isdecimal() or w == "%s" or re.fullmatch(r"\$\d+", w) else w
        for w in words
    )


def source_sql(path, source):
    if path.endswith(".sql"):
        for part in split_at(tokens(source), {";"}):
            if part and part[0] in ("select", "with"):
                yield None, part
        return
    tree = ast.parse(source)

    # Consume interpolated strings and concatenations as a unit. Inspecting a
    # prefix separately can report a missing filter supplied by the suffix.
    def fragment(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(fragment(value) for value in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return fragment(node.left) + fragment(node.right)
        return DYNAMIC

    def expressions(node):
        if isinstance(node, (ast.JoinedStr, ast.Constant)) or (
            isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)
        ):
            yield node
        else:
            for child in ast.iter_child_nodes(node):
                yield from expressions(child)

    # Implicit Python string concatenation is already joined by the AST.
    for node in expressions(tree):
        statement = fragment(node)
        if not re.match(r"^\s*(?:select|with)\b", statement, re.IGNORECASE):
            continue
        yield node.lineno, tokens(statement.rstrip().rstrip(";"))


def compare_read_paths(repo, indexes, names, statistics):
    by_table = defaultdict(list)
    for index in indexes:
        by_table[index["relation"]].append(index)

    paths, coverage, unavailable = [], Counter(), []
    stats_by_shape, live = defaultdict(list), []
    hidden = 0
    for stat in statistics.get("rows", []):
        query = stat["query"]
        if not stat["queryid"] or not query or query == "<insufficient privilege>":
            hidden += 1
            continue
        if not re.match(r"^\s*(?:select|with)\b", query, re.IGNORECASE):
            continue
        words = tokens(query.strip().rstrip(";"))
        relations = sorted(
            {
                i["schema"] + "." + table
                for schema, table, _ in references(words)
                for i in by_table.get(table, ())
                if not schema or i["schema"] == schema
            }
        )
        if relations:
            details = {k: v for k, v in stat.items() if k != "query"}
            details["calls"] = int(details["calls"])
            details["candidate_relations"] = relations
            live.append(details)
            stats_by_shape[shape(words)].append(stat["queryid"])

    for path in repo.scan_paths(extra_suffixes=(".sql",)):
        parts = PurePosixPath(path).parts
        if parts[0] not in {
            "management_common",
            "management_portal",
            "knowledge_board_lan",
            "skill_board_lan",
            "scripts",
        } or not path.endswith((".py", ".sql")):
            continue
        try:
            source = repo.read(path)
            if not re.search(r"\b(?:select|with)\s", source, re.IGNORECASE):
                continue
            for line, words in source_sql(path, source):
                refs = list(references(words))
                if any(DYNAMIC in w or "{" in w for w in words):
                    coverage["dynamic_select_fragments"] += 1
                for schema, table, alias in refs:
                    for index in by_table.get(table, ()):
                        if schema and schema not in (index["schema"], DYNAMIC):
                            continue
                        status, reason, missing = predicate_evidence(
                            words, index["predicate"], alias, len(refs) > 1
                        )
                        if sum(ref[2] == alias for ref in refs) > 1:
                            status, reason = "undetermined", "alias_in_multiple_scopes"
                        if schema == DYNAMIC or (not schema and len(names[table]) != 1):
                            status, reason = "undetermined", "schema_resolution"
                        paths.append(
                            {
                                "path": path,
                                "line": line,
                                "alias": alias,
                                "index": index["schema"] + "." + index["name"],
                                "status": status,
                                "reason": reason,
                                "unmatched_conjuncts": missing,
                                "statistics_queryids": stats_by_shape.get(shape(words), []),
                            }
                        )
                        coverage[status] += 1
        except (OSError, UnicodeError, SyntaxError, ValueError) as exc:
            unavailable.append({"path": path, "error": type(exc).__name__})
    return {
        "indexes": indexes,
        "source_paths": paths,
        "counts": dict(coverage),
        "unreadable_sources": unavailable,
        "statistics": {
            "unavailable": statistics.get("unavailable"),
            "hidden_rows": hidden,
            "statements": live,
        },
        "scope": "Literal SELECT/WITH in product and script Python/SQL files. Generated SQL and search paths may "
        "be unresolved. Missing means no explicit matching conjunct was found. Equivalent restrictions "
        "and planner index use require a plan. Statistics links match query shape, not a call site.",
    }
