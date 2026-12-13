"""Copy selected files under the release privacy and Skill rules."""
import gzip
import hashlib
import json
from pathlib import Path

from .sanitize import knowledge_links, private_path, scrub
from .skill_scope import SkillScope


def checksum(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def copy_content(source, target, *, selected, mappings=(), knowledge=False, anonymize=True, source_usernames=(), skill_scope=None):
    """Never dereference symlinks or include local auth/runtime caches."""
    source = Path(source)
    skill_scope = skill_scope or SkillScope()
    if skill_scope.excluded_root(source) is not None:
        return
    if source.is_symlink():
        raise ValueError("Selected content contains a symlink; resolve its scope explicitly")
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for item in sorted(source.iterdir()):
            if private_path(item.name):
                continue
            copy_content(item, target / item.name, selected=selected, mappings=mappings, knowledge=knowledge, anonymize=anonymize, source_usernames=source_usernames, skill_scope=skill_scope)
        return
    if not source.is_file():
        raise ValueError("Selected content is missing or is not a regular file")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = source.read_bytes()
    compressed_json = source.name.endswith(".json.gz")
    if compressed_json:
        content = gzip.decompress(content)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        # Binary artifacts are copied byte-for-byte, never interpreted as paths.
        target.write_bytes(content)
    else:
        from .privacy import portable_text, redact, release_code_text
        if compressed_json:
            # Frozen release fixtures are derived portable samples, not byte-identical source evidence.
            text = json.dumps(redact(json.loads(text), source_usernames), ensure_ascii=False, separators=(",", ":"))
        elif not (anonymize and source.suffix.lower() == ".json"):
            if not anonymize and source.suffix.lower() in {'.py', '.js', '.mjs', '.json', '.yaml', '.yml', '.css', '.html'}:
                text = release_code_text(text, source, source_usernames)
            else:
                text = portable_text(text, source_usernames, environment=knowledge or source.suffix.lower() in {".md", ".rst", ".txt"})
        if not anonymize:
            # Source declarations describe types/fields, not human instances.
            # Preserve their JSON shape (including password field schemas).
            text = scrub(text, mappings=mappings, anonymize=False)
        elif source.suffix.lower() == ".json":
            try:
                text = json.dumps(scrub(json.loads(text), mappings=mappings, anonymize=anonymize, source_usernames=source_usernames), ensure_ascii=False, indent=2) + "\n"
            except json.JSONDecodeError:
                text = scrub(text, mappings=mappings)
        else:
            text = scrub(text, mappings=mappings)
        if knowledge and source.suffix.lower() == ".md":
            text = knowledge_links(text, selected)
        if compressed_json:
            target.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
        else:
            target.write_text(text, encoding="utf-8")
    target.chmod(source.stat().st_mode & 0o777)
