"""Shared test fixtures for lineage member projection."""

from __future__ import annotations
from management_portal.society_service import lineage_lifecycle, lineage_resident_nodes, resident_domain
from tests.cases.resident_creation_test_support import _new_session_payload


def _family():
    lineage = lineage_lifecycle.create_lineage({"title": "Complete membership view"}, "sample_admin")
    root = lineage_resident_nodes.create_lineage_resident(lineage["lineage_id"], _new_session_payload("Root"), "sample_admin")["resident"]
    fork = resident_domain.create_resident_full_context_fork(root["resident_id"], "sample_admin", defer_backend_start=True)
    return lineage["lineage_id"], root["resident_id"], fork["resident_id"]
