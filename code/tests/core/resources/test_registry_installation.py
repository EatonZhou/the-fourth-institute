"""Registry installation exposes the current resource collections."""
import psycopg
from management_common.portal.database import _database_schema, portal_database_url
from management_portal.resources.registry_store import get_registry_store


def test_installed_registry_view_and_job_owner_retirement():
    get_registry_store().install()
    schema = _database_schema("resource_registry")
    with psycopg.connect(portal_database_url()) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (schema + ".explanation_media_jobs",)).fetchone() == (None,)
        view = conn.execute("SELECT pg_get_viewdef(%s::regclass)", (schema + ".current_resource_documents",)).fetchone()[0]
        assert "explanation_media_jobs" not in view
