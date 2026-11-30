"""Service launch policy for one validated instance, independent of installers."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from management_common import code_environment
from management_common.instance.manifest import InstanceManifest, load
from management_common.service.components import MODULES
from management_common.service_launch_environment import clean_environment


def component_command(instance: InstanceManifest, component: str) -> tuple[list[str], dict[str, str]]:
    code = instance.service_code(component)
    env = clean_environment(instance, component=component, postgres=component == 'postgres')
    from management_common import loaded_modules
    env[loaded_modules.DIRECTORY_ENV] = str(loaded_modules.directory(instance.root))
    env[loaded_modules.COMPONENT_ENV] = component
    if component == 'postgres':
        binary = Path(instance.document['dependencies']['postgres']['bin']) / ('postgres.exe' if os.name == 'nt' else 'postgres')
        command = [str(binary), '-D', str(instance.directory('database')),
                   '-p', str(instance.document['network']['postgres_port']), '-c', 'max_connections=200']
        command += ['-c', 'listen_addresses=127.0.0.1'] if os.name == 'nt' else ['-k', str(instance.directory('runtime') / 's'), '-c', 'listen_addresses=']
        return command, env
    if component == 'nats':
        return [str(code_environment.native_binary(code, 'nats')), '-a', '127.0.0.1', '-p', str(instance.document['network']['nats_port'])], env
    if (component in {'claude', 'claude-code'} or component.startswith('claude-account@')):
        runtime = code_environment.provider_entry('claude_runtime_current', instance)
        from management_portal.execution.providers.claude_runtime import release_sdk
        package = code_environment.selected_provider_entry(instance, component, 'claude_app_server_current').resolve()
        runtime = release_sdk(package, runtime)
        executable = runtime / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        if not executable.is_file() or not (package / 'management_portal/execution/providers/claude_code_daemon.py').is_file():
            raise FileNotFoundError('Prepare the Claude SDK and app-server package before startup')
        command = [str(executable), '-m', 'management_portal.execution.providers.claude_code_daemon']
        if (package / 'SDK_DIRECTORY').is_file():
            # Bind module lookup and interpreter to the same immutable selection.
            command = [str(executable), '-I', '-B', '-c',
                       "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('management_portal.execution.providers.claude_code_daemon',run_name='__main__')",
                       str(package)]
        if component.startswith('claude-account@'):
            from management_portal.execution.providers.claude_code_client import account_socket
            route = component.partition('@')[2]
            env['PORTAL_CLAUDE_CODE_PROVIDER_PROFILE'] = route
            command.extend(['--socket', str(account_socket(instance, route))])
        return command, env
    python = str(code_environment.runtime_python(code))
    program = instance.service_program(component)
    if program is not None:
        entrypoint = instance.resolve(program['entrypoint'])
        if not entrypoint.is_file() or not working_directory(instance, component).is_dir():
            raise FileNotFoundError('Registered service program or working directory is unavailable')
        env['PYTHONPATH'] = os.pathsep.join((str(code), str(entrypoint.parent)))
        return [python, str(entrypoint), *program['arguments']], env
    if component.startswith('antigravity-account@'):
        from management_common.provider.account_paths import validate_identity
        account_id = validate_identity(component.partition('@')[2])
        return [python, '-m', 'management_portal.execution.providers.antigravity_account_server', '--account-id', account_id], env
    if component.startswith('kimi-account@'):
        from management_common.provider.account_paths import validate_identity, registered_home
        from management_portal.execution.providers.kimi_account_runtime import account_for_route
        from management_portal.execution.providers.kimi_code_server import DEFAULT_BINARY
        account_id = validate_identity(component.partition('@')[2])
        env['KIMI_CODE_HOME'] = str(registered_home(account_for_route(account_id)))
        return [python, '-m', 'management_portal.execution.providers.kimi_code_server', '--account-id', account_id,
                '--binary', str(DEFAULT_BINARY), '--port', str(instance.listener(component)['port']),
                '--supervised'], env
    if component.startswith('codex-app-server@'):
        from management_common.provider.account_paths import validate_identity
        account = validate_identity(component.partition('@')[2])
        binary = code_environment.selected_provider_entry(instance, component, 'codex_binary')
        if os.name == 'nt':
            binary /= 'codex.cmd'
        if not binary.is_file():
            raise FileNotFoundError('Prepare the Codex runtime before startup')
        return [python, '-m', 'management_portal.execution.providers.codex_app_server_host',
                '--socket', str(instance.directory('runtime') / 's' / f'codex-{account}.sock'),
                '--binary', str(binary), '--account-id', account], env
    if component in {'web', 'dev-web'}:
        deployment = 'dev' if component == 'dev-web' else 'release'
        return [python, '-m', 'management_portal.web.web_server', '--host', ('127.0.0.1' if len(instance.deployments) > 1 else instance.document['network']['bind']),
                '--port', str(instance.deployments[deployment]['web_port'])], env
    try:
        module = MODULES[component]
    except KeyError:
        raise ValueError(f'No launcher registered for instance component: {component}') from None
    return [python, '-m', module], env


def prepare_runtime(instance: InstanceManifest) -> None:
    for name in ('s', 'tmp'):
        path = instance.directory('runtime') / name
        if path.is_symlink():
            raise ValueError('Instance runtime subdirectory cannot be redirected')
        path.mkdir(parents=True, exist_ok=True, mode=0o700)


def working_directory(instance: InstanceManifest, component: str) -> Path:
    program = instance.service_program(component)
    if program is not None:
        return instance.resolve(program['working_directory'])
    return (code_environment.provider_entry('claude_app_server_current', instance)
            if (component in {'claude', 'claude-code'} or component.startswith('claude-account@')) else instance.service_code(component))


def launch(root: Path, component: str) -> None:
    instance = load(root)
    prepare_runtime(instance)
    command, environment = component_command(instance, component)
    os.chdir(working_directory(instance, component))
    os.execve(command[0], command, environment)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--component', required=True)
    args = parser.parse_args()
    launch(load().root, args.component)


if __name__ == '__main__':
    main()
