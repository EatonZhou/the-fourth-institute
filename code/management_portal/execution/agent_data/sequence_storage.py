"""Frozen Fork ranges refer directly to physical blocks, including for nested Forks.

The writable tail of each Sequence owns its block. Appends only extend it. Before
editing a shared block we copy the *edited trace* into a new private block; other
traces retain exactly the references and ordinal boundaries they selected.
"""
from __future__ import annotations

from typing import Any


PUBLIC_MEMBERS_VIEW = """
-- Resolve the external Segment ID within each branch. Joining it above the
-- UNION makes PostgreSQL enumerate every logical member for a reverse lookup.
CREATE OR REPLACE VIEW sequence_segments AS
    SELECT s.sequence_id, m.ordinal, g.segment_id
    FROM segments g JOIN sequence_members m USING(segment_key)
    JOIN sequences s ON s.tail_key=m.block_key
    UNION ALL
    SELECT s.sequence_id, p.first_ordinal+(m.ordinal-p.block_first), g.segment_id
    FROM segments g JOIN sequence_members m USING(segment_key)
    JOIN sequence_prefixes p ON p.block_key=m.block_key
        AND m.ordinal >= p.block_first AND m.ordinal < p.block_first+p.member_count
    JOIN sequences s USING(sequence_key);
"""

BLOCK_FUNCTIONS = """
CREATE OR REPLACE FUNCTION lock_sequence_blocks(blocks bigint[]) RETURNS void LANGUAGE plpgsql AS $body$
DECLARE candidate bigint;
BEGIN
    FOR candidate IN SELECT DISTINCT k FROM unnest(blocks) AS k ORDER BY k LOOP
        PERFORM pg_advisory_xact_lock(hashtextextended(current_schema() || ':sequence-block:' || candidate, 0));
    END LOOP;
END $body$;

CREATE OR REPLACE FUNCTION delete_sequence_blocks() RETURNS trigger LANGUAGE plpgsql AS $body$
DECLARE
    candidates bigint[];
BEGIN
    SELECT ARRAY(SELECT block_key FROM sequence_prefixes WHERE sequence_key=OLD.sequence_key
                 UNION SELECT OLD.tail_key) INTO candidates;
    PERFORM lock_sequence_blocks(candidates);
    DELETE FROM sequence_prefixes WHERE sequence_key=OLD.sequence_key;
    -- In an AFTER trigger the deleted tail no longer claims its physical block.
    PERFORM discard_unreferenced_members(candidates);
    RETURN OLD;
END $body$;

CREATE OR REPLACE FUNCTION writable_sequence_block(trace text) RETURNS bigint LANGUAGE plpgsql AS $body$
DECLARE
    owner sequences%ROWTYPE;
    old_blocks bigint[];
    dest bigint;
BEGIN
    SELECT * INTO STRICT owner FROM sequences WHERE sequence_id=trace FOR UPDATE;
    SELECT ARRAY(SELECT block_key FROM sequence_prefixes WHERE sequence_key=owner.sequence_key
                 UNION SELECT owner.tail_key) INTO old_blocks;
    PERFORM lock_sequence_blocks(old_blocks);
    IF NOT EXISTS (SELECT FROM sequence_prefixes WHERE sequence_key=owner.sequence_key)
       AND NOT EXISTS (SELECT FROM sequence_prefixes WHERE block_key=owner.tail_key) THEN
        RETURN owner.tail_key;
    END IF;
    dest := nextval('sequence_block_ids');
    INSERT INTO sequence_members
        SELECT dest, ordinal, segment_key FROM sequence_member_keys WHERE sequence_key=owner.sequence_key;
    UPDATE sequences SET tail_key=dest WHERE sequence_key=owner.sequence_key;
    DELETE FROM sequence_prefixes WHERE sequence_key=owner.sequence_key;
    PERFORM discard_unreferenced_members(old_blocks);
    RETURN dest;
END $body$;
"""

DDL = """
CREATE TABLE sequence_members (
    block_key bigint NOT NULL,
    ordinal bigint NOT NULL CHECK (ordinal > 0),
    segment_key bigint NOT NULL REFERENCES segments(segment_key),
    PRIMARY KEY (block_key, ordinal),
    UNIQUE (segment_key, block_key)
);

CREATE TABLE sequence_prefixes (
    sequence_key bigint NOT NULL REFERENCES sequences(sequence_key) DEFERRABLE INITIALLY DEFERRED,
    first_ordinal bigint NOT NULL CHECK (first_ordinal > 0),
    block_key bigint NOT NULL,
    block_first bigint NOT NULL CHECK (block_first > 0),
    member_count bigint NOT NULL CHECK (member_count > 0),
    PRIMARY KEY (sequence_key, first_ordinal)
);
CREATE INDEX sequence_prefix_block_idx ON sequence_prefixes(block_key);

CREATE VIEW sequence_member_keys AS
    SELECT s.sequence_key, m.ordinal, m.segment_key, m.block_key, m.ordinal AS block_ordinal
    FROM sequences s JOIN sequence_members m ON m.block_key=s.tail_key
    UNION ALL
    SELECT p.sequence_key, p.first_ordinal + (m.ordinal-p.block_first), m.segment_key,
           m.block_key, m.ordinal
    FROM sequence_prefixes p JOIN sequence_members m ON m.block_key=p.block_key
        AND m.ordinal >= p.block_first AND m.ordinal < p.block_first + p.member_count;

""" + PUBLIC_MEMBERS_VIEW + """

CREATE FUNCTION discard_unreferenced_members(candidates bigint[]) RETURNS void LANGUAGE sql AS $body$
    DELETE FROM sequence_members m WHERE m.block_key=ANY(candidates)
      AND NOT EXISTS (SELECT FROM sequences s WHERE s.tail_key=m.block_key)
      AND NOT EXISTS (SELECT FROM sequence_prefixes p WHERE p.block_key=m.block_key
                      AND m.ordinal >= p.block_first AND m.ordinal < p.block_first+p.member_count);
$body$;

""" + BLOCK_FUNCTIONS + """
CREATE TRIGGER clean_sequence_blocks AFTER DELETE ON sequences
FOR EACH ROW EXECUTE FUNCTION delete_sequence_blocks();

CREATE FUNCTION edit_sequence_member() RETURNS trigger LANGUAGE plpgsql AS $body$
DECLARE
    dest bigint;
BEGIN
    IF TG_OP='UPDATE' AND NEW.sequence_id <> OLD.sequence_id THEN
        RAISE EXCEPTION 'Cross-sequence moves require an explicit remove and append';
    END IF;
    dest := writable_sequence_block(CASE WHEN TG_OP='DELETE' THEN OLD.sequence_id ELSE NEW.sequence_id END);
    IF TG_OP='DELETE' THEN
        DELETE FROM sequence_members WHERE block_key=dest AND ordinal=OLD.ordinal;
        RETURN OLD;
    ELSIF TG_OP='UPDATE' THEN
        UPDATE sequence_members SET ordinal=NEW.ordinal,
            segment_key=(SELECT segment_key FROM segments WHERE segment_id=NEW.segment_id)
            WHERE block_key=dest AND ordinal=OLD.ordinal;
    ELSE
        INSERT INTO sequence_members VALUES
            (dest,NEW.ordinal,(SELECT segment_key FROM segments WHERE segment_id=NEW.segment_id));
    END IF;
    RETURN NEW;
END $body$;
CREATE TRIGGER edit_sequence_member INSTEAD OF INSERT OR UPDATE OR DELETE ON sequence_segments
FOR EACH ROW EXECUTE FUNCTION edit_sequence_member();
"""


def member_positions_sql(segment_key: str) -> str:
    """Logical positions for one physical Segment key (a trusted SQL expression).

    Resolve the indexed physical occurrences before looking up tail owners and
    frozen prefix ranges. Callers can restrict the resulting sequence_id.
    """
    return f"""(
        WITH physical AS MATERIALIZED (
            SELECT block_key, ordinal FROM sequence_members WHERE segment_key={segment_key}
        )
        SELECT s.sequence_id, m.ordinal FROM physical m JOIN sequences s ON s.tail_key=m.block_key
        UNION ALL
        SELECT s.sequence_id, p.first_ordinal+(m.ordinal-p.block_first) AS ordinal
        FROM physical m JOIN sequence_prefixes p ON p.block_key=m.block_key
          AND m.ordinal >= p.block_first AND m.ordinal < p.block_first+p.member_count
        JOIN sequences s USING(sequence_key)
    )"""


def fork_ranges(connection: Any, source: str, target: str, selection: list[str]) -> None:
    """Share the actual frozen selection including across a nested Fork.

    Selected Segments may already be detached from the source, have gaps from
    positioned notices, or come from a non-prefix selection. Unmatched members
    are local. A nested Fork resolves to the original physical block directly.
    """
    # The caller holds both Sequence rows. Their physical ranges cannot
    # move while we serialize publication against last-reference GC.
    connection.execute("""SELECT lock_sequence_blocks(ARRAY(
        SELECT tail_key FROM sequences WHERE sequence_id=ANY(%s)
        UNION SELECT p.block_key FROM sequence_prefixes p JOIN sequences s USING(sequence_key)
        WHERE s.sequence_id=%s))""", ([source, target], source))
    connection.execute(
        """WITH parent AS (SELECT sequence_key FROM sequences WHERE sequence_id=%s),
           child AS (SELECT sequence_key,tail_key FROM sequences WHERE sequence_id=%s),
           selected AS MATERIALIZED (
               SELECT i.ordinal, g.segment_key FROM unnest(%s::text[]) WITH ORDINALITY i(id,ordinal)
               LEFT JOIN segments g ON g.segment_id=i.id
           ),
           matched AS MATERIALIZED (
               SELECT i.ordinal, p.block_key, p.block_ordinal,
                   i.ordinal-row_number() OVER (PARTITION BY p.block_key, i.ordinal-p.block_ordinal
                                               ORDER BY i.ordinal) AS run
               FROM selected i JOIN sequence_member_keys p USING(segment_key)
               JOIN parent ON parent.sequence_key=p.sequence_key
           ), shared AS (
               INSERT INTO sequence_prefixes
               SELECT child.sequence_key, min(i.ordinal), i.block_key,min(i.block_ordinal),count(*)
               FROM matched i CROSS JOIN child
               GROUP BY child.sequence_key,i.block_key,i.run,i.ordinal-i.block_ordinal
           )
           INSERT INTO sequence_members
           SELECT child.tail_key,i.ordinal,i.segment_key FROM child, selected i
           WHERE NOT EXISTS (SELECT FROM matched p WHERE p.ordinal=i.ordinal)""",
        (source, target, selection),
    )


def page_sql(*, newest_first: bool) -> str:
    """Index-bounded slices of each physical block before joining the Segment rows.

    Parameters are the trace ID, inclusive lower and exclusive upper ordinal
    (NULL for unbounded), and enough rows for the requested offset + limit.
    """
    order = 'DESC' if newest_first else 'ASC'
    return f"""
        WITH trace AS (SELECT sequence_key,tail_key FROM sequences WHERE sequence_id=%s),
        bounds AS NOT MATERIALIZED (SELECT %s::bigint AS lo, %s::bigint AS hi, %s::bigint AS page_size),
        -- A frozen range has no holes. After clipping to the cursor, each
        -- matching range supplies at least one row. A page of N cannot need
        -- more than the first N matching ranges in the requested direction.
        ranges AS (
            SELECT p.* FROM sequence_prefixes p CROSS JOIN bounds b
            WHERE p.sequence_key=(SELECT sequence_key FROM trace)
              AND p.first_ordinal >= coalesce((
                  SELECT max(first_ordinal) FROM sequence_prefixes
                  WHERE sequence_key=(SELECT sequence_key FROM trace) AND first_ordinal<=b.lo
              ),1)
              AND p.first_ordinal<=coalesce(b.hi-1,9223372036854775807)
              AND p.first_ordinal+p.member_count>coalesce(b.lo,0)
            ORDER BY p.first_ordinal {order} LIMIT (SELECT page_size FROM bounds)
        ),
        spans AS (
            SELECT tail_key AS block_key, 1::bigint AS start, 0::bigint AS delta, NULL::bigint AS stop
            FROM trace
            UNION ALL
            SELECT p.block_key,p.block_first,p.first_ordinal-p.block_first,p.block_first+p.member_count
            FROM ranges p
        )
        SELECT m.ordinal+s.delta AS ordinal, m.segment_key FROM spans s CROSS JOIN bounds b
        CROSS JOIN LATERAL (
            SELECT row.ordinal,row.segment_key FROM sequence_members row
            WHERE row.block_key=s.block_key AND row.ordinal>=greatest(s.start,b.lo-s.delta)
              AND row.ordinal<=least(coalesce(s.stop-1,9223372036854775807),
                                    coalesce(b.hi-1-s.delta,9223372036854775807))
            ORDER BY row.ordinal {order} LIMIT b.page_size
        ) m
        ORDER BY 1 {order} LIMIT (SELECT page_size FROM bounds)
    """
