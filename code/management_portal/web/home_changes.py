"""Deliver committed account and schedule invalidations to this Web worker."""
import logging
import threading

import psycopg

from management_common.portal.database import _database_schema, portal_database_url
from management_common.postgres_notifications import listen
from management_common.state.notifications import CHANNEL
from management_portal.notifications import get_notification_hub
from management_portal.notifications.subjects import business_projection_subject

from management_portal.notifications import view_changes

from .web_read_caches import _SCHEDULED_TRIGGERED_READ_CACHE


def _schedule_changed(lineages):
    # A definition change can remove visible items. Runtime progress can
    # arrive faster than a full overview builds. Let that read publish a
    # refreshing snapshot and request a successor on its ready signal.
    if any(source == "GetLineage" for _, source in lineages):
        _SCHEDULED_TRIGGERED_READ_CACHE.discard(lambda key: True)
    else:
        _SCHEDULED_TRIGGERED_READ_CACHE.mark_all_changed()


def start_home_listener():
    hub = get_notification_hub()
    dsn = portal_database_url()
    account_sources = {
        (_database_schema("execution_accounts"), "account_catalog"),
        (_database_schema("execution_accounts"), "account_status"),
        (_database_schema("model_apis"), "account_catalog"),
        (_database_schema("execution_account_observations"), "account_quota"),
        (_database_schema("execution_runtime"), "account_quota"),
        (_database_schema("execution_runtime"), "account_status"),
    }
    society = _database_schema("society")
    schedule_sources = {
        (society, "home_scheduled"): "GetLineage",
        (society, "home_scheduled_runtime"): "GetComponentRuntime",
        (society, "home_scheduled_path"): "ListTriggerPaths",
        (_database_schema("script_runs"), "home_scheduled"): "ListScriptRuns",
    }
    stop = threading.Event()

    def invalidate():
        _SCHEDULED_TRIGGERED_READ_CACHE.discard(lambda key: True)

    def run():
        while not stop.is_set():
            try:
                with listen(dsn, CHANNEL) as conn:
                    cursors = view_changes.heads()
                    invalidate()
                    hub.publish("portal.gateway.reconnected", {})
                    while not stop.is_set():
                        accounts = quota = False
                        streams = set()
                        lineages = set()
                        for event in conn.notifies(timeout=.25, stop_after=128):
                            parts = event.payload.split(":", 2)
                            if len(parts) != 3:
                                continue
                            schema, domain, key = parts
                            if schema == _database_schema("portal_changes") and domain == "stream" and key in cursors:
                                streams.add(key)
                            elif (schema, domain) in account_sources:
                                accounts = True
                                quota |= domain != "account_status"
                            elif (schema, domain) in schedule_sources and key.startswith("lineage_"):
                                lineages.add((key, schedule_sources[schema, domain]))
                        for stream in streams:
                            view_changes.deliver(stream, cursors, hub)
                        if quota:
                            hub.publish(business_projection_subject("account_quota", "current"), {"fields": ["quota"]})
                        if accounts:
                            hub.publish(business_projection_subject("home_status", "accounts"), {"fields": ["accounts"]})
                        if lineages:
                            _schedule_changed(lineages)
                            for key, read in lineages:
                                lineage, _, resident = key.partition(":")
                                guards = {"lineage_id": lineage, "source_read": read}
                                if resident:
                                    guards["resident_id"] = resident
                                # The SSE authorization layer consumes lineage_id before delivery.
                                hub.publish(business_projection_subject("home_status", "scheduled"),
                                            {**guards, "fields": ["schedule"]})
            except psycopg.Error:
                logging.getLogger(__name__).warning("Home change subscription interrupted", exc_info=True)
                stop.wait(1)

    thread = threading.Thread(target=run, daemon=True, name="web-home-changes")
    thread.start()

    def close():
        stop.set()
        thread.join(timeout=5)

    return close
