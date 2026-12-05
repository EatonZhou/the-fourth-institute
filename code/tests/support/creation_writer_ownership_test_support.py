"""Shared test fixtures for creation writer ownership."""

import hashlib


def _creation_key(actor, operation):
    return 'resource-create:' + hashlib.sha256((actor + '\0workspace:' + operation).encode()).hexdigest()


def run_handoff_writer(runtime, host_home, root, lineage_id, handoff_id, pipe):
    """Open fresh database sessions and pause the real writer after preparation."""
    from management_common.runtime_configuration import bind_configuration
    bind_configuration(runtime)

    from pathlib import Path
    from pytest import MonkeyPatch
    from management_common import host_instances
    from management_portal import permission_system
    from management_portal.society_service.application import configure_default_domain_ports
    from management_portal.society_service.lineage import aggregate, handoff_preparation, handoffs
    from tests.support.society_service_test_support import install_resource_boundary

    configure_default_domain_ports()
    prepare_items = handoff_preparation.prepare_items

    def pause(*args):
        prepare_items(*args)
        path = Path(args[-1][0][1]["target_path"])
        pipe.send(str(path))
        pipe.recv()
        (path / "live-writer").write_text("after PG disconnect")
        pipe.send("STILL_WRITING")
        pipe.recv()

    with MonkeyPatch.context() as patch:
        patch.setattr(aggregate, "DATA_ROOT", root)
        patch.setattr(host_instances, "user_home", lambda: host_home)
        from tests.support.permission_test_support import install_domain_test_backend
        install_domain_test_backend(patch)
        install_resource_boundary(patch)
        patch.setattr(handoff_preparation, "prepare_items", pause)
        handoffs.execute_handoff(lineage_id, handoff_id, "sample_admin")
