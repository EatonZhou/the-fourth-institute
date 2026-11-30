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
    with using_configuration(replace(runtime, database_namespace='features_' + uuid.uuid4().hex[:12])) as config:
        yield config
