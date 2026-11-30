from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ..lineage import lifecycle as lineage_lifecycle, moves as lineage_moves, reads as lineage_reads, resident_nodes as lineage_resident_nodes, resident_operations as lineage_resident_operations, state as lineage_state


class ResidentLineageHost:
    """Adapter exposing only the Lineage operations required by Residents."""

    @staticmethod
    def resident_delete_permission_arguments(lineage_id: str, resident_id: str) -> dict[str, Any]:
        """Derive the delete button's actual Apply request without reading or changing the graph."""
        from ..isa.definition import lineage_changes_permission_arguments

        return lineage_changes_permission_arguments({
            "lineage_id": lineage_id,
            "operations": [{"op": "delete", "kind": "resident", "id": resident_id}],
        })

    @staticmethod
    def authorize_lineage_resident_access(lineage_id: str, resident_id: str) -> str:
        return lineage_state.authorize_lineage_resident_access(lineage_id, resident_id)

    @staticmethod
    def lineage_folder(lineage_id: str) -> Path:
        return lineage_resident_operations.lineage_folder(lineage_id)

    @staticmethod
    def lineage_folder_for_project(lineage_id: str, project_id: str) -> Path:
        return lineage_resident_operations.lineage_folder_for_project(lineage_id, project_id)

    @staticmethod
    def managed_lineage_definition(lineage_id: str, actor: str) -> dict[str, Any]:
        return lineage_resident_operations.managed_lineage_definition(lineage_id, actor)


    @staticmethod
    def prepare_lineage_deletion(
        lineage_id: str,
        actor: str,
        deleted_at: str,
        expected_folder: Path,
    ) -> lineage_resident_operations.LineageDeletionToken:
        return lineage_resident_operations.prepare_lineage_deletion(
            lineage_id, actor, deleted_at, expected_folder,
        )

    @staticmethod
    def lineage_deletion_effect(
        token: lineage_resident_operations.LineageDeletionToken,
    ) -> dict[str, Any]:
        return lineage_resident_operations.lineage_deletion_effect(token)

    @staticmethod
    def commit_lineage_deletion(token: lineage_resident_operations.LineageDeletionToken) -> None:
        lineage_resident_operations.commit_lineage_deletion(token)

    @staticmethod
    def project_lineage_deletion(step: dict[str, Any]) -> None:
        lineage_resident_operations.project_lineage_deletion(step)

    @staticmethod
    def lineage_access_projection(lineage_id: str) -> dict[str, Any]:
        return lineage_state.lineage_access_projection(lineage_id)

    @staticmethod
    def commit_resident_title_projection(resident_id: str, title: str, actor: str) -> dict[str, Any]:
        return lineage_resident_nodes.commit_resident_title_projection(resident_id, title, actor)

    @staticmethod
    def initialize_resident_lineage(record: dict[str, Any], actor: str) -> dict[str, Any]:
        return lineage_lifecycle.initialize_resident_lineage(record, actor)

    @staticmethod
    def add_registered_resident_node(record: dict[str, Any], actor: str, *, node_options: dict[str, Any] | None=None) -> dict[str, Any] | None:
        return lineage_resident_nodes.add_registered_resident_node(record, actor, node_options=node_options)

    @staticmethod
    def move_resident_membership(
        source_lineage_id: str, record: dict[str, Any], actor: str, *, allow_empty_source: bool = False,
        publish_identity: Callable[[], None],
    ) -> None:
        lineage_moves.move_resident_membership(
            source_lineage_id, record, actor, allow_empty_source=allow_empty_source,
            publish_identity=publish_identity,
        )

    @staticmethod
    def finalize_deleted_resident_detach(lineage_id: str) -> None:
        lineage_resident_operations.finalize_deleted_resident_detach(lineage_id)

    @staticmethod
    def invalidate_lineage_read_cache(lineage_id: str) -> None:
        return lineage_state.invalidate_lineage_read_cache(lineage_id)

    @staticmethod
    def actor_lineage_access_records(actor: str, lineage_ids: list[str] | None=None) -> list[dict[str, Any]]:
        return lineage_reads.actor_lineage_access_records(actor, lineage_ids)
