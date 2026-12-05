"""Materialize the generated assets while retaining existing browser URLs.

Run against the staged code tree before starting Web or packaging the release.
The vendored byte sources must already be present. No network is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from build_portal_translations import OUTPUT, build
from build_portal_module_graph import output as module_graph_output
from portal_translation_bundles import outputs as translation_outputs, prune

CODE = Path(__file__).resolve().parents[1]
COPY_MAP = Path(__file__).with_name("frontend_asset_copies.json")


def emit(path: Path, data: bytes, *, check: bool) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    if check:
        raise ValueError(f"Generated asset missing or stale: {path.relative_to(CODE)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temporary.chmod(0o644)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def run(*, check: bool, with_paper: bool) -> list[str]:
    outputs = {}
    live = CODE / "management_portal/features/test_framework/live_demo_bundle.js"
    if live.parent.is_dir():
        with live.open("rb") as source:
            inputs = json.loads(source.readline().removeprefix(b"// Live inputs "))
        for name, expected in inputs.items():
            if hashlib.sha256((CODE / name).read_bytes()).hexdigest() != expected:
                raise ValueError(f"Live demo input changed ({name}). Run npm run build:live-demo before packaging.")

    for item in json.loads(COPY_MAP.read_text(encoding="utf-8")):
        output = CODE / item["output"]
        if not with_paper and "/zotero_prototype/" in item["output"]:
            continue
        source = CODE / item["source"]
        if not source.resolve().is_relative_to(CODE) or not output.resolve().is_relative_to(CODE):
            raise ValueError(f"Asset copy outside code directory: {item}")
        data = source.read_bytes()
        outputs[output] = data
    outputs[OUTPUT] = build().encode("utf-8")
    outputs.update(translation_outputs(CODE))
    graph, data = module_graph_output(CODE / 'management_portal', outputs)
    outputs[graph] = data
    for path, data in outputs.items():
        emit(path, data, check=check)
    prune(CODE, outputs, check=check)
    return sorted(path.relative_to(CODE).as_posix() for path in outputs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--without-paper", action="store_true", help="Allow a staged distribution without the Paper feature")
    args = parser.parse_args()
    try:
        outputs = run(check=args.check, with_paper=not args.without_paper)
        print("TFI_FRONTEND_OUTPUTS=" + json.dumps(outputs))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
