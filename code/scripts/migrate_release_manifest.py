"""Convert one explicitly selected, offline owner document. Default to preview."""
import argparse
from copy import deepcopy
import json
import os
import re
from pathlib import Path
import shutil
import stat
import tempfile


if __package__:
    from .release_text_types import convert_text
    from .release_report_types import convert_report
    from .release_type_fields import release_fields
else:
    from release_text_types import convert_text
    from release_report_types import convert_report
    from release_type_fields import release_fields


def convert(name, document):
    value = deepcopy(document)
    if not isinstance(value, dict):
        raise ValueError('Expected an owner document')
    if (value.get('schema') in ('lineage-folder-v3', 'lineage-folder')
            and isinstance(value.get('lineage_id'), str)
            and re.fullmatch(r'lineage_[0-9a-f]{12}', value['lineage_id'])):
        value['schema'] = 'lineage-folder'
        return value
    if (value.get('schema') in ('tfi.resident.v6', 'tfi.resident', 'tfi.resident-execution.v1', 'tfi.resident-execution')
            and isinstance(value.get('resident_id'), str)
            and re.fullmatch(r'resident_[0-9a-f]{12}', value['resident_id'])):
        value['schema'] = value['schema'].split('.v', 1)[0]
        if value.get('folder_schema') == 'lineage-folder-v3':
            value['folder_schema'] = 'lineage-folder'
        return value
    if convert_report(value):
        return value
    if name == 'instance.json':
        if not {'instance_id', 'deployments'} <= value.keys():
            raise ValueError('Expected an instance manifest')
        expected = {'tfi.instance.v1', 'tfi.instance'}
        current = 'tfi.instance'
    elif name == 'fixture.json':
        if set(value) != {'schema', 'projects', 'knowledge_project', 'knowledge', 'examples'}:
            raise ValueError('Expected a seed source fixture')
        expected = {'tfi.minimal-seed-source.v1', 'tfi.minimal-seed-source.v2', 'tfi.minimal-seed-source'}
        current = 'tfi.minimal-seed-source'
        if value['schema'] == 'tfi.minimal-seed-source.v1':
            for row in value['knowledge'] + value['examples']:
                del row['sha256']
    elif name == 'manifest.json' and value.get('schema') in ('tfi.instance-seed', 'tfi.instance-seed.v1'):
        if not isinstance(value.get('inventory'), list) or not isinstance(value.get('engineering'), dict):
            raise ValueError('Expected a generated seed inventory and engineering manifest')
        engineering = value['engineering']
        if engineering.get('schema') not in ('tfi.release-engineering', 'tfi.release-engineering.v1'):
            raise ValueError('Unexpected seed engineering document')
        engineering['schema'] = 'tfi.release-engineering'
        release_fields(engineering)
        expected = {'tfi.instance-seed.v1', 'tfi.instance-seed'}
        current = 'tfi.instance-seed'
    elif name == 'draft.json' and {'upload_id', 'actor', 'status', 'filename'} <= value.keys():
        current = 'tfi.paper_registration_draft'
        expected = {current, current + '.v1'}
    elif re.fullmatch(r'[a-f0-9]{64}\.json', name) and set(value) == {'schema', 'route', 'thread', 'filename'}:
        current = 'tfi.codex-thread-context'
        expected = {current, current + '.v1'}
    else:
        raise ValueError('Unsupported file name or document structure')
    if value.get('schema') not in expected:
        raise ValueError('Unrecognized manifest schema')
    value['schema'] = current
    return value


def encoded_document(name, original):
    if name.endswith(('.md', '.jsonl', '.yaml')):
        return convert_text(name, original)
    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('Duplicate JSON field')
        return result
    before = json.loads(original, object_pairs_hook=unique_pairs)
    after = convert(name, before)
    if after == before:
        return original
    return (json.dumps(after, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def migrate(path, *, apply=False):
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError('Expected a regular, singly linked manifest')
    original = path.read_bytes()
    after = encoded_document(path.name, original)
    if after == original:
        return False
    if encoded_document(path.name, after) != after:
        raise ValueError('Converted manifest is not stable on replay')
    if apply:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '-')
        temp = Path(name)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(after)
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == 'posix' and (temp.stat().st_uid, temp.stat().st_gid) != (metadata.st_uid, metadata.st_gid):
                os.chown(temp, metadata.st_uid, metadata.st_gid)
            shutil.copystat(path, temp, follow_symlinks=False)
            if os.name == 'posix':
                if stat.S_IMODE(temp.stat().st_mode) != stat.S_IMODE(metadata.st_mode):
                    raise ValueError('File mode differs after copying metadata')
                if hasattr(os, 'listxattr'):
                    def attributes(file):
                        return {name: os.getxattr(file, name) for name in os.listxattr(file)}
                    if attributes(path) != attributes(temp):
                        raise ValueError('Extended permissions or file attributes differ')
            if not os.path.samestat(metadata, path.lstat()) or path.read_bytes() != original:
                raise ValueError('Manifest changed during maintenance')
            if os.name == 'nt':
                import ctypes
                if not ctypes.windll.kernel32.ReplaceFileW(str(path), str(temp), None, 0, None, None):
                    raise ctypes.WinError()
            else:
                os.replace(temp, path)
            if path.read_bytes() != after:
                raise ValueError('Manifest readback differs')
        finally:
            temp.unlink(missing_ok=True)
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps({'changed': migrate(args.path, apply=args.apply), 'apply': args.apply}))
