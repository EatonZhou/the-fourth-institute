"""Read the released decision export, or the explicit export under test."""
import os
from pathlib import Path


def decision_text(resource_id: str) -> str:
    # This helper is at <repository>/code/tests/support/hatg_design_support.py.
    root = Path(__file__).resolve().parents[3]
    directory = Path(os.environ.get("TFI_SPEC_DECISIONS", root / "instance/example_instance/source/knowledge/decision"))
    assert directory.is_dir(), f"Missing HATG Design export: {directory} (TFI_SPEC_DECISIONS)"
    paths = sorted(directory.glob(f"*{resource_id}.md"))
    assert len(paths) == 1, f"Expected one {resource_id} in {directory}, found {paths}"
    return paths[0].read_text(encoding="utf-8")
