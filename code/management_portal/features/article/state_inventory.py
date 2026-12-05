"""Durable state and distribution policies owned by this domain."""
from dataclasses import replace

from management_common.state.registry import ObjectKind, Table
from .declaration import STATE as base


STATE = replace(
    base,
    objects=(*base.objects, ObjectKind("article", "resource_registry.article_registration_records"),),
    tables=(*base.tables,
        Table("resource_registry.article_registration_records", "business", "keep"),
        Table("resource_registry.article_restoration_records", "history", "clear"),
    ),
)
