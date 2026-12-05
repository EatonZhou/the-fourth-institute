"""Physical directory artifact storage owned by the directory lifecycle."""
from ..portal.database import _database_schema


def physical_table(connection):
    return f'"{_database_schema("directory_lifecycle")}".artifacts'


def install_layout(connection, ddl):
    table = physical_table(connection)
    connection.executescript(ddl.replace("CREATE TABLE IF NOT EXISTS artifacts",
                                         f"CREATE TABLE IF NOT EXISTS {table}"))
