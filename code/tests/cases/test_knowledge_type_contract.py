"""Named instruction discovery does not load the provider that executes it.

:module: isa.instructions
:design: decision_ad3e21094f14
"""
import subprocess
import sys
import textwrap


def test_knowledge_action_discovery_without_provider_runtime():
    result = subprocess.run([sys.executable, "-c", textwrap.dedent("\n        import importlib.abc\n        import sys\n\n        class NoKnowledgeRuntime(importlib.abc.MetaPathFinder):\n            def find_spec(self, fullname, path=None, target=None):\n                if fullname == 'management_portal.resources.providers.knowledge':\n                    raise AssertionError('Instruction discovery imported the Knowledge runtime')\n\n        sys.meta_path.insert(0, NoKnowledgeRuntime())\n        from management_portal.hatg.catalog import declaration\n        create = declaration('CreateKnowledgeFile')\n        assert create.mutates\n        assert [p.name for p in create.parameters] == ['resource_id', 'filename', 'text', 'expected_version']\n        assert create.target == 'resource_id'\n        from management_common.knowledge.resource_types import MARKDOWN_REGISTERABLE_RESOURCE_TYPES\n        assert 'decision' in MARKDOWN_REGISTERABLE_RESOURCE_TYPES\n        assert 'skill' not in MARKDOWN_REGISTERABLE_RESOURCE_TYPES\n        assert 'experiment' not in MARKDOWN_REGISTERABLE_RESOURCE_TYPES\n    ")], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
