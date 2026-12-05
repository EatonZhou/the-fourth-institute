"""Transfer outstanding release saves to client-owned configuration IDs."""
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def migrate(conn):
    with conn.cursor(row_factory=dict_row) as cursor:
        if not cursor.execute("SELECT to_regclass('distribution.config_requests') AS t").fetchone()['t']:
            return
        cursor.execute("""CREATE TABLE IF NOT EXISTS distribution.page_preferences(
            actor TEXT PRIMARY KEY, value JSONB NOT NULL)""")
        # Native workbench migration has moved the unique entry onto apps.
        # Only recover the published development panel and preserve newer edits.
        if cursor.execute("SELECT to_regclass('workbenches.preferences') AS t").fetchone()['t']:
            cursor.execute("""
                INSERT INTO distribution.page_preferences(actor,value)
                SELECT p.actor,p.data #> '{panels,packaging}'
                FROM workbenches.preferences p JOIN workbenches.apps a ON a.id=p.app_id
                WHERE a.native_entrypoint='development' AND a.published IS NOT NULL
                  AND jsonb_typeof(p.data #> '{panels,packaging}')='object'
                ON CONFLICT(actor) DO NOTHING
            """)
        rows = cursor.execute("""
            SELECT p.actor,p.value,receipt.response FROM distribution.page_preferences p
            LEFT JOIN distribution.config_requests receipt ON receipt.actor=p.actor
              AND receipt.request_key=p.value #>> '{release_ui,pending_config,payload,request_key}'
            WHERE jsonb_typeof(p.value #> '{release_ui,pending_config,payload}')='object'
            FOR UPDATE OF p
        """).fetchall()
        for row in rows:
            ui = row['value']['release_ui']
            pending = ui['pending_config']['payload']
            receipt = row['response']
            if receipt is not None:
                ui['config'] = {'config_id': receipt['config_id'], 'name': receipt['name']}
                ui['pending_config'] = None
            else:
                if not pending.get('config_id'):
                    pending['config_id'] = uuid4().hex
            cursor.execute("UPDATE distribution.page_preferences SET value=%s WHERE actor=%s",
                           (Jsonb(row['value']), row['actor']))
        cursor.execute('DROP TABLE distribution.config_requests RESTRICT')


def verify(conn):
    with conn.cursor(row_factory=dict_row) as cursor:
        if cursor.execute("SELECT to_regclass('distribution.config_requests') AS t").fetchone()['t']:
            raise ValueError("Distribution configuration request table still present")
        if not cursor.execute("SELECT to_regclass('distribution.page_preferences') AS t").fetchone()['t']:
            return
        if cursor.execute("""
            SELECT 1 FROM distribution.page_preferences
            WHERE jsonb_typeof(value #> '{release_ui,pending_config,payload}')='object'
              AND coalesce(value #>> '{release_ui,pending_config,payload,config_id}','')=''
            LIMIT 1
        """).fetchone():
            raise ValueError("Pending release save is missing its configuration ID")
