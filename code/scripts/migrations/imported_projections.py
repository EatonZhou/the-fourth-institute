"""Upgrade derived facts on a frozen imported database before opening the instance."""
import psycopg
from psycopg.rows import dict_row

from management_common.postgres.database import PostgresDatabase
from scripts.migrations import compact_snapshot_payloads, conversation_settings, project_chat_facts, repair_mailbox_inputs


def install(dsn):
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        relations = connection.execute("""
            SELECT to_regclass('agent.payloads') IS NOT NULL AS payloads,
                   to_regclass('agent.chat_message_positions') IS NOT NULL AS chat,
                   to_regclass('society.conversation_input_states') IS NOT NULL AS inputs,
                   to_regclass('society.conversation_states') IS NOT NULL AS conversations
        """).fetchone()
        if relations["inputs"]:
            old = connection.execute("""
                SELECT NOT EXISTS (SELECT FROM pg_attribute WHERE
                    attrelid='society.conversation_input_states'::regclass
                    AND attname='group_id' AND NOT attisdropped) AS needs_membership
            """).fetchone()
            repair_mailbox_inputs.install_group_schema(connection)
            if old["needs_membership"]:
                with connection.cursor() as cursor:
                    repair_mailbox_inputs.bind_groups(cursor, connection.execute(repair_mailbox_inputs.GROUPS))
        if relations["conversations"]:
            connection.execute("SET LOCAL search_path TO society")
            conversation_settings.migrate(connection, apply=True)

    if relations["payloads"] or relations["chat"]:
        database = PostgresDatabase(dsn, schema="agent", max_size=1)
        try:
            with database.transaction() as connection:
                if relations["payloads"]:
                    compact_snapshot_payloads.install(connection)
                if relations["chat"]:
                    project_chat_facts.install(connection)
            if relations["chat"]:
                project_chat_facts.backfill(database)
        finally:
            database.close()
