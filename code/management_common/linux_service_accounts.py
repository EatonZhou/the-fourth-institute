"""Manifest contract for Linux service identities. This module makes no host changes."""
from __future__ import annotations

import re

_ORIGINS = {'portal', 'distribution', 'manual', 'unknown'}
_SCOPES = {'paths', 'credentials', 'supplementary_groups', 'sockets', 'state_directories'}


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and all(ord(c) >= 32 for c in value)


def _account_id(value):
    return type(value) is int and value >= 0


def _principal(row):
    if (not _text(row['account']) or not _account_id(row['uid'])
            or not _account_id(row['gid']) or not isinstance(row['origin'], str) or row['origin'] not in _ORIGINS
            or not _text(row['creation_ref'])):
        raise ValueError('Invalid persistent Linux service identity')


def validate(manifest):
    settings = manifest.document['services'].get('linux_accounts')
    if 'linux_accounts' not in manifest.document['services']:
        return
    if not isinstance(settings, dict) or set(settings) != {'default', 'host_units'}:
        raise ValueError('linux_accounts requires default and host_units')
    default = settings['default']
    if default is not None:
        fields = {'account', 'uid', 'gid', 'origin', 'creation_ref', 'owner', 'approval_ref'}
        if not isinstance(default, dict) or set(default) != fields:
            raise ValueError('Invalid default Linux service account record')
        _principal(default)
        if default['uid'] == 0 or not all(_text(default[k]) for k in ('owner', 'approval_ref')):
            raise ValueError('Default Linux service account must be non-root and have an owner and approval reference')
    rows = settings['host_units']
    if not isinstance(rows, dict):
        raise ValueError('Linux host_units must be a map from system unit name to inventory record')
    for unit, row in rows.items():
        if not isinstance(unit, str) or not re.fullmatch(r'[A-Za-z0-9_.:@-]+\.(service|socket)', unit):
            raise ValueError('Invalid Linux host unit name')
        common = {'kind', 'purpose', 'owner', 'approval_ref', 'config_sha256', 'access', 'retirement_ref'}
        if not isinstance(row, dict) or not common <= row.keys():
            raise ValueError(f'Incomplete Linux account inventory for {unit}')
        if row['kind'] == 'persistent':
            if set(row) != common | {'account', 'uid', 'gid', 'origin', 'creation_ref'}:
                raise ValueError(f'Linux unit {unit} requires one persistent identity record')
            _principal(row)
        elif row['kind'] == 'dynamic':
            if (set(row) != common | {'origin', 'creation_ref'} or not isinstance(row['origin'], str)
                    or row['origin'] not in _ORIGINS or not _text(row['creation_ref'])):
                raise ValueError(f'Linux DynamicUser unit {unit} requires provenance and no runtime UID/GID')
        else:
            raise ValueError(f'Invalid Linux account kind for {unit}')
        if any(not _text(row[k]) for k in ('purpose', 'owner', 'approval_ref', 'retirement_ref')):
            raise ValueError(f'Linux unit {unit} requires purpose, owner, approval and retirement references')
        if not isinstance(row['config_sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', row['config_sha256']):
            raise ValueError(f'Invalid Linux unit configuration digest for {unit}')
        access = row['access']
        if (not isinstance(access, dict) or set(access) != _SCOPES
                or any(not isinstance(values, list) or not all(_text(v) for v in values) for values in access.values())):
            raise ValueError(f'Linux unit {unit} requires explicit path, credential, group, socket and state-directory scopes')


def default_record():
    """Enrollment by the operator of a newly created, unprivileged user instance."""
    import os
    import pwd

    principal = pwd.getpwuid(os.geteuid())
    if principal.pw_uid == 0:
        raise ValueError('Create a Linux instance as its approved non-root service user')
    return {'account': principal.pw_name, 'uid': principal.pw_uid, 'gid': principal.pw_gid,
            'origin': 'unknown', 'creation_ref': 'existing NSS identity at installation',
            'owner': principal.pw_name, 'approval_ref': 'instance installation by the default host account'}


def settings(manifest):
    return manifest.document['services'].get('linux_accounts') or {'default': None, 'host_units': {}}


def verify_operator(manifest):
    """User units inherit the user manager; they cannot select another identity."""
    approved = settings(manifest)['default']
    if approved is None:
        return
    current = default_record()
    if any(approved[key] != current[key] for key in ('account', 'uid', 'gid')):
        raise ValueError('Linux user unit manager must be reached as the approved instance account (name, UID and GID)')


def inspect_host_units(manifest):
    """Compare deployment evidence without performing privileged changes."""
    import grp
    import hashlib
    from pathlib import Path
    import pwd
    import shlex
    import subprocess

    fields = ('LoadState', 'NeedDaemonReload', 'FragmentPath', 'DropInPaths', 'User', 'Group',
              'DynamicUser', 'SupplementaryGroups', 'SocketUser', 'SocketGroup', 'SocketMode',
              'Listen', 'StateDirectory', 'RuntimeDirectory')
    findings = {}
    for unit, row in settings(manifest)['host_units'].items():
        if '@.' in unit:
            findings[unit] = {'status': 'review_required', 'reason': 'audit template and concrete deployed instance'}
            continue
        try:
            result = subprocess.run(['systemctl', 'show', '--property=' + ','.join(fields), '--', unit],
                                    capture_output=True, text=True, check=True, timeout=10)
            values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
            if values.get('LoadState') != 'loaded' or values.get('NeedDaemonReload') != 'no':
                raise ValueError('unit absent or manager reload pending')
            paths = [values['FragmentPath'], *shlex.split(values.get('DropInPaths', ''))]
            digest = hashlib.sha256()
            for path in paths:
                body = Path(path).read_bytes()
                digest.update(len(body).to_bytes(8, 'big'))
                digest.update(body)
            if digest.hexdigest() != row['config_sha256']:
                raise ValueError('unit or drop-in configuration digest differs')
            dynamic = values.get('DynamicUser') == 'yes'
            if dynamic != (row['kind'] == 'dynamic'):
                raise ValueError('effective DynamicUser differs')
            if not dynamic:
                is_socket = unit.endswith('.socket')
                user = values.get('SocketUser' if is_socket else 'User') or 'root'
                group = values.get('SocketGroup' if is_socket else 'Group')
                principal = pwd.getpwuid(int(user)) if user.isdecimal() else pwd.getpwnam(user)
                gid = (int(group) if group.isdecimal() else grp.getgrnam(group).gr_gid) if group else principal.pw_gid
                if (principal.pw_name, principal.pw_uid, gid) != (row['account'], row['uid'], row['gid']):
                    raise ValueError('effective account, UID or GID differs')
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
            findings[unit] = {'status': 'unverified', 'reason': str(exc)}
        else:
            findings[unit] = {'status': 'host_access_review_required',
                              'observed': {k: values.get(k, '') for k in fields[4:]},
                              'declared_access': row['access']}
    return findings
