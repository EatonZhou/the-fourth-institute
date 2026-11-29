"""Supported offline installation upgrades keep configuration facts and reject broken DDL.

:module: operations.deployment
"""
import pytest
from scripts.migrate_family_chat_controls import _install_reporting_column
from tests.cases.resident_execution_test_support import resident_record  # noqa: F401

@pytest.fixture
def reporting_upgrade_database(resident_record):
    from uuid import uuid4
    from psycopg import sql
    from management_common.portal_database import portal_database
    database = portal_database(schema="reporting_probe_" + uuid4().hex[:8])
    database.write(lambda c: c.execute(
        "CREATE TABLE resident_execution_configuration (resident_id TEXT PRIMARY KEY, "
        "execution_settings_json JSONB, harness_config_json TEXT); "
        "INSERT INTO resident_execution_configuration VALUES ('resident_probe', '{\"model\":\"keep\"}', '{}')"))
    try:
        yield database
    finally:
        database.write(lambda c: c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(database.schema))))
        database.close()


def test_reporting_upgrade_existing_text_issues_no_ddl(reporting_upgrade_database):
    from tests.cases.database_test_support import QueryGuard
    database = reporting_upgrade_database
    database.write(_install_reporting_column)
    policy = '{"initiative":"high","quality":"high"}'
    database.write(lambda c: c.execute("UPDATE resident_execution_configuration SET reporting_json=%s", (policy,)))
    with database.transaction() as c:
        result = _install_reporting_column(QueryGuard(c, forbidden=("alter table",)))
        assert result["changed"] is False and result["schema"] == ""
        assert c.execute("SELECT reporting_json FROM resident_execution_configuration").fetchone()["reporting_json"] == policy


@pytest.mark.parametrize("damage", ["missing_table", "view", "missing_field", "wrong_field_type", "wrong_reporting_type", "not_nullable"])
def test_reporting_upgrade_rejects_real_structure_errors(reporting_upgrade_database, damage):
    database = reporting_upgrade_database
    commands = {
        "missing_table":"DROP TABLE resident_execution_configuration",
        "view":"ALTER TABLE resident_execution_configuration RENAME TO configuration_source; "
               "CREATE VIEW resident_execution_configuration AS SELECT * FROM configuration_source",
        "missing_field":"ALTER TABLE resident_execution_configuration DROP COLUMN harness_config_json",
        "wrong_field_type":"ALTER TABLE resident_execution_configuration ALTER COLUMN resident_id TYPE INTEGER USING 1",
        "wrong_reporting_type":"ALTER TABLE resident_execution_configuration ADD COLUMN reporting_json INTEGER",
        "not_nullable":"ALTER TABLE resident_execution_configuration ADD COLUMN reporting_json TEXT NOT NULL DEFAULT '{}'",
    }
    database.write(lambda c: c.execute(commands[damage]))
    with pytest.raises(ValueError, match="configuration|Reporting column"):
        database.write(_install_reporting_column)


def test_reporting_upgrade_accepts_fresh_owner_jsonb_without_ddl(reporting_upgrade_database):
    """新安装的正式对象列和旧库增列入口兼容，不改类型、策略或其他配置"""
    from management_portal.society_service import resident_storage
    from tests.cases.database_test_support import QueryGuard
    database = reporting_upgrade_database
    with database.transaction() as c:
        c.execute("DROP TABLE resident_execution_configuration")
        c.execute("CREATE TABLE residents (resident_id TEXT PRIMARY KEY)")
        resident_storage.create_table(c, "resident_execution_configuration", resident_storage.CONFIGURATION_FIELDS)
        c.execute("INSERT INTO residents VALUES ('resident_probe')")
        c.execute("INSERT INTO resident_execution_configuration (resident_id,reporting_json) "
                  "VALUES ('resident_probe','{\"initiative\":\"high\",\"quality\":\"high\"}')")
        before = dict(c.execute("SELECT * FROM resident_execution_configuration").fetchone())
        assert _install_reporting_column(QueryGuard(c, forbidden=("alter table",)))["changed"] is False
        assert dict(c.execute("SELECT * FROM resident_execution_configuration").fetchone()) == before


@pytest.mark.parametrize("label", [None, "", "descriptive-only"])
def test_offline_reporting_upgrade_ignores_format_label(reporting_upgrade_database, label):
    database = reporting_upgrade_database
    if label is not None:
        database.write(lambda c: c.execute("CREATE TABLE lineage_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"))
        database.write(lambda c: c.execute("INSERT INTO lineage_meta VALUES ('schema', %s)", (label,)))
    result = database.write(_install_reporting_column)
    assert result['changed'] is True and result['schema'] == (label or '')
    with database.read() as c:
        row = c.execute("SELECT * FROM resident_execution_configuration").fetchone()
        assert row['execution_settings_json'] == {'model': 'keep'}
        assert row['harness_config_json'] == '{}' and row['reporting_json'] is None
        if label is not None:
            assert c.execute("SELECT value FROM lineage_meta WHERE key='schema'").fetchone()['value'] == label
