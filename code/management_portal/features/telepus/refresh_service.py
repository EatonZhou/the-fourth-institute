"""Process entry point for the Telepus reply refresh service."""
from .refresh_workers import NotificationScheduler as NotificationScheduler, route_wakeups as route_wakeups


def main() -> int:
    from management_common import loaded_modules

    from .cli import run_telegram_refresh_daemon

    loaded_modules.track()
    return run_telegram_refresh_daemon(["--sleep-seconds", "3"])


if __name__ == "__main__":
    raise SystemExit(main())
