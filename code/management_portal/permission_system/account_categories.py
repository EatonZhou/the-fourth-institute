"""Category values shared by account records and permission schemes."""
from __future__ import annotations

from typing import Any

from management_common.text_values import stripped_text

CATEGORIES = {"portal_admin": "Portal 管理员", "member": "一般用户", "intern": "实习用户"}
DEFAULT = "member"


def category_name(value: Any) -> str:
    text = stripped_text(value)
    if text not in CATEGORIES:
        raise ValueError(f"User 分类只能是：{'、'.join(CATEGORIES)}")
    return text
