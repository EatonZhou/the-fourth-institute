"""仓库重排使用的路径扫描工具验证。

:module: operations.test-framework
:aspects: architecture-conformance
:design: decision_13e1a748cf04
:risk: no-external-side-effects
"""
from pathlib import Path

from scripts.scan_portal_moved_paths import read_mapping, scan


def test_moved_path_scan_detects_dotted_and_filesystem_references(tmp_path):
    """路径扫描器覆盖 Python、配置和 systemd 文本，并识别命名边界。"""
    mapping = tmp_path / "mapping.txt"
    mapping.write_text('management_portal/example_source.py -> management_portal/example/moved.py\n')
    sources = {
        "consumer.py": (
            "import management_portal.example_source\npatch('management_portal.example_source.FEATURES')\nimport_module('management_portal.example_source')\nload('management_portal.example_source:FEATURES')\nimport management_portal.example_source_extra\nfrom management_portal import example_source\n"
        ),
        "modules.yaml": 'code_paths: ["management_portal/example_source.py"]\n',
        "launcher.service": "ExecStart=/code/management_portal/example_source.py\n",
    }
    for name, content in sources.items():
        (tmp_path / name).write_text(content)
    hits = scan(tmp_path, read_mapping(mapping), map(Path, sources))
    assert {(item["file"], item["line"]) for item in hits} == {
        ("consumer.py", 1), ("consumer.py", 2), ("consumer.py", 3), ("consumer.py", 4),
        ("consumer.py", 6), ("modules.yaml", 1), ("launcher.service", 1),
    }
