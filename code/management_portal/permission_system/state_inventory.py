"""Durable state and distribution policies owned by this domain."""
from management_common.state.registry import Table


PERMISSION_TABLES = (
    Table("permission.schemes", "business", "keep"),
    Table("permission.published_builtins", "business", "keep"),
    Table("permission.scheme_entries", "business", "keep"),
    Table("permission.scheme_instances", "business", "keep"),
    Table("permission.scheme_nodes", "business", "keep"),
    Table("permission.scheme_objects", "business", "keep"),
    Table("permission.user_authorizations", "business", "clear"),
    Table("permission.scheme_sources", "business", "clear"),
    Table("permission.prepared_task_credentials", "runtime", "clear"),
    Table("permission.state", "runtime", "clear"),
)

IDENTITY_TABLES = (
    Table("portal_identity.user_accounts", "business", "clear"),
    Table("portal_identity.passkey_credentials", "business", "clear"),
    Table("portal_identity.passkey_users", "business", "clear"),
    Table("portal_identity.passwords", "business", "clear"),
    Table("portal_identity.two_factor_users", "business", "clear"),
    Table("portal_identity.user_invitations", "business", "clear"),
    Table("portal_identity.account_revision", "runtime", "clear"),
    Table("portal_identity.agent_tokens", "runtime", "clear"),
    Table("portal_identity.login_attempts", "runtime", "clear"),
    Table("portal_identity.password_reset_tokens", "runtime", "clear"),
    Table("portal_identity.user_access_tokens", "runtime", "clear"),
    Table("portal_identity.access_audit", "history", "clear"),
)
