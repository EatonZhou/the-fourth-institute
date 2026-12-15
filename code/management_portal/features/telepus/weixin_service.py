"""One independently backed-off iLink long poll per active binding."""
from __future__ import annotations

import logging

import signal
import threading

from management_common.backoff import next_delay
from .weixin_adapter import WeixinAdapter
from .configuration import permitted


LOGGER = logging.getLogger(__name__)


def main():
    from management_common import loaded_modules
    loaded_modules.track()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    workers = {}
    adapter = WeixinAdapter()

    def run(actor):
        local = WeixinAdapter()
        delay = 1
        account = None
        token = None
        try:
            account = local.store.account(actor)
            if not account or account['status'] != 'active':
                return
            token = account['bot_token']
            try:
                local.client_factory(account).request('msg/notifystart')
            except Exception as exc:
                local._failure(actor, exc)
            while not stopped.is_set() and permitted("weixin"):
                account = local.store.account(actor)
                if not account or account['status'] != 'active' or account['bot_token'] != token:
                    return
                try:
                    local.poll_once(actor)
                    delay = 1
                except Exception as exc:
                    LOGGER.warning('Weixin polling retry after failure: %s', type(exc).__name__)
                    delay = next_delay(delay, 60)
                stopped.wait(delay)
        finally:
            if account and account['bot_token'] == token:
                try:
                    local.client_factory(account).request('msg/notifystop')
                except Exception as exc:
                    LOGGER.warning("Weixin notification stop unavailable (%s)", type(exc).__name__)

    while not stopped.is_set() and permitted("weixin"):
        workers = {actor: worker for actor, worker in workers.items() if worker.is_alive()}
        for actor in adapter.store.active_actors():
            if actor not in workers or not workers[actor].is_alive():
                worker = threading.Thread(target=run, args=(actor,), daemon=True)
                workers[actor] = worker
                worker.start()
        stopped.wait(3)
    for worker in workers.values():
        worker.join(timeout=45)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
