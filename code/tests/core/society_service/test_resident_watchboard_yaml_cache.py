""":module: workbench.panels"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from management_portal.society_service.resident import watchboard_domain as resident_watchboard_domain


class ResidentWatchboardYamlCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "agent.yaml"
        resident_watchboard_domain._WATCHBOARD_YAML_CACHE.clear()

    def tearDown(self) -> None:
        resident_watchboard_domain._WATCHBOARD_YAML_CACHE.clear()
        self.temp_dir.cleanup()

    def test_unchanged_yaml_is_parsed_once(self) -> None:
        """未变化的 Watchboard YAML 只解析一次"""
        self.path.write_text("name: first\n", encoding="utf-8")

        with mock.patch.object(resident_watchboard_domain.yaml, "safe_load", wraps=resident_watchboard_domain.yaml.safe_load) as safe_load:
            first, first_error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)
            second, second_error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)

        self.assertEqual(first, {"name": "first"})
        self.assertEqual(second, first)
        self.assertEqual(first_error, "")
        self.assertEqual(second_error, "")
        self.assertEqual(safe_load.call_count, 1)

    def test_slow_copy_of_cached_yaml_does_not_block_a_second_read(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        read = resident_watchboard_domain._read_watchboard_yaml_cached
        self.path.write_text("items: [one]")
        read(self.path)
        entered, release = Event(), Event()
        clone = resident_watchboard_domain.copy.deepcopy

        def delayed(value):
            if not entered.is_set():
                entered.set()
                assert release.wait(3)
            return clone(value)

        with mock.patch.object(resident_watchboard_domain.copy, "deepcopy", delayed), ThreadPoolExecutor() as pool:
            first = pool.submit(read, self.path)
            try:
                self.assertTrue(entered.wait(2))
                second, error = pool.submit(read, self.path).result(timeout=1)
                self.assertEqual(error, "")
                second["items"].clear()
            finally:
                release.set()
            self.assertEqual(first.result(), ({"items": ["one"]}, ""))
        self.assertEqual(read(self.path), ({"items": ["one"]}, ""))

    def test_yaml_cache_is_bounded(self):
        with mock.patch.object(resident_watchboard_domain, "_WATCHBOARD_YAML_CACHE_MAX_ENTRIES", 2):
            for index in range(3):
                path = self.path.with_suffix(f".{index}")
                path.write_text(f"version: {index}")
                self.assertEqual(resident_watchboard_domain._read_watchboard_yaml_cached(path), ({"version": index}, ""))
            self.assertEqual(len(resident_watchboard_domain._WATCHBOARD_YAML_CACHE), 2)

    def test_file_change_invalidates_cached_yaml(self) -> None:
        """Watchboard YAML 文件变化后缓存失效，读到新内容"""
        self.path.write_text("name: first\n", encoding="utf-8")
        resident_watchboard_domain._read_watchboard_yaml_cached(self.path)
        self.path.write_text("name: updated-value\n", encoding="utf-8")

        payload, error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)

        self.assertEqual(payload, {"name": "updated-value"})
        self.assertEqual(error, "")

    def test_parse_error_is_cached_until_file_changes(self) -> None:
        """Watchboard YAML 的解析错误被缓存，文件修复后读到新内容"""
        self.path.write_text("name: [\n", encoding="utf-8")

        with mock.patch.object(resident_watchboard_domain.yaml, "safe_load", wraps=resident_watchboard_domain.yaml.safe_load) as safe_load:
            first, first_error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)
            second, second_error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)
            self.assertEqual(safe_load.call_count, 1)

        self.assertEqual(first, {})
        self.assertEqual(second, {})
        self.assertTrue(first_error)
        self.assertEqual(second_error, first_error)

        self.path.write_text("name: repaired\n", encoding="utf-8")
        repaired, repaired_error = resident_watchboard_domain._read_watchboard_yaml_cached(self.path)
        self.assertEqual(repaired, {"name": "repaired"})
        self.assertEqual(repaired_error, "")


if __name__ == "__main__":
    unittest.main()
