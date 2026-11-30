"""Scan probe evidence for synthetic credential markers without echoing them."""
from collections.abc import Mapping


def assert_credential_absent(marker: str, evidence: Mapping[str, str | bytes]) -> None:
    needle = marker.encode()
    if not needle:
        raise ValueError("A credential probe needs a nonempty marker")
    locations = [label for label, content in evidence.items()
                 if needle in (content if isinstance(content, bytes) else content.encode())]
    if locations:
        raise AssertionError("Synthetic credential present in " + ", ".join(sorted(locations)))
