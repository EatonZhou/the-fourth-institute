"""Identity, permission and receipt owner declarations for the shared state audit."""
from management_common.state.registry import DerivedRows, Notification, ObjectKind, StateDeclaration, Stream, Table
from .state_inventory import IDENTITY_TABLES, PERMISSION_TABLES
from ..hatg.receipt_schema import SERVICE_SCHEMAS

def cleanup_resident_tokens(objects, cause):
    from ..identity.agent_token_auth import get_agent_token_store
    tokens = get_agent_token_store()
    for obj in objects:
        tokens.remove(obj["resource_id"])


WEB_CLEANUP = StateDeclaration(
    "web",
    tasks=("directory-cleanup.web", "deletion-cleanup.web"),
)
PERMISSIONS = StateDeclaration(
    "permission",
    tables=PERMISSION_TABLES,
    streams=(Stream("paper-access", ("permission.scheme_entries", "permission.scheme_nodes"), "scheme_id", "grant path"),),
    notifications=(Notification("permission.state", "permission", maintained_by="permission_state_changed"),),
)
IDENTITY = StateDeclaration(
    "identity",
    tables=IDENTITY_TABLES,
    objects=(ObjectKind("user", "portal_identity.user_accounts",
                        explicit_delete=tuple(f"portal_identity.{table}" for table in (
                            "passwords", "two_factor_users", "passkey_users", "password_reset_tokens",
                            "user_access_tokens", "user_invitations")),
                        derived=(DerivedRows("portal_identity.passkey_credentials", "username"),)),),
    notifications=tuple(Notification(f"portal_identity.{table}", "account", maintained_by=trigger)
                        for table, trigger in (("user_accounts", "account_revision_changed"),
                                               ("passwords", "password_revision_changed"))),
)
RECEIPTS = StateDeclaration(
    "instruction_receipts",
    tables=tuple(Table(f"{schema}.instruction_executions", "history", "clear")
                 for schema in ("instruction_receipts", *SERVICE_SCHEMAS.values())),
)

LIFECYCLE = StateDeclaration(
    "resource_lifecycle",
    tables=tuple(Table(f"resource_lifecycle.{name}", "runtime", "clear")
                 for name in ("scopes", "allocations")),
)
