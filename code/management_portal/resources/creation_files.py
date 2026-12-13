"""Filesystem ownership checks shared by ordinary creation and Git worktree creation."""
from management_common.owned_path_deletion import remove_path
from management_common.filesystem_paths import filesystem_path


def _identity(path):
    info = filesystem_path(path).lstat()
    if filesystem_path(path).is_symlink():
        raise FileExistsError('Creation path is a symbolic link: ' + str(path))
    return [info.st_dev, info.st_ino]


def _check_parents(path):
    for parent in path.parents:
        if filesystem_path(parent).is_symlink():
            raise FileExistsError('Creation parent was redirected: ' + str(parent))


def _assert_identity(path, expected):
    _check_parents(path)
    if not expected or _identity(path) != expected:
        raise FileExistsError('Creation path was replaced: ' + str(path))


def _remove_owned(path, identity):
    # Do not hand an inode claim to the generic path-only cleanup queue: the
    # path can be replaced before that worker executes it. Creation retains
    # both the claim and reservation until its own deletion succeeds.
    _check_parents(path)
    if identity is None:
        if filesystem_path(path).exists() or filesystem_path(path).is_symlink():
            raise FileExistsError('Creation path has no ownership proof: ' + str(path))
        return
    # A missing public path may already have been claimed before interruption.
    # The deletion owner must recover that persisted effect before completion.
    remove_path(path, identity=identity)
