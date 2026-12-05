"""Generation and accepted message count of each Resident Route."""
COLUMNS = {"wire_delivery_budgets": ("lineage_id", "wire_id", "generation", "sent_count")}


def create_schema(connection):
    connection.execute("""CREATE TABLE wire_delivery_budgets (
        lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        wire_id TEXT NOT NULL, generation BIGINT NOT NULL DEFAULT 0,
        sent_count BIGINT NOT NULL DEFAULT 0 CHECK (sent_count>=0),
        PRIMARY KEY(lineage_id,wire_id))""")
