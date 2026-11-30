"""Report references to old source paths and module names in a move mapping."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Iterable, Mapping

if __package__:
    from .check_portal_architecture import top_level_imports
else:
    from check_portal_architecture import top_level_imports


def read_mapping(path: Path) -> dict[str, str]:
    mapping = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        fields = line.replace(" -> ", " ").split()
        if len(fields) != 2 or fields[0] in mapping:
            raise ValueError(f"{path}:{number}: expected one unique old/new path pair")
        mapping[fields[0]] = fields[1]
    return mapping


def _spellings(old_path: str) -> set[str]:
    path = PurePosixPath(old_path)
    if len(path.parts) == 1:
        return {old_path}
    module_path = path.with_suffix("") if path.suffix == ".py" else path
    if module_path.name == "__init__":
        module_path = module_path.parent
    dotted = ".".join(module_path.parts)
    return {old_path, dotted} if path.suffix in {"", ".py"} else {old_path}


def scan(root: Path, mapping: Mapping[str, str], paths: Iterable[Path]) -> list[dict]:
    owners: dict[str, set[str]] = {}
    for old in mapping:
        for spelling in _spellings(old):
            owners.setdefault(spelling, set()).add(old)
    if not owners:
        return []
    alternatives = "|".join(re.escape(spelling) for spelling in sorted(owners, key=lambda item: (-len(item), item)))
    references = re.compile(rf"(?<![\w.])(?:{alternatives})(?![\w-])")
    matches = []
    for path in sorted(set(paths)):
        source = root / path
        if source.is_symlink() or not source.is_file():
            continue
        try:
            content = source.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "\0" in content:
            continue
        relative = path.as_posix()
        findings = {(number, match.group()) for number, line in enumerate(content.splitlines(), 1)
                    for match in references.finditer(line)}
        if path.suffix == ".py":
            try:
                imports = top_level_imports(content, relative, include_deferred=True)
            except SyntaxError:
                imports = ()
            findings.update((number, name) for number, name in imports if name in owners)
        findings.update((1, spelling) for spelling in owners if relative == spelling or relative.startswith(spelling + "/"))
        for number, spelling in findings:
            for old in owners[spelling]:
                matches.append({"file": relative, "line": number,
                                "old": old, "new": mapping[old], "reference": spelling})
    return sorted(matches, key=lambda item: (item["file"], item["line"], item["old"], item["reference"]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mapping", type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=args.root
    ).split(b"\0")
    paths = (Path(name.decode()) for name in names if name)
    matches = scan(args.root, read_mapping(args.mapping), (path for path in paths
                   if (args.root / path).resolve() != args.mapping.resolve()))
    print(json.dumps(matches, ensure_ascii=False, indent=2))
    return int(bool(matches))


if __name__ == "__main__":
    raise SystemExit(main())
