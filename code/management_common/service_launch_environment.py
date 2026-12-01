"""Environment and process identity shared by native service controllers."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys

from management_common import code_environment
from management_common.instance.manifest import InstanceManifest
from management_common.runtime_configuration import launch_environment
from management_common.secret_environment import secret_environment
from management_common.service.components import BUILD_IDENTITY_COMPONENTS


def record_dev_web_start(instance: InstanceManifest, build_id: str) -> None:
    """Record the launcher's revision once the Dev Web listener has started."""
    from management_common.file.permissions import atomic_write_private_bytes
    from management_common.process.observation import process_identity

    match = re.fullmatch(r'dev-([0-9a-f]{12})', build_id)
    if not instance.development_enabled or not match:
        return
    code = instance.code_root('dev').resolve()
    try:
        commit = subprocess.check_output(
            ['git', 'rev-parse', '--verify', match[1] + '^{commit}'],
            cwd=code, stderr=subprocess.DEVNULL, text=True, timeout=10,
        ).strip()
        if not commit.startswith(match[1]):
            return
        receipt = {'commit': commit, 'code_root': str(code), 'process': process_identity()}
        atomic_write_private_bytes(instance.deployment_runtime('dev') / 'web-start.json',
                                   json.dumps(receipt).encode('utf-8'))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        logging.getLogger(__name__).warning('Could not record Dev Web launch revision', exc_info=True)


def active_dev_web_commit(instance: InstanceManifest) -> str:
    """Read the local launch receipt for this instance and source directory."""
    from management_common.file.permissions import read_private_bytes
    from management_common.process.observation import process_is_alive

    if not instance.development_enabled:
        return ''
    try:
        receipt = json.loads(read_private_bytes(instance.deployment_runtime('dev') / 'web-start.json'))
        if not isinstance(receipt, dict) or receipt.get('code_root') != str(instance.code_root('dev').resolve()):
            return ''
        commit, process = receipt.get('commit'), receipt.get('process')
        if not isinstance(commit, str) or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', commit):
            return ''
        if isinstance(process, dict) and process.get('pid') and process_is_alive(process):
            return commit
    except (OSError, ValueError):
        pass
    return ''


def build_identity(instance: InstanceManifest, component: str) -> str:
    """The code identity a process reports, read when it starts (decision_99bb5dc0f96b).

    Activation writes the Release identity into the deployment runtime before it
    restarts the affected components; Dev Web reports the Dev worktree HEAD.
    """
    if component == 'dev-web':
        if not instance.development_enabled:
            return ''
        try:
            result = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=instance.code_root('dev'),
                                    capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ''
        return 'dev-' + result.stdout.strip()[:12] if result.returncode == 0 and result.stdout.strip() else ''
    if component not in BUILD_IDENTITY_COMPONENTS:
        return ''
    try:
        lines = (instance.deployment_runtime('release') / 'generation.env').read_text(encoding='utf-8').splitlines()
    except OSError:
        return ''
    for line in lines:
        name, separator, value = line.partition('=')
        if separator and name.strip() == 'PORTAL_BUILD_ID':
            return value.strip()
    return ''


def clean_environment(instance: InstanceManifest, *, component: str = '', postgres: bool = False) -> dict[str, str]:
    """Keep the OS user environment and select exactly one instance.

    Transport/process roles are launch policy. Paths and dependency locations are
    obtained from the manifest and code, never inherited from another instance.
    """
    allowed = {'HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'TMPDIR', 'TEMP', 'TMP',
               'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT',
               'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'PROCESSOR_ARCHITECTURE',
               'PROCESSOR_ARCHITEW6432', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}
    env = {k: v for k, v in os.environ.items() if k in allowed or k.startswith('LC_')}
    temporary = str(instance.directory('runtime') / 'tmp')
    env.update(TMPDIR=temporary, TEMP=temporary, TMP=temporary)
    env.update(PORTAL_INSTANCE_ROOT=str(instance.root), PYTHONNOUSERSITE='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
    if component:
        env.update(launch_environment(instance, component))
        build_id = build_identity(instance, component)
        if build_id:
            env['PORTAL_BUILD_ID'] = build_id
    if postgres:
        library = instance.document['dependencies']['postgres']['lib']
        if os.name == 'nt':
            env['PATH'] = library + os.pathsep + env.get('PATH', '')
        else:
            env['DYLD_LIBRARY_PATH' if sys.platform == 'darwin' else 'LD_LIBRARY_PATH'] = library
        return env
    if component != 'nats':
        node = code_environment.native_binary(instance.service_code(component) if component else instance.code_root(), 'node')
        env['PATH'] = str(node.parent) + os.pathsep + env.get('PATH', '')
        if os.name == 'nt':
            git = code_environment.native_binary(instance.service_code(component) if component else instance.code_root(), 'git')
            env['PATH'] = str(git.parent) + os.pathsep + env['PATH']
    # Private environment values are read at process startup, not written into
    # user units or public configuration. They are never returned by status APIs.
    database = instance.directory('secrets') / 'postgres.env'
    if database.is_file():
        env.update(secret_environment(instance, 'postgres.env'))
    from management_common.portal import network as portal_network
    provider_component = component.split('@', 1)[0] in {
        'claude', 'claude-code', 'claude-account', 'codex-app-server', 'kimi', 'kimi-code',
        'kimi-account', 'worker', 'execution', 'web', 'dev-web', 'ai-socket-relay',
    }
    if provider_component:
        env = portal_network.host_routed_environment(env)
    else:
        proxies = portal_network.saved_proxy_environment(instance)
        if proxies == {}:
            env[portal_network.PROVIDER_EGRESS_ENV] = 'tunnel'
            env = portal_network.host_routed_environment(env)
        else:
            env.update(portal_network.inherited_proxy_environment(instance) if proxies is None else proxies)
    env['PORTAL_URL'] = instance.internal_web_origin()
    return env
