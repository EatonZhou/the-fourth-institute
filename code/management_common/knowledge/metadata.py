from collections.abc import Mapping


def validate_metaness(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 10:
        raise ValueError("metaness 必须是 1 到 10 的整数")
    return value


def document_metaness(metadata: Mapping[str, object]) -> int | None:
    if "metaness" not in metadata:
        return None
    return validate_metaness(metadata["metaness"])


def first_heading(text: str) -> str:
    """Use the first heading as a document title only if it is an H1."""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            return line[2:].strip() if line.startswith("# ") else ""
    return ""


def first_non_heading_line(text: str) -> str:
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            continue
        line = line.removeprefix("-").strip()
        if line:
            return line
    return ""
