"""Populate the Resident-owned policy in the isolated scheduler test database."""
import pytest
from psycopg.types.json import Jsonb

from management_common.portal.database import portal_database
from management_portal.execution.accounts.quota import normalize_quota_override
from management_portal.resources.workspace.store import get_workspace_store


@pytest.fixture
def put_quota_policy(tmp_path):
    def put(value):
        policy = normalize_quota_override(value)
        binding = policy["binding_id"]
        if binding.startswith("resident:"):
            resident = binding.removeprefix("resident:")
            column = "quota_reserve_override_json"
        else:
            resident = "resident_000000000062"
            column = "credits_preparation_policy"
        with portal_database(schema="society").connect() as connection:
            if connection.execute(f"UPDATE residents SET {column}=%s WHERE resident_id=%s",
                                  (Jsonb(policy), resident)).rowcount:
                return
            workspace = "workspace_" + resident.removeprefix("resident_")
            get_workspace_store().ensure(workspace, str(tmp_path / workspace), owner_id=resident)
            connection.execute(f"INSERT INTO residents(resident_id, owned_workspace_id, {column}) VALUES(%s,%s,%s)",
                               (resident, workspace, Jsonb(policy)))
    return put
