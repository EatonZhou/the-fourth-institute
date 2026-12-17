"""
:module: workflow.paper
"""
from __future__ import annotations
from management_portal.features.paper import metadata

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from management_portal.features.paper import collection_jobs as paper_collection_jobs, detail as paper_detail, refs as paper_refs, registration as paper_registration, resources as paper_resources, store as paper_store; from management_portal.resources import semantic_search_jobs
from management_portal.features.paper import resource_provider as paper_provider

PAPER_ONE = "paper_000000000001"
PAPER_TWO = "paper_000000000002"


class PaperStoreIndexTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "papers"
        self.store = paper_store.PaperStore(self.root)
        self.store.ensure()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_record(self, paper_id: str, title: str) -> dict:
        item_root = self.store.items_root / "2026" / paper_id
        item_root.mkdir(parents=True, exist_ok=True)
        metadata.save_manifest(self.root, item_root, {
            "paper_id": paper_id,
            "paper_key": paper_id,
            "title": title,
            "source": {"created_at": 1, "updated_at": 1},
            "files": {},
            "relations": {},
        }, create=True)
        return {
            "paper_id": paper_id,
            "paper_key": paper_id,
            "title": title,
            "root": str(item_root),
            "source": {"created_at": 1, "updated_at": 1},
            "files": {},
            "relations": {},
        }

    def test_store_uses_manifests_as_facts_and_builds_no_parallel_paper_list(self) -> None:
        """论文存储以清单为事实且不生成并行论文列表"""
        self.write_record(PAPER_ONE, "First")
        self.write_record(PAPER_TWO, "Second")

        self.assertEqual([paper["id"] for paper in self.store.all_papers()], [PAPER_ONE, PAPER_TWO])
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_manifest_lookup_uses_persistent_manifest_index_before_filesystem_scan(self) -> None:
        """论文清单优先通过持久索引查找且无需扫描文件系统"""
        self.write_record(PAPER_ONE, "First")
        with mock.patch.object(
            self.store,
            "manifest_paths",
            side_effect=AssertionError("unexpected full manifest scan"),
        ):
            result = self.store.manifest_for_paper_id(PAPER_ONE)

        self.assertIsNotNone(result)
        self.assertEqual(result[1]["paper_id"], PAPER_ONE)

    def move_items_to_external_disk(self) -> Path:
        external_items = Path(self.temp_dir.name) / "external" / "items"
        external_items.parent.mkdir()
        self.store.items_root.rename(external_items)
        self.store.items_root.symlink_to(external_items, target_is_directory=True)
        return external_items

    def test_pdf_text_helpers_never_scan_on_index_hit_or_miss(self) -> None:
        """PDF 文本读取在索引命中、缺失及失效时均不扫描全库。"""
        record = self.write_record(PAPER_ONE, "First")
        item_root = Path(record["root"])
        record["files"] = {
            "pdf_text_clean": "text/pdf.clean.txt",
            "pdf_text_raw": "text/pdf.raw.txt",
        }
        (item_root / "text").mkdir()
        for relative_path in record["files"].values():
            (item_root / relative_path).write_text("cached text", encoding="utf-8")
        metadata.save_manifest(self.root, item_root, record)
        for indexed in (True, False):
            if not indexed:
                with metadata.database().transaction() as db:
                    metadata.remove(self.root, item_root, PAPER_ONE, db)
            for raw in (False, True):
                with (
                    self.subTest(indexed=indexed, raw=raw),
                    mock.patch.object(paper_store, "PAPER_STORE", self.store),
                    mock.patch.object(paper_store, "PDF_TEXT_ROOT", self.root / "cache"),
                    mock.patch.object(paper_store, "ALLOWED_FILE_ROOTS", [self.root]),
                    mock.patch("management_portal.resources.registry_store.get_registry_store") as registry,
                    mock.patch('management_portal.resources.directory.registrations.is_deleted', return_value=False),
                    mock.patch('management_common.directory.cleanup_store.get_directory_cleanup_store') as cleanup,
                    mock.patch.object(self.store, "manifest_paths", side_effect=AssertionError("full scan")),
                    mock.patch.object(paper_store, "_all_papers", side_effect=AssertionError("all papers")),
                    mock.patch.object(paper_store, "_extract_pdf_text_file", return_value="text") as extract,
                ):
                    registry.return_value.get.return_value = None
                    cleanup.return_value.pending_at.return_value = False
                    helper = paper_store._extract_pdf_text_raw if raw else paper_store._extract_pdf_text
                    self.assertEqual(helper(item_root / "paper.pdf", paper_id=PAPER_ONE), "text")
                    expected = item_root / record["files"]["pdf_text_raw" if raw else "pdf_text_clean"]
                    if indexed is not True:
                        expected = self.root / "cache" / ("paper-000000000001" + (".raw.txt" if raw else ".txt"))
                    kwargs = {"cache_path": expected, "owner_id": PAPER_ONE}
                    if raw:
                        kwargs["raw"] = True
                    extract.assert_called_once_with(item_root / "paper.pdf", **kwargs)

    def test_manifest_index_lookup_survives_symlinked_items(self) -> None:
        """条目目录改为符号链接后清单索引仍可定位论文"""
        self.write_record(PAPER_ONE, "First")
        self.move_items_to_external_disk()

        with mock.patch.object(
            self.store,
            "manifest_paths",
            side_effect=AssertionError("unexpected full manifest scan"),
        ):
            result = self.store.manifest_for_paper_id(PAPER_ONE)

        self.assertIsNotNone(result)
        self.assertEqual(result[1]["paper_id"], PAPER_ONE)

    def test_ignore_external_manifest_files(self):
        external = self.move_items_to_external_disk()
        (external / "manifest.json").write_text(json.dumps({"paper_id": PAPER_ONE}))
        self.assertIsNone(self.store.manifest_for_paper_id(PAPER_ONE))

    def test_symlinked_items_keep_pdf_and_analysis_available(self) -> None:
        """符号链接条目保留 PDF 与分析文件可用性"""
        record = self.write_record(PAPER_ONE, "First")
        item_root = Path(record["root"])
        pdf_path = item_root / "paper.pdf"
        analysis_path = item_root / "analysis.md"
        pdf_path.write_bytes(b"%PDF-1.7\nfixture")
        analysis_path.write_text("# Analysis", encoding="utf-8")
        record["files"] = {"pdf": "paper.pdf", "analysis": "analysis.md"}
        metadata.save_manifest(self.root, item_root, record)
        self.move_items_to_external_disk()

        with (
            mock.patch.object(paper_store, "PAPER_STORE", self.store),
            mock.patch.object(paper_store, "ALLOWED_FILE_ROOTS", [self.root]),
        ):
            paper = self.store.manifest_to_paper(record, item_root)
            public = paper_store._paper_public(paper)
            self.assertTrue(public["has_pdf"])
            self.assertTrue(public["has_analysis"])
            for path in (pdf_path, analysis_path):
                self.assertEqual(paper_store._safe_file_path(str(path)), path.resolve())
                self.assertEqual(paper_store._safe_file_path(str(path.resolve())), path.resolve())
            asset, content_type = paper_detail.resolve_asset(PAPER_ONE, "pdf")

        self.assertEqual(asset.read_bytes(), b"%PDF-1.7\nfixture")
        self.assertEqual(content_type, "application/pdf")

    def test_symlinked_items_do_not_allow_neighbor_or_escaped_files(self) -> None:
        """符号链接条目仍拒绝相邻目录与逃逸文件"""
        self.write_record(PAPER_ONE, "First")
        external_items = self.move_items_to_external_disk()
        neighbor = external_items.parent / "private.pdf"
        neighbor.write_bytes(b"%PDF-1.7\nprivate")
        escaped = self.store.items_root / "2026" / PAPER_ONE / "escaped.pdf"
        escaped.symlink_to(neighbor)

        with (
            mock.patch.object(paper_store, "PAPER_STORE", self.store),
            mock.patch.object(paper_store, "ALLOWED_FILE_ROOTS", [self.root]),
        ):
            self.assertIsNone(paper_store._safe_file_path(str(neighbor)))
            self.assertIsNone(paper_store._safe_file_path(str(escaped)))

    def test_paper_id_is_canonical(self) -> None:
        """论文标识校验接受规范格式且拒绝外部私有标识"""
        self.assertEqual(paper_store._validated_paper_id(PAPER_ONE), PAPER_ONE)
        with self.assertRaisesRegex(ValueError, "invalid Paper ID"):
            paper_store._validated_paper_id("provider-specific-id")

    def test_paper_mutations_reject_generic_id_fields(self) -> None:
        """论文修改接口拒绝以通用 id 字段替代专用标识"""
        with self.assertRaisesRegex(ValueError, "paper_id required"):
            paper_resources.delete_paper({"id": PAPER_ONE}, "sample_admin")
        with self.assertRaisesRegex(ValueError, "paper_id required"):
            paper_registration.upload_paper_pdf(
                {"id": PAPER_ONE, "data_bytes": b"%PDF-1.7"},
                "sample_admin",
            )
        with self.assertRaisesRegex(ValueError, "paper collection job id required"):
            paper_collection_jobs.delete_paper_collection_job({"id": "not-a-collection-job"}, "sample_admin")
        with self.assertRaisesRegex(ValueError, "semantic search id required"):
            semantic_search_jobs.delete_search(
                "paper",
                {"id": "search_0123456789ab"},
                "sample_admin",
            )

    def test_scan_preserves_canonical_paper_id_and_resolves_it(self) -> None:
        """论文标识扫描保留规范标识并可解析到页面"""
        record = self.write_record(PAPER_ONE, "First")
        manifest_path = Path(record["root"])

        preview = paper_resources.scan_and_clean_paper_ids(
            paper_root=self.root,
            apply=False,
        )
        self.assertEqual(preview["changed_count"], 0)
        self.assertEqual(preview["invalid_count"], 0)
        applied = paper_resources.scan_and_clean_paper_ids(
            paper_root=self.root,
            apply=True,
        )
        self.assertEqual(applied["changed_count"], 0)

        manifest = self.store.read_manifest(manifest_path)
        self.assertEqual(manifest["paper_id"], PAPER_ONE)
        resolved = paper_resources.resolve_paper_address(
            PAPER_ONE,
            paper_root=self.root,
        )
        self.assertEqual(resolved["paper_id"], PAPER_ONE)
        self.assertEqual(resolved["portal_url"], f"/paper?paper={PAPER_ONE}")

    def test_root_paper_content_reads_the_primary_pdf(self) -> None:
        """论文根资源内容读取主 PDF 并返回正确媒体类型"""
        record = self.write_record(PAPER_ONE, "First")
        item_root = Path(record["root"])
        pdf = b"%PDF-1.7\nprimary paper bytes"
        (item_root / "paper.pdf").write_bytes(pdf)
        manifest_path = item_root
        manifest = self.store.read_manifest(manifest_path)
        manifest["files"] = {"pdf": "paper.pdf"}
        manifest["root"] = str(item_root)
        metadata.save_manifest(self.root, item_root, manifest)

        root = paper_resources.resolve_paper_address(
            PAPER_ONE,
            paper_root=self.root,
        )
        with mock.patch.object(
            paper_resources,
            "PAPER_STORE",
            self.store,
        ):
            content, content_type, resolved = paper_provider._read_content(
                root,
                address=PAPER_ONE,
                max_bytes=1024,
            )

        self.assertEqual(content, pdf)
        self.assertEqual(content_type, "application/pdf")
        self.assertEqual(resolved["relative_path"], "paper.pdf")

    def test_new_paper_uses_unified_id(self) -> None:
        """新论文分配统一格式标识且不附加 resource_id"""
        paper = paper_store._clean_paper({"title": "New Paper"}, actor="sample_admin")
        self.assertRegex(paper["id"], r"^paper_[0-9a-f]{12}$")
        self.assertNotIn("resource_id", paper)

    def test_ref_context_requires_source_paper_id(self) -> None:
        """参考文献上下文要求提供来源 paper_id"""
        with self.assertRaisesRegex(ValueError, "paper_id required"):
            paper_refs._ref_context("ref-1")

class PaperStoreLookupCompatibilityTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = paper_store.PaperStore(self.root)
        self.manifest = {"paper_id": PAPER_ONE, "title": "Registered"}
        self.path = self.root
        self.manifest["root"] = str(self.root)
        metadata.save_manifest(self.store.root, self.root, self.manifest, create=True)
        self.registry = self.enterContext(mock.patch(
            "management_portal.resources.registry_store.get_registry_store"))
        self.registry.return_value.get.return_value = {"directories": [{"path": "registered-location"}]}
        self.located = self.enterContext(mock.patch(
            'management_common.instance.locations.located_path', return_value=str(self.root)))
        self.deleted = self.enterContext(mock.patch(
            'management_portal.resources.directory.registrations.is_deleted', return_value=False))
        self.cleanup = self.enterContext(mock.patch(
            'management_common.directory.cleanup_store.get_directory_cleanup_store'))
        self.cleanup.return_value.pending_at.return_value = False
        self.scan = self.enterContext(mock.patch.object(
            self.store, "manifest_paths", side_effect=AssertionError("unexpected directory scan")))

    def test_registered_hit_does_not_read_legacy_mapping(self) -> None:
        """登记命中直接读目标清单，不读取旧映射或扫描目录。"""
        for allow_scan in (True, False):
            with self.subTest(allow_scan=allow_scan):
                self.assertEqual(self.store.manifest_for_paper_id(
                    PAPER_ONE, allow_scan=allow_scan), (self.path, self.manifest))
        self.registry.return_value.get.assert_called_with("paper", PAPER_ONE)

    def test_deleted_paper_never_reads_registration_or_mapping(self) -> None:
        """已删除条目在任何查询模式均返回缺失。"""
        self.deleted.return_value = True
        for allow_scan in (True, False):
            self.assertIsNone(self.store.paper_by_id(PAPER_ONE, allow_scan=allow_scan))
        self.registry.assert_not_called()
        self.located.assert_not_called()

    def test_stale_registration_never_falls_back(self) -> None:
        """失效登记不回退旧映射，保持删除和目录清理边界。"""
        for failure in ("missing", "pending", "wrong_id"):
            with self.subTest(failure=failure):
                self.cleanup.return_value.pending_at.return_value = failure == "pending"
                result = {"missing": {}, "pending": self.manifest, "wrong_id": {"paper_id": PAPER_TWO}}[failure]
                self.enterContext(mock.patch.object(self.store, "read_manifest", return_value=result))
                for allow_scan in (True, False):
                    self.assertIsNone(self.store.paper_by_id(PAPER_ONE, allow_scan=allow_scan))

    def test_default_lookup_uses_database_without_scan(self) -> None:
        """默认模式通过数据库定位单篇论文。"""
        self.registry.return_value.get.return_value = None
        with mock.patch.object(self.store, "manifest_to_paper", return_value={"id": PAPER_ONE}) as convert:
            self.assertEqual(self.store.paper_by_id(PAPER_ONE), {"id": PAPER_ONE})
            convert.assert_called_once_with(self.manifest, self.path)
        self.scan.assert_not_called()
        self.scan.reset_mock()
        self.assertEqual(self.store.paper_by_id(PAPER_ONE, allow_scan=False)["id"], PAPER_ONE)
        self.scan.assert_not_called()


if __name__ == "__main__":
    unittest.main()
