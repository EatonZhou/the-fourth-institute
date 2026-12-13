"""One transaction boundary per Society database identity, independent of repositories."""
from management_common.portal.database import portal_database


_databases = {}


def society_database():
    database = portal_database(schema="society")
    return _databases.setdefault(database.identity, database)
