"""Validate authorized input alternatives before dispatch."""
from pathlib import PurePosixPath
import re

from ..session.input_binding import is_input_scoped_turn


def validate_input_variants(request):
    spec = request.metadata.get("input_variants")
    if spec is None:
        return None
    if not isinstance(spec, dict) or spec.keys() - {"version"} != {"path_prompt", "materials"}:
        raise ValueError("Unsupported input_variants contract")
    session = request.session
    if ((session.mode != "stateless" and not is_input_scoped_turn(request)) or request.input_media
            or (request.service_type, request.operation) not in {
                ("agent_session", "turn"), ("chat_completion", "generate")}):
        raise ValueError("input_variants requires a stateless or input-scoped text execution")
    if not isinstance(spec["path_prompt"], str) or not spec["path_prompt"].strip():
        raise ValueError("input_variants path_prompt must be nonempty text")
    if not isinstance(request.prompt, str) or not request.prompt.strip():
        raise ValueError("input_variants full prompt must be nonempty text")
    materials = spec["materials"]
    if not isinstance(materials, list) or not materials:
        raise ValueError("input_variants requires identified materials")
    identities, paths = set(), set()
    for material in materials:
        if not isinstance(material, dict) or set(material) != {"identity", "sha256", "path"}:
            raise ValueError("Invalid input_variants material")
        identity, sha, path = (material[key] for key in ("identity", "sha256", "path"))
        if not isinstance(identity, str) or not identity.strip() or "\x00" in identity:
            raise ValueError("Invalid input_variants material identity")
        if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("Invalid input_variants material digest")
        if not isinstance(path, str) or "\x00" in path or not PurePosixPath(path).is_absolute():
            raise ValueError("input_variants requires absolute material paths")
        if identity in identities or path in paths:
            raise ValueError("Duplicate input_variants material")
        identities.add(identity)
        paths.add(path)
    return spec
