"""Named instruction discovery does not load the provider that executes it.

:module: isa.instructions
:design: decision_ad3e21094f14
"""
import subprocess
import sys
import textwrap


def test_knowledge_action_discovery_without_provider_runtime():
    result = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        import importlib.abc
        import sys

        class NoKnowledgeRuntime(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'management_portal.resources.providers.knowledge':
                    raise AssertionError('Instruction discovery imported the Knowledge runtime')

        sys.meta_path.insert(0, NoKnowledgeRuntime())
        from management_portal.hatg.catalog import declaration
        create = declaration('CreateKnowledgeFile')
        assert create.mutates
        assert [p.name for p in create.parameters] == ['resource_id', 'filename', 'text', 'expected_version']
        assert create.target == 'resource_id'
        from management_common.knowledge_resource_types import MARKDOWN_REGISTERABLE_RESOURCE_TYPES
        assert 'decision' in MARKDOWN_REGISTERABLE_RESOURCE_TYPES
        assert 'skill' not in MARKDOWN_REGISTERABLE_RESOURCE_TYPES
        assert 'experiment' not in MARKDOWN_REGISTERABLE_RESOURCE_TYPES
    """)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
