"""Pinned Article tools in the program's dependencies directory on all platforms."""
from pathlib import Path

TEX_VERSION = '2026.10'
TEXLAB_VERSION = '5.26.0'
DEPENDENCIES_ROOT = Path(__file__).resolve().parents[2] / 'dependencies' / 'article'


def tool_home(home=None):
    return Path(home) if home is not None else DEPENDENCIES_ROOT


def tinytex_root(home=None):
    return tool_home(home) / ('tinytex-' + TEX_VERSION)


def tinytex_bin_dirs(home=None):
    return tuple(sorted(path for path in (tinytex_root(home) / 'bin').glob('*') if path.is_dir()))


def texlab_bin(home=None, *, version=TEXLAB_VERSION):
    return tool_home(home) / ('texlab-' + version) / 'bin'
