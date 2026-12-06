"""Fixtures for isolated feature-installation and startup tests."""

from dataclasses import replace
import uuid

import pytest

from management_common.instance.manifest import load
from management_common.runtime_configuration import RuntimeConfiguration, using_configuration
from management_common.postgres.database import close_all_database_pools
from tests.support.instance_test_support import write_instance
from tests.core.management_common.postgres_test_database import start_disposable_cluster


@pytest.fixture(scope='module')
def runtime(tmp_path_factory):
    root = write_instance(tmp_path_factory.mktemp('b7-features') / 'instance')
    config = RuntimeConfiguration(instance=load(root), database_url=start_disposable_cluster())
    yield config
    close_all_database_pools()

@pytest.fixture
def configured(runtime):
    from tests.support.runtime_owner_support import reset_process_owners
    reset_process_owners()
    with using_configuration(replace(runtime, database_namespace='features_' + uuid.uuid4().hex[:12])) as config:
        try:
            yield config
        finally:
            reset_process_owners()


@pytest.fixture
def database_environment(tmp_path, monkeypatch):
    from management_common.runtime_configuration import configuration
    from tests.support.runtime_owner_support import drop_test_database_schemas, reset_process_owners

    # Shared fixtures initialize the session namespace. Own a fresh namespace
    # through the same configuration port that Resource and its stores read.
    namespace = 'pytest_6f5_' + uuid.uuid4().hex[:12]
    dsn = configuration().database_url
    assert dsn is not None
    instance = write_instance(tmp_path)
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(instance))
    isolated = replace(configuration(), database_namespace=namespace, instance=load(instance))
    reset_process_owners()
    with using_configuration(isolated):
        try:
            yield dsn, namespace
        finally:
            drop_test_database_schemas(dsn, namespace)
