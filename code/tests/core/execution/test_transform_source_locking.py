"""Transitive message projections merge committed edges written by different sessions."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import psycopg

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.execution.chat.transform_index import TRIGGER
from tests.support.feature_storage_installation_support import database_environment


def test_adjacent_transform_edges_share_the_projection_and_disjoint_edges_proceed(database_environment):
    schema = _database_schema("transform_test")
    url = portal_database_url()
    with psycopg.connect(url, autocommit=True) as setup:
        setup.execute(f'CREATE SCHEMA "{schema}"')
        setup.execute(f'SET search_path TO "{schema}"')
        setup.execute("""CREATE TABLE segments(segment_key bigint PRIMARY KEY, metadata_json jsonb);
            CREATE TABLE segment_relations(source_segment_key bigint,target_segment_key bigint,operation_type text);
            CREATE TABLE chat_transform_sources(message_id text,target_segment_key bigint,PRIMARY KEY(message_id,target_segment_key));
            INSERT INTO segments SELECT id,CASE WHEN id=1 THEN '{"message":{"message_id":"first"}}'::jsonb
                ELSE '{}'::jsonb END FROM generate_series(1,6) id""")
        setup.execute(TRIGGER)
        setup.execute("INSERT INTO segment_relations VALUES (2,3,'message.group')")
        started = Event()

        def insert(a, b):
            with psycopg.connect(url) as conn:
                conn.execute(f'SET LOCAL search_path TO "{schema}"')
                conn.execute("SET LOCAL statement_timeout='5s'")
                started.set()
                conn.execute("INSERT INTO segment_relations VALUES (%s,%s,'message.group')", (a, b))

        with ThreadPoolExecutor(2) as pool:
            with setup.transaction():
                setup.execute("INSERT INTO segment_relations VALUES (1,2,'message.group')")
                adjacent = pool.submit(insert, 3, 4)
                assert started.wait(2)
                pool.submit(insert, 5, 6).result(timeout=3)
                assert not adjacent.done()
            adjacent.result(timeout=4)
        assert setup.execute("SELECT target_segment_key FROM chat_transform_sources WHERE message_id='first' "
                             "ORDER BY target_segment_key").fetchall() == [(2,), (3,), (4,)]
