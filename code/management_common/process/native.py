"""Platform selection and process observation without acquiring execution leases."""
import importlib
import math
import re
import sys


def _backend():
    if sys.platform in {"linux", "darwin"}:
        return importlib.import_module("management_common._process_posix")
    if sys.platform == "win32":
        return importlib.import_module("management_common._process_windows")
    raise NotImplementedError(f"Unsupported process platform: {sys.platform}")


def native_lifetime_alive(receipt):
    """Observe a durable native receipt. Unknown identities never prove end."""
    if not isinstance(receipt, dict) or receipt.get('platform') != sys.platform:
        return True
    if sys.platform == 'win32':
        if not isinstance(receipt.get('tree_id'), str) or type(receipt.get('session')) is not int:
            return True
    elif sys.platform == 'darwin':
        start = receipt.get('start')
        if type(start) is not float or not math.isfinite(start) or start <= 0:
            return True
    elif sys.platform == 'linux':
        boot, namespace = receipt.get('boot'), receipt.get('namespace')
        if (not isinstance(boot, str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', boot)
                or not isinstance(namespace, str) or not re.fullmatch(r'pid:\[\d+\]', namespace)):
            return True
    return _backend().lifetime_alive(receipt)
