"""发行测试读取固定来源，不修饰损坏的 inventory。

:module: operations.deployment
:design: decision_d88306d0bd17
:profiles: local.fixture
:risk: no-external-side-effects
"""
import pytest
import subprocess
from unittest.mock import patch

from tests.fixtures.published_seed import published_seed


def test_git_snapshot_rejects_tracked_seed_without_source(tmp_path):
    seed = tmp_path / 'instance/example_instance/seed'
    seed.mkdir(parents=True)
    (seed / 'manifest.json').write_text('{}')
    subprocess.run(['git', 'init', '-q'], cwd=tmp_path, check=True)
    subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)
    subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                    'commit', '-qm', 'tracked output'], cwd=tmp_path, check=True)
    with patch.dict('os.environ', {'TFI_EXAMPLE_SEED': ''}), pytest.raises(ValueError, match='must not be committed'):
        with published_seed(tmp_path):
            pass


def test_explicit_candidate_is_used_without_repair(tmp_path):
    candidate = tmp_path / 'candidate'
    candidate.mkdir()
    (candidate / 'manifest.json').write_text('invalid json')
    with patch.dict('os.environ', {'TFI_EXAMPLE_SEED': str(candidate)}), published_seed(tmp_path) as seed:
        assert seed == candidate
        assert (seed / 'manifest.json').read_text() == 'invalid json'
