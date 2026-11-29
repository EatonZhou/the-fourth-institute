"""仓库重排前的导入边界基线与路径扫描工具验证。

:module: operations.test-framework
:aspects: architecture-conformance
:design: decision_13e1a748cf04
:risk: no-external-side-effects
"""
import hashlib
import json
from pathlib import Path

import yaml

from scripts.check_portal_architecture import Repository, layering_report
from scripts.scan_portal_moved_paths import read_mapping, scan


ROOT = Path(__file__).resolve().parents[2]


def test_observe_architecture_layering(record_property):
    """记录含延迟导入的分层与环问题，供仓库重排后逐项比较。"""
    mapping = yaml.safe_load((ROOT / "architecture/modules.yaml").read_text(encoding="utf-8"))
    report = layering_report(Repository(ROOT), mapping)
    inventory = report["source_inventory"]
    indexed = {entry["path"]: entry["sha256"] for entry in inventory["files"]}
    for relative in ("management_portal/portal_features.py", "management_common/code_environment.py"):
        assert indexed[relative] == hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
    record_property("architecture_layering_sources", json.dumps(inventory, sort_keys=True))
    record_property("architecture_layering_counts", json.dumps(report["counts"], sort_keys=True))


def test_moved_path_scan_detects_dotted_and_filesystem_references(tmp_path):
    """路径扫描器覆盖 Python、配置和 systemd 文本，并识别命名边界。"""
    mapping = tmp_path / "mapping.txt"
    mapping.write_text("management_portal/portal_features.py -> management_portal/core/features.py\n")
    sources = {
        "consumer.py": (
            "import management_portal.portal_features\n"
            "patch('management_portal.portal_features.FEATURES')\n"
            "import_module('management_portal.portal_features')\n"
            "load('management_portal.portal_features:FEATURES')\n"
            "import management_portal.portal_features_extra\n"
            "from management_portal import portal_features\n"
        ),
        "modules.yaml": 'code_paths: ["management_portal/portal_features.py"]\n',
        "launcher.service": "ExecStart=/code/management_portal/portal_features.py\n",
    }
    for name, content in sources.items():
        (tmp_path / name).write_text(content)
    hits = scan(tmp_path, read_mapping(mapping), map(Path, sources))
    assert {(item["file"], item["line"]) for item in hits} == {
        ("consumer.py", 1), ("consumer.py", 2), ("consumer.py", 3), ("consumer.py", 4),
        ("consumer.py", 6), ("modules.yaml", 1), ("launcher.service", 1),
    }
