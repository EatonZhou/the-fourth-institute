"""The ``telepus-portal-refresh`` service: push Portal replies back to Telegram."""
from __future__ import annotations

from threading import Event, Thread


def route_wakeups(store, wake, stopped):
    from management_common.postgres_notifications import listen, schema_payloads
    import psycopg

    def run():
        while not stopped.is_set():
            try:
                with listen(store._dsn, "tfi_changes", connect_timeout=3) as connection:
                    wake.set()
                    while not stopped.is_set():
                        for hint in schema_payloads(connection, store.schema, timeout=1):
                            if hint.startswith("telepus:"):
                                wake.set()
            except psycopg.Error:
                if not stopped.wait(5):
                    wake.set()
    Thread(target=run, name="telepus-route-changes", daemon=True).start()


class NotificationScheduler:
    """Separate watch workers cannot delay ordinary reply refresh or hold send locks."""
    def __init__(self, adapter):
        self.adapter = adapter
        self.notifications = adapter.notifications
        self.store = adapter.store
        self.stopped = Event()
        self.workers = {}

    def start(self):
        self.manager = Thread(target=self._manage, name='telepus-notification-manager', daemon=True)
        self.manager.start()

    def close(self):
        self.stopped.set()

    def _manage(self):
        from management_common.state.notifications import generations
        router = self.store.router
        clock = generations(router._dsn)
        while not self.stopped.is_set():
            token = clock.snapshot(router.schema + ":telepus:accounts", router.schema + ":telepus:preferences")
            try:
                self.tick()
            except Exception as exc:
                self.notifications.diagnostic('', exc)
            if token is None:
                self.stopped.wait(5)
            else:
                while not self.stopped.is_set() and clock.current(token):
                    clock.wait(token, timeout=1)

    def _flush(self, actor):
        # New ledger work wakes the Web task owner immediately.
        with self.store.lock(actor, blocking=False) as acquired:
            if acquired:
                self.adapter.flush(actor)

    def _watch(self, actor):
        while not self.stopped.is_set():
            try:
                delay = self.notifications.scan(actor, on_pending=self._flush)
                if delay is None:
                    return
            except Exception as exc:
                self.notifications.diagnostic(actor, exc)
                delay = 2
            self.stopped.wait(delay)

    def tick(self):
        self.workers = {actor: worker for actor, worker in self.workers.items() if worker.is_alive()}
        for actor in self.store.active_actors():
            if actor not in self.workers and any(self.notifications.preferences(actor).values()):
                worker = Thread(target=self._watch, args=(actor,), name='telepus-notification-watch', daemon=True)
                self.workers[actor] = worker
                worker.start()


def main() -> int:
    from management_common import loaded_modules

    from .cli import run_telegram_refresh_daemon

    loaded_modules.track()
    return run_telegram_refresh_daemon(["--sleep-seconds", "3"])


if __name__ == "__main__":
    raise SystemExit(main())
