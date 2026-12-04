"""Run rollout endpoints as separate owners of the same isolated test database."""
from contextlib import contextmanager
from functools import partial
import multiprocessing
import threading
from unittest.mock import patch

from management_common.runtime_configuration import bind_configuration, configuration


@contextmanager
def _rollout_server(socket_path, instance, *, observations):
    from management_portal.execution.accounts import selection
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.service import ExecutionPreparation, ExecutionServiceServer

    # Spawned owners use the same offline account observations as the parent.
    with (
        patch.object(selection, "observations", return_value=observations),
        ExecutionServiceServer(
            socket_path, Scheduler(), instance=instance, build_id=f"{instance}-build",
            preparation=ExecutionPreparation(),
        ) as server,
    ):
        yield server


def _serve(runtime, socket_path, instance, open_server, control):
    bind_configuration(runtime)
    with control, open_server(socket_path, instance) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert server.started.wait(1)
            control.send("ready")
            control.recv()
        finally:
            if server.started.is_set():
                server.shutdown()
                thread.join()


@contextmanager
def execution_endpoint(root, instance, *, open_server=None):
    from management_portal.execution.transport import ExecutionServiceClient

    if open_server is None:
        from management_portal.execution.accounts import selection
        open_server = partial(_rollout_server, observations=selection.observations())

    socket_path = root / instance / "execution-service.sock"
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(
        target=_serve, args=(configuration(), socket_path, instance, open_server, child),
    )
    with parent, child:
        process.start()
        child.close()
        try:
            assert parent.poll(15) and parent.recv() == "ready"
            try:
                yield ExecutionServiceClient(socket_path, timeout=2)
            finally:
                parent.send("stop")
                process.join(10)
                assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.kill()
                process.join()
            process.close()
