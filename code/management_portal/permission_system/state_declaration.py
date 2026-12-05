"""Identity, permission and receipt owner declarations for the shared state audit."""
from management_common.state.registry import DerivedRows, Notification, ObjectKind, StateDeclaration, Stream, StreamSource, Table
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
    streams=(Stream("paper-access", "scheme_id", "grant path"),),
    stream_sources=(
        StreamSource("paper-access", "permission.scheme_entries", "paper_access_grant_write",
                     "INSERT OR DELETE", "track_paper_access_grant"),
        StreamSource("paper-access", "permission.scheme_entries", "paper_access_grant_update",
                     "UPDATE", "track_paper_access_grant",
                     '(OLD.effect, OLD.p_node, OLD.a_node, OLD.r_node, OLD.disabled, OLD.expires_at) IS DISTINCT FROM (NEW.effect, NEW.p_node, NEW.a_node, NEW.r_node, NEW.disabled, NEW.expires_at)'),
        StreamSource("paper-access", "permission.scheme_nodes", "paper_access_path_insert",
                     "INSERT", "track_paper_access_path",
                     "NEW.tree = 'R' AND NEW.kind = 'paper'"),
        StreamSource("paper-access", "permission.scheme_nodes", "paper_access_path_delete",
                     "DELETE", "track_paper_access_path",
                     "OLD.tree = 'R' AND OLD.kind = 'paper'"),
        StreamSource("paper-access", "permission.scheme_nodes", "paper_access_path_update",
                     "UPDATE", "track_paper_access_path",
                     "NEW.tree = 'R' AND (NEW.kind = 'paper' OR OLD.kind = 'paper') AND (OLD.path, OLD.kind) IS DISTINCT FROM (NEW.path, NEW.kind)"),
    ),
    notifications=(Notification("permission.state", "permission", maintained_by="permission_state_changed"),),
)
IDENTITY = StateDeclaration(
    "identity",
    tables=IDENTITY_TABLES,
    objects=(ObjectKind("user", "portal_identity.user_accounts",
                        explicit_delete=tuple(f"portal_identity.{table}" for table in (
                            "passwords", "two_factor_users", "passkey_users", "password_reset_tokens",
                            "user_access_tokens", "user_invitations")),
                        derived=(DerivedRows("portal_identity.passkey_credentials", "username"),
                                 DerivedRows("portal_ui.conversation_states", "actor"))),),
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
