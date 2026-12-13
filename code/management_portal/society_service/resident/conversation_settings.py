"""Read conversation settings from the Resident that owns them."""
from management_common.location_records import located_record
from .settings_contract import runtime_settings_from_parts


PROJECTION = """SELECT coalesce(c.resident_id,r.resident_id) AS resident_id,
    r.resident_id IS NOT NULL AS live, c.cursor,c.state_json,c.activity_json,r.backend,r.execution_settings_json,r.harness_config_json
    FROM (SELECT resident_id,cursor,state_json,activity_json FROM conversation_states WHERE resident_id=ANY(%s)) c FULL JOIN
    (SELECT resident_id,backend,execution_settings_json,harness_config_json FROM residents WHERE resident_id=ANY(%s)) r
    USING(resident_id)"""


def runtime_settings(row):
    if row is None or not row["backend"]:
        return {}
    return runtime_settings_from_parts(
        located_record(row["execution_settings_json"] or {}), located_record(row["harness_config_json"] or {}),
        backend=row["backend"],
    )
