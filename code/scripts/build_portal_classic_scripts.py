"""Generate synchronous bridge files used by unmigrated document hosts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_portal.web import script_groups


def generated_files() -> dict[Path, str]:
    static = script_groups.STATIC
    outputs = {}
    lists = {}
    for group in script_groups.groups():
        legacy, _ = script_groups.assets(group)
        lists[group] = legacy
    for module in sorted(static.glob("*.mjs")):
        source = module.read_text(encoding="utf-8")
        if "// @classic" not in source:
            continue
        if (bridge := script_groups.classic_source(source)) is not None:
            outputs[module.with_suffix(".js")] = bridge
    # Existing fixture servers consume this projection. Portal and the release
    # tool both read the native graph and never use this generated list.
    outputs[static.parent / "script_groups.json"] = json.dumps(lists, indent=2) + "\n"
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    stale = []
    for file, content in generated_files().items():
        if file.is_file() and file.read_text(encoding="utf-8") == content:
            continue
        if check:
            stale.append(file.name)
        else:
            file.write_text(content, encoding="utf-8")
    if stale:
        parser.exit(1, "Outdated classic scripts: " + ", ".join(stale) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
