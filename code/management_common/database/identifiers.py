"""Quoting individual PostgreSQL identifiers for SQL string adapters."""


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'
