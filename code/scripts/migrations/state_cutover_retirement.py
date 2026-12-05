"""Archive routing reuses Society's existing application_targets table.

Provision the Resident and bind the target through the application configuration
owner after services start. The daily-copy reader and project scaffolder need no DDL.
"""


def verify(conn):
    # Check the interface without depending on live row contents. New installations
    # and the pre-provisioning phase legitimately have no target row.
    conn.execute("SELECT application, resident_id, revision FROM society.application_targets LIMIT 0")


def migrate(conn):
    verify(conn)
