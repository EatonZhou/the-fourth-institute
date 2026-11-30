"""Exercise first-load order in fresh interpreters, before UI imports warm it.

:module: platform.core
"""

from pathlib import Path
import subprocess
import sys
import textwrap


ROOT = Path(__file__).resolve().parents[2]


def run_cold(source):
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_concurrent_workbench_package_and_store_cold_import():
    """冷启动时并发导入工作台投影包与 Store 不死锁，也不提前加载 service 模块"""
    run_cold("\n        import importlib\n        import sys\n        import threading\n        import traceback\n        import time\n\n        # These are already present when ResourceService loads a domain owner.\n        import management_portal.resources.runtime\n\n        package_entered = threading.Event()\n        store_entered = threading.Event()\n        errors = []\n\n        def trace(frame, event, arg):\n            path = frame.f_code.co_filename\n            if event == 'line' and path.endswith('/workbench_projections/__init__.py') and not package_entered.is_set():\n                package_entered.set()\n                assert store_entered.wait(3), 'Store never started'\n                # Let Store reach its sibling import while the package is held.\n                time.sleep(0.1)\n            if event == 'line' and path.endswith('/workbench_projections/store.py'):\n                store_entered.set()\n            return trace\n\n        def load(name):\n            try:\n                importlib.import_module(name)\n            except BaseException:\n                errors.append(traceback.format_exc())\n\n        threading.settrace(trace)\n        warm = threading.Thread(target=load, args=('management_portal.workbench.tables',), daemon=True)\n        warm.start()\n        assert package_entered.wait(3)\n        read = threading.Thread(target=load, args=('management_portal.workbench.store',), daemon=True)\n        read.start()\n        for thread in (warm, read):\n            thread.join(5)\n            assert not thread.is_alive(), 'Cold import deadlocked'\n        threading.settrace(None)\n        assert not errors, errors\n        assert 'management_portal.workbench.service' not in sys.modules\n        from management_portal.workbench.store import CORE_BUILTINS, Store\n        assert CORE_BUILTINS['development']['path'] == '/development'\n        from management_portal.workbench import get_service\n        from management_portal.workbench.service import get_service as implementation\n        assert get_service is implementation\n    ")


def test_cold_resource_provider_read_preserves_actor_and_errors():
    """冷启动时工作台资源解析器以请求者身份读取内容，并原样抛出 403 授权错误"""
    run_cold("\n        import json\n        import sys\n        from types import SimpleNamespace\n        from management_portal.resources.providers import install_resolvers\n\n        registered = {}\n        def register(kind, resolve, *, read_content):\n            registered[kind] = (resolve, read_content)\n\n        install_resolvers.for_type(SimpleNamespace(register_resolver=register), 'workbench')\n        assert 'management_portal.workbench.service' not in sys.modules\n        from management_portal.workbench.store import Store, ProjectionError\n        calls = []\n        def get(self, resource_id, actor):\n            calls.append((resource_id, actor))\n            if actor != 'reader':\n                raise ProjectionError('projection.forbidden', 'denied', 403)\n            return {'id': resource_id, 'title': 'Cold read', 'revision': 20}\n        Store.get = get\n        Store.__init__ = lambda self: None\n        resolve, read = registered['workbench']\n        address = 'workbench_75b51c00005e'\n        content, mime, metadata = read(resolve(address, actor='reader'))\n        assert json.loads(content)['revision'] == 20\n        assert mime == 'application/json'\n        try:\n            resolve(address, actor='other')\n        except ProjectionError as error:\n            assert error.http_status == 403\n        else:\n            raise AssertionError('Authorization error was lost')\n        assert calls == [(address, 'reader'), (address, 'other')]\n    ")
