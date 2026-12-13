"""Entry points for the instance-owned activation job and the update script."""
from .providers.activation_watch import start_job as _start_job
from .providers.updates import watch_pending_activation as _watch_pending

__all__ = ["_start_job", "_watch_pending"]
