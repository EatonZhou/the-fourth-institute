"Portal Web process: uvicorn serving ``management_portal.web.asgi:app``.\n\nAn open page keeps its event stream (``/api/events``) open.  uvicorn's\ngraceful shutdown stops accepting connections and then waits for every open\nresponse, so a stopping Web would wait for those streams until the shutdown\ntimeout while no request can reach it.  This server ends the streams as soon\nas shutdown begins and pages reconnect to the next Web process; other\nrequests still get ``--timeout-graceful-shutdown`` seconds to finish.\n"
from __future__ import annotations

from management_common.feature_contributions import contribution

import argparse
import asyncio
from pathlib import Path

from management_common.frontend_assets import prepare
from management_common.runtime_configuration import configuration
from management_common.service_launch_environment import record_dev_web_start

import uvicorn

APP = 'management_portal.web.asgi:app'
GRACEFUL_SHUTDOWN_SECONDS = 15


class PortalWebServer(uvicorn.Server):
    event_loop: asyncio.AbstractEventLoop | None = None

    async def startup(self, sockets=None) -> None:
        self.event_loop = asyncio.get_running_loop()
        await super().startup(sockets=sockets)
        runtime = configuration()
        if self.started and runtime.component == 'dev-web':
            record_dev_web_start(runtime.manifest, runtime.build_id)
        from ..society_service.memory_profile import start
        start()
        recover = contribution("web.paper_recovery")
        self.stop_paper_recovery = recover() if recover else None

    async def shutdown(self, sockets=None) -> None:
        stop = getattr(self, "stop_paper_recovery", None)
        if stop is not None:
            await asyncio.to_thread(stop)
        await super().shutdown(sockets=sockets)

    def handle_exit(self, sig, frame) -> None:
        super().handle_exit(sig, frame)
        if self.event_loop is not None and not self.event_loop.is_closed():
            from . import asgi
            self.event_loop.call_soon_threadsafe(asgi.end_realtime_streams, asgi.app.state)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog='management_portal.web.web_server', description="Run the Portal Web process.")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--timeout-graceful-shutdown", type=int, default=GRACEFUL_SHUTDOWN_SECONDS)
    args = parser.parse_args(argv)
    prepare(Path(__file__).resolve().parents[2])
    from ..society_service.memory_profile import install
    install(role='web')
    PortalWebServer(uvicorn.Config(APP, host=args.host, port=args.port, access_log=False,
                                   timeout_graceful_shutdown=args.timeout_graceful_shutdown)).run()


if __name__ == "__main__":
    main()
