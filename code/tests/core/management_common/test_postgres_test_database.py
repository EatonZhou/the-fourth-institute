"""
:module: platform.data
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
from urllib.parse import quote
import os
import subprocess
import sys
import time
import json

import pytest

from tests.core.management_common import postgres_test_database as database


@pytest.fixture
def portal_socket(tmp_path):
    return (tmp_path / "portal-pg/socket").as_posix()


@pytest.fixture
def portal_url(portal_socket):
    return f"postgresql://tfi@/tfi_lineage?host={quote(portal_socket, safe='')}&port=55432"


def test_selected_instance_database_file_is_resolved_before_refusing_production(tmp_path, portal_url):
    from tests.support.instance_test_support import write_instance
    root = write_instance(tmp_path / "deployed-instance")
    env_file = root / "secrets" / "postgres.env"
    env_file.parent.mkdir()
    env_file.write_text(f"PORTAL_DATABASE_URL={portal_url}\n")
    environment = {"PORTAL_INSTANCE_ROOT": str(root)}
    assert database.production_environment_files(environment) == [env_file]
    with pytest.raises(RuntimeError, match="Portal database server"):
        database.refuse_production(portal_url, database.production_addresses(environment))
    assert database.POSTGRES_ROOT == Path(os.environ.get("PORTAL_TEST_POSTGRES_ROOT", Path.home() / ".local/postgresql-16"))


def test_every_registered_instance_database_is_refused(tmp_path, monkeypatch, portal_socket, portal_url):
    """本机登记的每个实例的数据库服务器都被视为 Portal 服务器"""
    from management_common import host_instances
    from tests.support.instance_test_support import write_instance
    monkeypatch.setattr(host_instances, "registry_path", lambda: tmp_path / "instances.json")
    root = write_instance(tmp_path / "registered")
    env_file = root / "secrets" / "postgres.env"
    env_file.parent.mkdir()
    env_file.write_text(f"PORTAL_DATABASE_URL={portal_url}\n")
    (tmp_path / "instances.json").write_text(json.dumps({"fixture": str(root)}))
    assert (portal_socket, "55432") in database.production_addresses({})


def test_this_session_does_not_use_the_portal_database_server(production_database_addresses):
    """当前测试会话使用的数据库不在 Portal 生产服务器上"""
    assert database.server_address(configuration().database_url) not in production_database_addresses
    assert os.environ["PORTAL_POSTGRES_TEST_DSN"] == configuration().database_url


def test_explicit_dsn_on_the_portal_server_is_refused(tmp_path, monkeypatch, portal_socket, portal_url):
    """测试数据库 DSN 指向 Portal 数据库服务器时被拒绝，不论库名和写法"""
    env_file = tmp_path / "portal-postgres.env"
    env_file.write_text(f"PORTAL_DATABASE_URL={portal_url}\nPORTAL_POSTGRES_POOL_SIZE=8\n")
    monkeypatch.setattr(database, "production_environment_files", lambda _environ: [env_file])
    production = database.production_addresses({})
    # Another database name or spelling on the same server is still that server.
    for dsn in (
        f"postgresql://postgres@/scratch?host={portal_socket}&port=55432",
        portal_url,
    ):
        with pytest.raises(RuntimeError, match="Portal database server"):
            database.choose_test_database({"PORTAL_POSTGRES_TEST_DSN": dsn})
    test_socket = quote((tmp_path / "test-pg/socket").as_posix(), safe='')
    separate = f"postgresql://postgres@/postgres?host={test_socket}&port=55432"
    assert database.choose_test_database({"PORTAL_POSTGRES_TEST_DSN": separate}) == separate
    # An inherited Portal URL counts as production too, whatever the file says.
    inherited = {"PORTAL_DATABASE_URL": "postgresql://u@127.0.0.1:6000/portal"}
    with pytest.raises(RuntimeError):
        database.choose_test_database({**inherited, "PORTAL_POSTGRES_TEST_DSN": "postgresql://u@localhost:6000/other"})
    assert (portal_socket, "55432") in production
    # A child process inherits both variables from its pytest session.
    chosen = "postgresql://postgres@/postgres?host=/tmp/pytest-pg/socket&port=5432"
    child = {"PORTAL_DATABASE_URL": chosen, "PORTAL_POSTGRES_TEST_DSN": chosen}
    assert database.choose_test_database(child) == chosen
    on_portal = f"postgresql://postgres@/postgres?host={portal_socket}&port=55432"
    with pytest.raises(RuntimeError):
        database.choose_test_database({"PORTAL_DATABASE_URL": on_portal, "PORTAL_POSTGRES_TEST_DSN": on_portal})


def test_directories_left_by_finished_sessions_are_removed(tmp_path):
    """pytest 启动时回收已退出会话留下的临时目录和测试数据库

    所属 pytest 进程已退出的 tfi-portal-pytest-* 目录和测试 PostgreSQL 被删除；仍在运行的会话、新建未写属主的目录和无关目录保留；没有属主文件且超过一天未动的旧目录被删除。
    """
    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        abandoned = tmp_path / f"{database.CLUSTER_PREFIX}abandoned"
        abandoned_files = tmp_path / f"{database.TEMP_PREFIX}abandoned"
        active = tmp_path / f"{database.CLUSTER_PREFIX}active"
        new_unowned = tmp_path / f"{database.TEMP_PREFIX}unowned"
        old_unowned = tmp_path / f"{database.CLUSTER_PREFIX}old-unowned"
        unrelated = tmp_path / "pytest-of-someone"
        for root, owner in (
            (abandoned, finished.pid), (abandoned_files, finished.pid), (active, running.pid),
            (new_unowned, None), (old_unowned, None), (unrelated, None),
        ):
            (root / "data").mkdir(parents=True)
            if owner is not None:
                (root / database.OWNER_FILE).write_text(str(owner))
        # Directories from before sessions wrote an owner file go once a day old.
        day_old = time.time() - database.UNOWNED_AGE_SECONDS - 60
        os.utime(old_unowned, (day_old, day_old))
        assert database.sweep_abandoned_roots(tmp_path) == sorted([abandoned, abandoned_files, old_unowned])
        assert active.exists() and new_unowned.exists() and unrelated.exists()
    finally:
        running.kill()
        running.wait()
