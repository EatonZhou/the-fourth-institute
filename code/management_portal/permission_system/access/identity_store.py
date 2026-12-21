"""Portal account and authentication facts, each with a fixed SQL contract."""
from __future__ import annotations
from contextlib import contextmanager
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

from functools import lru_cache
from ..versions import VersionReader, invalidate_after_commit

from management_common.domain_database import DomainDatabase
from management_common.database.time import instant, iso_time, epoch_seconds
from management_common.relational_rows import read_rows, sync_rows

TOKEN_FIELDS = {
    "token_lookup": "TEXT NOT NULL", "token_hash": "TEXT",
    "enabled": "BOOLEAN", "managed_by": "TEXT", "caller_id": "TEXT",
    "required_scope": "TEXT", "expires_at": "TIMESTAMPTZ", "lease_path": "TEXT",
}
TOKEN_DDL = "CREATE TABLE IF NOT EXISTS agent_tokens (agent_id TEXT PRIMARY KEY," + ",".join(
    name + " " + kind for name, kind in TOKEN_FIELDS.items()
) + "); CREATE INDEX IF NOT EXISTS agent_tokens_lookup ON agent_tokens(token_lookup);"


# table -> (identity columns, value columns and their SQL types)
TABLES = {
    'user_accounts': (('username',), {'display_name':'TEXT NOT NULL','email':'TEXT NOT NULL','status':'TEXT NOT NULL','session_version':'BIGINT NOT NULL','created_at':'TIMESTAMPTZ NOT NULL','updated_at':'TIMESTAMPTZ NOT NULL','updated_by':'TEXT NOT NULL','category':"TEXT NOT NULL DEFAULT 'member'"}),
    'passwords': (('username',), {'digest':'TEXT NOT NULL'}),
    'user_invitations': (('invitation_id',), {'username':'TEXT NOT NULL','display_name':'TEXT NOT NULL','invited_by':'TEXT NOT NULL','created_at':'TIMESTAMPTZ NOT NULL','expires_at':'TIMESTAMPTZ NOT NULL','status':'TEXT NOT NULL','secret_sha256':'TEXT NOT NULL UNIQUE','accepted_at':'TIMESTAMPTZ','first_admin':'BOOLEAN'}),
    'user_access_tokens': (('credential_id',), {'username':'TEXT NOT NULL','name':'TEXT NOT NULL','secret_sha256':'TEXT NOT NULL UNIQUE','created_at':'TIMESTAMPTZ NOT NULL','expires_at':'TIMESTAMPTZ','status':'TEXT NOT NULL'}),
    'password_reset_tokens': (('digest',), {'username':'TEXT NOT NULL','created_at':'TIMESTAMPTZ NOT NULL','expires_at':'TIMESTAMPTZ NOT NULL'}),
    'login_attempts': (('attempt_key',), {'attempts':'BIGINT NOT NULL','expires_at':'TIMESTAMPTZ NOT NULL'}),
    'passkey_users': (('username',), {'user_handle':'TEXT NOT NULL UNIQUE'}),
    'passkey_credentials': (('credential_id',), {'username':'TEXT NOT NULL REFERENCES passkey_users(username) ON DELETE CASCADE','public_key':'TEXT NOT NULL','sign_count':'BIGINT NOT NULL','name':'TEXT NOT NULL','transports':'TEXT[] NOT NULL','device_type':'TEXT NOT NULL','backed_up':'BOOLEAN NOT NULL','created_at':'TIMESTAMPTZ NOT NULL','last_used_at':'TIMESTAMPTZ'}),
    'two_factor_users': (('username',), {'nonce':'TEXT NOT NULL','ciphertext':'TEXT NOT NULL','enabled_at':'TIMESTAMPTZ NOT NULL','last_counter':'BIGINT NOT NULL','recovery_code_digests':"TEXT[] NOT NULL DEFAULT '{}'"}),
}
DDL = '\n'.join(f'CREATE TABLE IF NOT EXISTS {table} (' + ','.join([*(key+' TEXT NOT NULL' for key in keys), *(key+' '+kind for key,kind in columns.items()), 'PRIMARY KEY('+','.join(keys)+')']) + ');'
                for table,(keys,columns) in TABLES.items()) + """
CREATE TABLE IF NOT EXISTS account_revision (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    revision BIGINT NOT NULL
);
INSERT INTO account_revision VALUES (true,0) ON CONFLICT DO NOTHING;
CREATE OR REPLACE FUNCTION advance_account_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO account_revision VALUES (true,1) ON CONFLICT (singleton)
    DO UPDATE SET revision=account_revision.revision+1;
    PERFORM pg_notify('tfi_changes',TG_TABLE_SCHEMA || ':account:*');
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER account_revision_changed
AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON user_accounts
FOR EACH STATEMENT EXECUTE FUNCTION advance_account_revision();
CREATE OR REPLACE TRIGGER password_revision_changed
AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON passwords
FOR EACH STATEMENT EXECUTE FUNCTION advance_account_revision();
CREATE INDEX IF NOT EXISTS passkey_username_idx ON passkey_credentials(username);
"""
KINDS = {
    'access': ('user_accounts',), 'credentials': ('passwords',),
    'user_enrollment': ('user_invitations','user_access_tokens'), 'password_resets': ('password_reset_tokens',),
    'authentication_attempts': ('login_attempts',), 'passkeys': ('passkey_users','passkey_credentials'),
    'two_factor': ('two_factor_users',),
}


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase('portal_identity', 'accounts', DDL + TOKEN_DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def forget_account_reads():
    """Discard account snapshots when the backing instance is reset or reinstalled."""
    _session_account_at.cache_clear()
    _revision_reader.cache_clear()
    _database.cache_clear()


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def user_status(username: str) -> str | None:
    """Read current account status by primary key, without secrets or a cache."""
    with database().read() as connection:
        row = connection.execute('SELECT status FROM user_accounts WHERE username=%s',
                                 (username,)).fetchone()
    return row['status'] if row is not None else None


def account_record(username: str, *, read_only: bool):
    """Read one installed account. Previews use a separate committed snapshot."""
    db = database()
    with (db.database.readonly_snapshot() if read_only else db.read()) as connection:
        rows = connection.execute(
            "SELECT username, display_name, email, status, session_version, created_at, updated_at, updated_by, category "
            "FROM user_accounts WHERE username=%s", (username,),
        ).fetchall()
    return decode("access", {"user_accounts": rows})


def session_account(username: str):
    """Read just this session's facts, with the same invalidation as account reads."""
    db = database()
    if db.database._current_connection() is not None:
        return _read_session_account(db, username)
    return _session_account_at(db, username, _revision_reader(db).get())


@lru_cache(maxsize=256)
def _session_account_at(db, username, revision):
    return _read_session_account(db, username)


def _read_session_account(db, username):
    with db.read() as connection:
        row = connection.execute(
            """SELECT a.status, a.session_version,
                      CASE WHEN a.username IS NULL THEN EXISTS (
                          SELECT 1 FROM passwords p WHERE p.username = u.name
                          AND p.digest ~ '[^[:space:]]'
                      ) ELSE false END AS has_password
               FROM (SELECT %s::text AS name) u
               LEFT JOIN user_accounts a ON a.username = u.name""",
            (username,),
        ).fetchone()
    return row['status'], row['session_version'], row['has_password']


def lock_active_user(connection, username: str) -> None:
    """Pin an authenticated authorization issuer until the caller's transaction commits.

    Read only the account status, never credentials. Account deletion or disabling
    takes a conflicting row lock, so it cannot commit halfway through issuance.
    """
    from management_common.portal.database import _database_schema

    schema = '"' + _database_schema('portal_identity') + '"'
    row = connection.execute(f"SELECT status FROM {schema}.user_accounts WHERE username=%s FOR SHARE",
                             (username,)).fetchone()
    if row is None or row['status'] != 'active':
        raise PermissionError('授权来源用户已停用或不存在')


TIME_FIELDS = {
    'user_accounts': ('created_at', 'updated_at'),
    'user_invitations': ('created_at', 'expires_at', 'accepted_at'),
    'user_access_tokens': ('created_at', 'expires_at'),
    'password_reset_tokens': ('created_at', 'expires_at'),
    'login_attempts': ('expires_at',),
    'passkey_credentials': ('created_at', 'last_used_at'),
    'two_factor_users': ('enabled_at',),
}


def decode(kind, tables):
    tables = {table: [dict(row) for row in rows] for table, rows in tables.items()}
    for table, rows in tables.items():
        for row in rows:
            for field in TIME_FIELDS.get(table, ()):
                if table == 'user_accounts':
                    row[field] = iso_time(row[field])
                elif table == 'passkey_credentials' and field == 'last_used_at' and row[field] is None:
                    row[field] = 0
                else:
                    row[field] = epoch_seconds(row[field])
    def mapping(table, key, *, remove=False, nullable=()):
        result = {}
        for row in tables[table]:
            value = {k:v for k,v in row.items() if (v is not None or k in nullable) and (not remove or k != key)}
            result[row[key]] = value
        return result
    if kind == 'access':
        users = mapping('user_accounts','username')
        return {'schema':'tfi.portal-access','users':users,'updated_at':max((v['updated_at'] for v in users.values()), default='')}
    if kind == 'credentials':
        return {r['username']:r['digest'] for r in tables['passwords']}
    if kind == 'user_enrollment':
        return {'invitations':mapping('user_invitations','invitation_id'), 'tokens':mapping('user_access_tokens','credential_id',nullable=('expires_at',))}
    if kind == 'password_resets':
        return {'schema':'tfi.portal-password-resets','tokens':mapping('password_reset_tokens','digest',remove=True)}
    if kind == 'authentication_attempts':
        return mapping('login_attempts','attempt_key',remove=True)
    if kind == 'passkeys':
        users = {r['username']:{'user_handle':r['user_handle'],'credentials':[]} for r in tables['passkey_users']}
        for row in sorted(tables['passkey_credentials'], key=lambda r:(r['created_at'],r['credential_id'])):
            users[row['username']]['credentials'].append({k:v for k,v in row.items() if k!='username'})
        return {'schema':'tfi.portal-passkeys','users':users}
    if kind == 'two_factor':
        users = {r['username']:{'secret':{'nonce':r['nonce'],'ciphertext':r['ciphertext']},'enabled_at':r['enabled_at'],'last_counter':r['last_counter'],'recovery_code_digests':list(r['recovery_code_digests'])} for r in tables['two_factor_users']}
        return {'schema':'tfi.portal-two-factor','users':users}
    raise ValueError('Unknown identity collection')


def encode(kind, value):
    tables = _encode_content(kind, value)
    for table, rows in tables.items():
        tables[table] = [dict(row) for row in rows]
        for row in tables[table]:
            for field in TIME_FIELDS.get(table, ()):
                if field not in row:
                    continue
                value = row[field]
                if table == 'passkey_credentials' and field == 'last_used_at' and value == 0:
                    value = None
                row[field] = instant(value)
    return tables


def _encode_content(kind, value):
    if kind == 'access':
        return {'user_accounts':list(value['users'].values())}
    if kind == 'credentials':
        return {'passwords':[{'username':k,'digest':v} for k,v in value.items()]}
    if kind == 'user_enrollment':
        return {'user_invitations':list(value['invitations'].values()), 'user_access_tokens':list(value['tokens'].values())}
    if kind == 'password_resets':
        return {'password_reset_tokens':[{'digest':k,**v} for k,v in value['tokens'].items()]}
    if kind == 'authentication_attempts':
        return {'login_attempts':[{'attempt_key':k,**v} for k,v in value.items()]}
    if kind == 'passkeys':
        return {'passkey_users':[{'username':k,'user_handle':v['user_handle']} for k,v in value['users'].items()],
                'passkey_credentials':[{'username':k,**c} for k,v in value['users'].items() for c in v['credentials']]}
    if kind == 'two_factor':
        return {'two_factor_users': [
            {'username': key, **user['secret'], 'enabled_at': user['enabled_at'],
             'last_counter': user['last_counter'], 'recovery_code_digests': user['recovery_code_digests']}
            for key, user in value['users'].items()
        ]}
    raise ValueError('Unknown identity collection')


def write(connection, kind, value):
    for table, rows in encode(kind,value).items():
        keys, columns = TABLES[table]
        sync_rows(connection,table,keys,tuple(columns),rows)


class IdentityState:
    """Domain transaction facade for the existing account service methods."""
    def __init__(self, kind):
        if kind not in KINDS:
            raise ValueError('Unknown identity collection')
        self.kind = kind

    @contextmanager
    def transaction(self):
        # Enrollment composes account, credential and invitation writes in one
        # database transaction. One identity lock also fixes lock-order inversion.
        db = database()
        with db.transaction('identity') as connection:
            yield connection
            invalidate_after_commit(db.database, 'account', connection)

    def read(self, default=None):
        with database().read() as connection:
            return decode(self.kind, {table:read_rows(connection,table,(*TABLES[table][0],*TABLES[table][1])) for table in KINDS[self.kind]})

    def readonly(self, default=None) -> dict:
        """Decode installed Identity rows without running DDL or migrations.

        As with read(), empty installed tables decode to this kind's empty
        document. Missing schemas, tables or required columns are errors,
        never a reason to substitute the caller's default.
        """
        with database().database.readonly_snapshot() as connection:
            return decode(self.kind, {
                table: read_rows(connection, table, (*TABLES[table][0], *TABLES[table][1]))
                for table in KINDS[self.kind]
            })

    def replace(self, value):
        with self.transaction() as connection:
            write(connection,self.kind,value)

    def connection(self):
        return database().read()

    def revision(self):
        return _revision_reader(database()).get()

    def in_transaction(self):
        return database().database._current_connection() is not None


@lru_cache(maxsize=8)
def _revision_reader(db):
    def read_revision():
        with db.read() as connection:
            return int(connection.execute("SELECT revision FROM account_revision WHERE singleton").fetchone()[0])

    return VersionReader(db.database, "account", read_revision)


_PUBLIC_TOKEN_FIELDS = "credential_id,username,name,created_at,expires_at,status"


def _public_token(row):
    return {**dict(row), "created_at": epoch_seconds(row["created_at"]),
            "expires_at": epoch_seconds(row["expires_at"])}


def insert_user_token(connection, row):
    inserted = connection.execute(
        """INSERT INTO user_access_tokens
           (credential_id,username,name,secret_sha256,created_at,expires_at,status)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (secret_sha256) DO NOTHING RETURNING credential_id""",
        (row["credential_id"], row["username"], row["name"], row["secret_sha256"],
         instant(row["created_at"]), instant(row["expires_at"]), row["status"]),
    ).fetchone()
    if inserted is None:
        raise ValueError("Generate a new credential secret")


def user_tokens(username):
    with database().read() as connection:
        return [_public_token(row) for row in connection.execute(
            f"SELECT {_PUBLIC_TOKEN_FIELDS} FROM user_access_tokens WHERE username=%s", (username,))]


def user_token_candidate(digest):
    """Read credential and account status in the same statement, including local revocations."""
    with database().read() as connection:
        row = connection.execute(
            """SELECT t.username,t.secret_sha256,t.expires_at
               FROM user_access_tokens t JOIN user_accounts u ON u.username=t.username
               WHERE t.secret_sha256=%s AND t.status='active' AND u.status='active'""", (digest,)
        ).fetchone()
    return {**dict(row), "expires_at": epoch_seconds(row["expires_at"])} if row else None


def revoke_user_token(connection, username, credential_id):
    row = connection.execute(
        f"""UPDATE user_access_tokens SET status='revoked'
            WHERE username=%s AND credential_id=%s RETURNING {_PUBLIC_TOKEN_FIELDS}""",
        (username, credential_id),
    ).fetchone()
    if row is None:
        raise KeyError("Credential not found")
    return _public_token(row)


def revoke_user_tokens(username):
    """Persist revocation independently of the browser session version."""
    with IdentityState("user_enrollment").transaction() as connection:
        return connection.execute(
            "UPDATE user_access_tokens SET status='revoked' WHERE username=%s AND status='active'",
            (username,),
        ).rowcount


def two_factor_summary(username):
    """Settings need counts only. No seed, counter or recovery digest leaves storage."""
    with database().read() as connection:
        row = connection.execute(
            """SELECT enabled_at, cardinality(recovery_code_digests) AS remaining
               FROM two_factor_users WHERE username=%s""", (username,),
        ).fetchone()
    return {"enabled": row is not None,
            "enabled_at": epoch_seconds(row["enabled_at"]) if row else None,
            "recovery_codes_remaining": row["remaining"] if row else 0}


def passkey_summaries(username):
    with database().read() as connection:
        rows = connection.execute(
            """SELECT credential_id,name,created_at,last_used_at,device_type,backed_up,transports
               FROM passkey_credentials WHERE username=%s ORDER BY credential_id COLLATE "C" """,
            (username,),
        )
        return [_passkey_record(row) for row in rows]


def passkey_by_id(credential_id):
    """Read the verification material together with the registered user's handle."""
    with database().read() as connection:
        row = connection.execute(
            """SELECT c.credential_id,c.username,c.name,c.public_key,c.sign_count,c.transports,
                      c.device_type,c.backed_up,c.created_at,c.last_used_at,u.user_handle
               FROM passkey_credentials c JOIN passkey_users u USING (username)
               WHERE c.credential_id=%s""", (credential_id,),
        ).fetchone()
    if row is None:
        return None
    record = _passkey_record(row)
    return record.pop("username"), record


def _passkey_record(row):
    return {**dict(row), "created_at": epoch_seconds(row["created_at"]),
            "last_used_at": epoch_seconds(row["last_used_at"]) or 0}
