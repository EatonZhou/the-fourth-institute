"""Execution constraints shared by admission and Lineage routing."""
from collections.abc import Mapping


def fresh_text_constraints(value: object) -> bool:
    return (
        isinstance(value, Mapping)
        and value.keys() - {"version"} == {"text_only", "context"}
        and value["text_only"] is True
        and value["context"] == "fresh"
    )
