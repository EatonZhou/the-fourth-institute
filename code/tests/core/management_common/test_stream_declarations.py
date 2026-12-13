"""Change stream ownership and deferred source definitions."""
import pytest

from management_common.state.registry import StateDeclaration, Stream
from management_common.state.catalog import declarations
from management_common.state.stream_sources import CORE_SOURCES


def test_stream_names_and_source_triggers_are_unique():
    """同名流水和重复源触发器在安装前被状态声明检查识别。"""
    with pytest.raises(ValueError, match="Duplicate stream declaration for mailbox"):
        declarations(StateDeclaration("other-stream-owner", streams=(Stream("mailbox", "recipient", "id"),)))
    with pytest.raises(ValueError, match="Duplicate stream source"):
        declarations(StateDeclaration("other-source-owner", stream_sources=(CORE_SOURCES[0],)))
