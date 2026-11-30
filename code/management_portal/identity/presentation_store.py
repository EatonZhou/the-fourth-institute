"""Personal preferences, bookmarks and UI associations; no access grants."""
from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

import json
from functools import lru_cache

from management_common.domain_database import DomainDatabase


DDL = """
CREATE TABLE IF NOT EXISTS user_preferences(actor TEXT PRIMARY KEY, preferences_json JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS favorites (
    actor TEXT NOT NULL, surface TEXT NOT NULL, target_id TEXT NOT NULL,
    position BIGINT NOT NULL, PRIMARY KEY(actor,surface,target_id)
);
CREATE TABLE IF NOT EXISTS associations (
    actor TEXT NOT NULL, namespace TEXT NOT NULL, association_key TEXT NOT NULL,
    value_json JSONB NOT NULL, updated_at TIMESTAMPTZ,
    PRIMARY KEY(actor,namespace,association_key)
);
CREATE INDEX IF NOT EXISTS associations_namespace ON associations(namespace,actor);
CREATE TABLE IF NOT EXISTS paper_bookmark_clocks (
    actor TEXT PRIMARY KEY, revision BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_bookmark_changes (
    actor TEXT NOT NULL, target_id TEXT NOT NULL, revision BIGINT NOT NULL, present BOOLEAN NOT NULL,
    PRIMARY KEY (actor,target_id), UNIQUE(actor,revision)
);
CREATE OR REPLACE FUNCTION track_paper_bookmark() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE who TEXT; target TEXT; tick BIGINT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.surface <> 'paper' THEN RETURN NULL; END IF;
        who := NEW.actor; target := NEW.target_id;
    ELSE
        IF OLD.surface <> 'paper' THEN RETURN NULL; END IF;
        who := OLD.actor; target := OLD.target_id;
    END IF;
    INSERT INTO paper_bookmark_clocks VALUES(who,1) ON CONFLICT(actor)
        DO UPDATE SET revision=paper_bookmark_clocks.revision+1 RETURNING revision INTO tick;
    INSERT INTO paper_bookmark_changes VALUES(who,target,tick,TG_OP='INSERT')
        ON CONFLICT(actor,target_id) DO UPDATE SET revision=EXCLUDED.revision,present=EXCLUDED.present;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER track_paper_bookmark AFTER INSERT OR DELETE ON favorites
    FOR EACH ROW EXECUTE FUNCTION track_paper_bookmark();
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase('portal_ui', 'presentation', DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def preferences(actor):
    with database().read() as connection:
        row = connection.execute('SELECT preferences_json FROM user_preferences WHERE actor=%s', (actor,)).fetchone()
        return row[0] if row else {}


def update_preferences(actor, update):
    with database().transaction('preferences:' + actor) as connection:
        row = connection.execute('SELECT preferences_json FROM user_preferences WHERE actor=%s', (actor,)).fetchone()
        value = update(row[0] if row else {})
        connection.execute('INSERT INTO user_preferences VALUES (%s,%s::jsonb) ON CONFLICT(actor) DO UPDATE SET preferences_json=excluded.preferences_json', (actor, json.dumps(value)))
        return value


def delete_preferences(actor):
    with database().transaction('preferences:' + actor) as connection:
        return bool(connection.execute('DELETE FROM user_preferences WHERE actor=%s', (actor,)).rowcount)


def favorite_ids(actor, surface):
    with database().read() as connection:
        return [row[0] for row in connection.execute('SELECT target_id FROM favorites WHERE actor=%s AND surface=%s ORDER BY position,target_id', (actor, surface))]


def paper_bookmark_changes(actor, after, limit):
    with database().read() as connection:
        if after is None:
            clock = connection.execute("SELECT revision FROM paper_bookmark_clocks WHERE actor=%s", (actor,)).fetchone()
            rows = connection.execute(
                "SELECT target_id FROM favorites WHERE actor=%s AND surface='paper' ORDER BY position,target_id",
                (actor,),
            )
            return (clock[0] if clock else 0), {"favorite_ids": [row[0] for row in rows]}, False
        rows = connection.execute(
            "SELECT target_id,present,revision FROM paper_bookmark_changes "
            "WHERE actor=%s AND revision>%s ORDER BY revision LIMIT %s", (actor, after, limit + 1),
        ).fetchall()
    page = rows[:limit]
    changes = {}
    for row in page:
        key = "favorite_added" if row["present"] else "favorite_removed"
        changes.setdefault(key, []).append(row["target_id"])
    return page[-1]["revision"] if page else after, changes, len(rows) > limit


def set_favorite(actor, surface, target, favorite):
    with database().transaction('favorites:' + actor + ':' + surface) as connection:
        write_favorite(connection, actor, surface, target, favorite)
        return [row[0] for row in connection.execute('SELECT target_id FROM favorites WHERE actor=%s AND surface=%s ORDER BY position,target_id', (actor, surface))]


def write_favorite(connection, actor, surface, target, favorite):
    if favorite:
        connection.execute('''INSERT INTO favorites(actor,surface,target_id,position)
            SELECT %s,%s,%s,COALESCE(MAX(position),-1)+1 FROM favorites WHERE actor=%s AND surface=%s
            ON CONFLICT(actor,surface,target_id) DO NOTHING''', (actor, surface, target, actor, surface))
    else:
        connection.execute('DELETE FROM favorites WHERE actor=%s AND surface=%s AND target_id=%s', (actor, surface, target))


def forget_favorite_target(surface, target):
    """Remove a deleted object from everyone's favorites."""
    with database().transaction('favorites-target:' + surface + ':' + target) as connection:
        return connection.execute('DELETE FROM favorites WHERE surface=%s AND target_id=%s', (surface, target)).rowcount


def delete_actor_favorites(actor):
    """A deleted User's favorites on every surface."""
    with database().transaction('favorites:' + actor) as connection:
        return bool(connection.execute('DELETE FROM favorites WHERE actor=%s', (actor,)).rowcount)


def delete_actor_associations(actor):
    """Remove personal UI associations, including PDF highlights, on account deletion."""
    with database().transaction('associations:' + actor) as connection:
        return bool(connection.execute('DELETE FROM associations WHERE actor=%s', (actor,)).rowcount)
