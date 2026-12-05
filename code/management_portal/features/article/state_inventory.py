"""Durable state and distribution policies owned by this domain."""
from dataclasses import replace

from management_common.state.registry import DerivedRows, ObjectKind, Table
from .declaration import STATE as base


STATE = replace(
    base,
    objects=(*base.objects, ObjectKind("article", "resource_registry.article_registration_records",
                                    derived=(DerivedRows("directory_lifecycle.resource_creations", "resource_id"),)),),
    tables=(*base.tables,
        Table("resource_registry.article_registration_records", "business", "keep"),
        Table("resource_registry.article_restoration_records", "history", "clear"),
    ),
)
