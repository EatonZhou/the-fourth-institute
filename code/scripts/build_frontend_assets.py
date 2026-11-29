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


def run(*, check: bool, with_paper: bool) -> None:
    outputs = {}
    for item in json.loads(COPY_MAP.read_text(encoding="utf-8")):
        output = CODE / item["output"]
        if not with_paper and "/zotero_prototype/" in item["output"]:
            continue
        data = (CODE / item["source"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError(f"Vendored asset checksum mismatch: {item['source']}")
        outputs[output] = data
    outputs[OUTPUT] = build().encode("utf-8")
    for path, data in outputs.items():
        emit(path, data, check=check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--without-paper", action="store_true", help="Allow a staged distribution without the Paper feature")
    args = parser.parse_args()
    try:
        run(check=args.check, with_paper=not args.without_paper)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
