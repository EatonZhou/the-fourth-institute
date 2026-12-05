"""Change keys used to invalidate snapshots in open Portal pages."""
from management_common.state.registry import Stream, StateDeclaration

from management_common.portal.database import portal_database
from management_common.state import changes

STATE = StateDeclaration("page-snapshots", streams=(
    Stream("watchboard", "site", "resident_id", producer="watchboard status file"),
    Stream("device-status", "site", "observation kind", producer="disk observation cache"),
    Stream("agent-usage", "site", "actor", producer="usage snapshot cache"),
))
PRODUCED = {stream.name: stream for stream in STATE.streams}
TOPICS = {*PRODUCED, "subagent-steps"}


def database():
    return portal_database(schema="portal_changes")


def record(stream, key):
    with database().transaction() as connection:
        changes.record(connection, PRODUCED[stream], key)


def heads():
    with database().read() as connection:
        return {stream: changes.page(connection, stream).head for stream in TOPICS}


def deliver(stream, cursors, hub):
    from .subjects import business_projection_subject
    while True:
        with database().read() as connection:
            page = changes.page(connection, stream, after=cursors[stream])
        if page.reset:
            hub.publish("portal.gateway.reconnected", {})
        for key, present, _ in page.items:
            if not present:
                continue
            topic, target, fields = stream, key, {}
            if stream == "agent-usage":
                topic, target, fields = "home_status", "usage", {"actor": key}
            elif stream == "device-status":
                topic, target = "home_status", key
            hub.publish(business_projection_subject(topic, target), {**fields, "fields": ["ready"]})
        cursors[stream] = page.cursor
        if page.cursor >= page.head:
            return
