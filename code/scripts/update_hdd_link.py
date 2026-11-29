"""Materialize one registered disk reference as a relative Workspace HDD link."""
import argparse
import os
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_common.instance_manifest import load
from management_common.secure_paths import relative_parts


def materialize(link, reference, instance):
    key, _, relative = reference.partition(":")
    if key not in instance.hdd_roots() or not relative_parts(relative):
        raise ValueError("Expected a registered HDD reference")
    if link.parent.name != "HDD" or link.parent.resolve(strict=True) != link.parent:
        raise ValueError("Expected a real Workspace HDD directory")
    target = instance.resolve(reference).resolve(strict=True)
    if link.exists() and not link.is_symlink():
        raise ValueError("Refusing to replace an actual file or directory")
    temporary = link.with_name(".hdd-" + uuid4().hex)
    temporary.symlink_to(os.path.relpath(target, link.parent))
    try:
        if not temporary.samefile(target):
            raise ValueError("HDD target changed")
        temporary.replace(link)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link", type=Path)
    parser.add_argument("reference")
    options = parser.parse_args()
    materialize(options.link.absolute(), options.reference, load())
