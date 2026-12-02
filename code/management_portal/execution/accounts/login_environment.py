"""Minimal native login process environment for a registered provider."""
import os
from pathlib import Path
import subprocess
import sys

from .paths import account_home
from ..providers.account_operations import login_profile


def local_login_environment(provider, account_id):
    """The login environment without a network route, for logins that stay on this host."""
    # Do not inherit API keys, cloud credentials, another account's home or session.
    if sys.platform not in {'linux', 'darwin', 'win32'}:
        raise NotImplementedError(f'Unsupported login platform: {sys.platform}')
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(Path.home()), "LANG": "C.UTF-8",
           "NO_COLOR": "1"}
    if instance_root := os.environ.get("PORTAL_INSTANCE_ROOT"):
        env["PORTAL_INSTANCE_ROOT"] = instance_root
    if sys.platform == 'win32':
        allowed = {'SYSTEMROOT': 'SystemRoot', 'WINDIR': 'WINDIR', 'COMSPEC': 'COMSPEC',
                   'PATHEXT': 'PATHEXT', 'TEMP': 'TEMP', 'TMP': 'TMP'}
        env.update({allowed[key.upper()]: value for key, value in os.environ.items() if key.upper() in allowed})
        env['USERPROFILE'] = env['HOME']
        env['BROWSER'] = subprocess.list2cmdline([env.get('COMSPEC', 'cmd.exe'), '/d', '/c', 'exit', '0'])
    else:
        env['BROWSER'] = '/bin/true'
    profile = _login_profile(provider)
    if not profile.home_env:
        raise ValueError("Provider does not support subscription login")
    env[profile.home_env] = str(account_home(provider, account_id))
    if profile.environment_hook:
        env.update(profile.hook("environment")())
    return env


def _login_profile(provider):
    profile = login_profile(provider)
    if profile is None:
        raise ValueError("Provider does not support subscription login")
    return profile


login_environment = local_login_environment
