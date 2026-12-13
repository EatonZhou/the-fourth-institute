"""Native service configuration and ownership queries shared by both Windows controllers."""
import ctypes
import os


def _api():
    if os.name != "nt":
        raise OSError("Windows SCM is only available on Windows")
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    from ctypes import wintypes
    for name in ("OpenSCManagerW", "OpenServiceW", "CreateServiceW"):
        getattr(api, name).restype = ctypes.c_void_p
    api.OpenSCManagerW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.DWORD]
    api.OpenServiceW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, wintypes.DWORD]
    api.CreateServiceW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                   ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
    api.QueryServiceConfigW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]
    api.CloseServiceHandle.argtypes = [ctypes.c_void_p]
    api.DeleteService.argtypes = [ctypes.c_void_p]
    return api


def _service_binary(name):
    from ctypes import wintypes

    api = _api()
    manager = api.OpenSCManagerW(None, None, 0x0001)
    if not manager:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        service = api.OpenServiceW(manager, name, 0x0001)
        if not service:
            error = ctypes.get_last_error()
            if error == 1060:
                return None
            raise ctypes.WinError(error)
        try:
            class Config(ctypes.Structure):
                _fields_ = [("service_type", wintypes.DWORD), ("start_type", wintypes.DWORD),
                            ("error_control", wintypes.DWORD), ("binary", wintypes.LPWSTR),
                            ("group", wintypes.LPWSTR), ("tag", wintypes.DWORD),
                            ("dependencies", wintypes.LPWSTR), ("account", wintypes.LPWSTR),
                            ("display", wintypes.LPWSTR)]
            buffer = ctypes.create_string_buffer(8192)
            needed = wintypes.DWORD()
            if not api.QueryServiceConfigW(service, buffer, len(buffer), ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            return ctypes.cast(buffer, ctypes.POINTER(Config)).contents.binary
        finally:
            api.CloseServiceHandle(service)
    finally:
        api.CloseServiceHandle(manager)


def verify_registration(name, definition):
    actual = _service_binary(name)
    if actual != definition["binary"]:
        raise ValueError(f"Windows service registration ownership mismatch: {name}")
