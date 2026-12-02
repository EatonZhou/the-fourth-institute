from pathlib import Path
import re

from .config import execution_state_root

EXECUTION_ID = re.compile(r"execution-[0-9a-f]{24}")


def execution_activity_path(
    execution_id: str,
) -> Path | None:
    clean_execution_id = str(execution_id or "").strip()
    if not EXECUTION_ID.fullmatch(clean_execution_id):
        return None
    return (
        execution_state_root()
        / "activity"
        / f"{clean_execution_id}.jsonl"
    )
