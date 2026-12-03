"""Register fixture directories before handing them to background workers."""
from __future__ import annotations

import json
import os
import tempfile
import re
from pathlib import Path
from uuid import uuid4

from management_portal.runtime.shared_state import atomic_replace_json
from . import tau_fixture_paths


def prepare_workspace(root: Path, directory: Path, resident_id: str, *, instruction, wall_project=False):
    """Use the case Resident's authenticated ISA and original binding request.

    Its allocation scope records the Workspace before a WALL background job
    reuses the directory. The binding grants no Workspace mutation permission.
    """
    content = tau_fixture_paths.inspect_content(root)
    if content is None:
        raise ValueError('A framework content fixture receipt is required')
    directory = Path(directory)
    if directory.is_symlink() or not directory.resolve(strict=True).is_relative_to(content):
        raise ValueError('Workspace directory is outside this content fixture')
    if wall_project and directory.resolve() == content:
        # WALL's fixture owner discovers projects strictly below the content root.
        raise ValueError('Create the WALL engineering directory in a child of fixture_dir before binding')
    if not directory.is_dir() or not re.fullmatch(r'resident_[0-9a-f]{12}', resident_id):
        raise ValueError('Expected a fixture directory and exact Resident')
    path = Path(root) / 'fixture-workspaces.json'
    if path.is_symlink():
        raise ValueError('Workspace request journal cannot be a symlink')
    state = json.loads(path.read_text()) if path.exists() else {}
    directory = str(directory.resolve())
    request = state.get(directory)
    arguments = {'resident_id': resident_id, 'path': directory}
    if request and request['arguments'] != arguments:
        raise ValueError('Resume the original Workspace binding identity')
    if request is None:
        request = {'arguments': arguments, 'key': 'tau-workspace:' + uuid4().hex}
        state[directory] = request
        atomic_replace_json(path, state)
    if 'receipt' not in request:
        result = instruction('BindWorkspace', arguments, key=request['key'])
        receipt = result['binding']
        # BindWorkspace resolves the submitted path before returning this binding.
        # The authenticated response may omit the host path for this caller.
        valid_directory = (receipt['path'] == directory if 'path' in receipt else
                           receipt.get('exists') is True and receipt.get('is_dir') is True)
        if (not valid_directory
                or not re.fullmatch(r'workspace_[0-9a-f]{12}', receipt.get('workspace_id', ''))):
            raise ValueError('Workspace binding receipt does not match this fixture')
        request['receipt'] = {**receipt, **{key: result[key] for key in
            ('workspace_document_pending', 'operation_id') if key in result}}
        atomic_replace_json(path, state)
    return request['receipt']


def prepare_home_document(root: Path, resident_id: str, *, instruction):
    """Provide a disposable Home preview target; the browser still checks its own ACL."""
    content = tau_fixture_paths.inspect_content(root)
    if content is None:
        raise ValueError('A framework content fixture receipt is required')
    directory = content / 'home-document'
    directory.mkdir(mode=0o700, exist_ok=True)
    binding = prepare_workspace(root, directory, resident_id, instruction=instruction)
    document = directory / '展示笔记.txt'
    # Publish a complete seed once. A resumed setup never replaces a user's edit.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory) as seed:
        seed.write('展示笔记\n\n' + '\n'.join(
            f'第 {line} 段：阅读后在此处记录修订。' for line in range(1, 81)) + '\n')
        seed.flush()
        try:
            os.link(seed.name, document)
        except FileExistsError:
            if document.is_symlink() or not document.is_file():
                raise ValueError('Home fixture document must be a regular file')
    return {'workspace_id': binding['workspace_id'],
            'address': binding['workspace_id'] + '/file/' + document.name,
            'directory': str(directory)}
