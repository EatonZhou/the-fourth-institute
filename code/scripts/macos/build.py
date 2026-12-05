#!/usr/bin/env python3
"""Build and exercise a native, self-contained macOS preview DMG."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import traceback
from urllib.request import urlopen

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO), str(REPO / "code")]
from prepare_install import digest
from management_common import host_instances
from management_common.distribution.targets import identify_host
from scripts.desktop_package import stage_sources, bundle_native_dependencies, verify_prepared_payload
from scripts.macos.python_dependencies import bundle as bundle_python_dependencies, cache_directory
from scripts.macos.native_smoke import INSTANCE, InstalledSession, registered_instance, verify_background

WEB_SOCKET = "runtime/deployments/release/web-service.sock"
POSTGRES_SOCKET = "runtime/s/.s.PGSQL.65535"


def long_rpc_root(base):
    """An instance root whose Web RPC address exceeds sun_path (104 bytes) while
    PostgreSQL's Unix socket still fits, so startup exercises the TCP fallback."""
    low, high = 104 - len(WEB_SOCKET) - 1, 104 - len(POSTGRES_SOCKET) - 2
    prefix = Path(base) / "实例"
    padding = high - len(os.fsencode(prefix)) - 1
    if padding < 1:
        raise ValueError("Temporary directory is too long for the long-address instance root")
    root = prefix / ("i" * padding)
    if not low <= len(os.fsencode(root)) <= high:
        raise ValueError("Could not size the long-address instance root")
    return root


def command(argv, **kwargs):
    result = subprocess.run(list(map(str, argv)), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", **kwargs)
    if result.stdout:
        print(result.stdout, flush=True)
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited {result.returncode}:\n{result.stdout[-6000:]}")
    return result


def verify_app(app):
    command(["codesign", "--verify", "--deep", "--strict", "--verbose=2", app])


def build_icon(logo, destination):
    """Build all Finder/Dock resolutions from the existing TFI artwork."""
    with tempfile.TemporaryDirectory(prefix="tfi-icon-") as tmp:
        iconset = Path(tmp) / "tfi.iconset"
        iconset.mkdir()
        for points in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                pixels = points * scale
                suffix = "@2x" if scale == 2 else ""
                target = iconset / f"icon_{points}x{points}{suffix}.png"
                command(["sips", "-z", str(pixels), str(pixels), logo, "--out", target])
        command(["iconutil", "-c", "icns", "-o", destination, iconset])


def seal_app(app):
    # The linker may sign the executable before Info.plist exists. Seal the
    # complete bundle after assembly; a linker signature is not an app signature.
    # Ad-hoc signing checks integrity, but provides no Developer ID or notarization.
    command(["codesign", "--force", "--sign", "-", "--timestamp=none", app])
    verify_app(app)


def verify_dmg_app(dmg):
    # Check the distributed bytes, not only the source directory used by hdiutil.
    with tempfile.TemporaryDirectory(prefix="tfi-dmg-") as tmp:
        mount = Path(tmp) / "mounted"
        command(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg])
        try:
            app = mount / "The Fourth Institute.app"
            verify_app(app)
            command([app / "Contents/MacOS/TheFourthInstitute", "--help"], timeout=60)
            verify_app(app)
        finally:
            command(["hdiutil", "detach", mount])


def smoke(executable, destination, instance_root, included, *, require_long_rpc_path=False):
    """Create a temporary instance through the shipped native entry, test it, retire it.

    Covers stop/unregister and restart, a code update with a database row, and
    retire (definitions, registration and root removed).
    """
    argv = [executable, "--platform", destination, "--headless", "--instance-root", instance_root]
    cleanup = [executable, "--platform", destination, "--unregister"]
    retire = [destination / "dependencies/python/bin/python3",
              destination / "code/scripts/tfi_release_install.py", "retire", "--instance", INSTANCE]
    if not included:
        argv.append("--without-examples")
    if INSTANCE in host_instances.read_registry():
        raise ValueError("The runner already has a registered desktop instance")
    failure = None
    session = None
    offline_env = {**os.environ, 'HTTP_PROXY': 'http://127.0.0.1:9', 'HTTPS_PROXY': 'http://127.0.0.1:9',
                   'ALL_PROXY': 'http://127.0.0.1:9', 'NO_PROXY': '127.0.0.1,localhost',
                   'http_proxy': 'http://127.0.0.1:9', 'https_proxy': 'http://127.0.0.1:9',
                   'all_proxy': 'http://127.0.0.1:9', 'no_proxy': '127.0.0.1,localhost'}
    try:
        command(argv, timeout=900, env=offline_env)
        before = registered_instance(destination)
        if before is None or Path(before["root"]) != instance_root:
            raise ValueError("The desktop instance was not created at the requested root")
        if (instance_root / "runtime/creation.json").exists():
            raise ValueError("Desktop instance creation did not complete")
        if require_long_rpc_path and len(os.fsencode(instance_root / WEB_SOCKET)) < 104:
            raise ValueError("Native smoke did not exercise an overlength Web RPC address")
        manifest = json.loads((destination / ".build/m/engineering/manifest.json").read_text())
        if manifest["include_examples"] != included:
            raise ValueError("Selected example content was not used")
        if any(destination.glob('*-engineering.zip')):
            raise ValueError("Desktop retained a redundant engineering archive copy")
        # Second launch must preserve DB identity and data, not reimport content.
        command(argv, timeout=240, env=offline_env)
        if registered_instance(destination) != before:
            raise ValueError("Repeated launch changed instance identity")
        # Update before registration: new personal Family work legitimately
        # waits for an AI account and must not be discarded to enable an update.
        if not included:
            update_smoke(argv, destination, instance_root)
        session = InstalledSession(before, included)
        session.register()
        session.connect_and_chat()
        session.move_projects()
        moved = registered_instance(destination)
        if moved['manifest']['instance_id'] != before['manifest']['instance_id']:
            raise ValueError('Area move changed instance identity')
        before = moved
        marker = instance_root / "data/features/restart-check.txt"
        marker.write_text("user data survives unregister and restart")
        command(cleanup, timeout=120)
        command(argv, timeout=240, env=offline_env)
        if (registered_instance(destination) != before
                or marker.read_text() != "user data survives unregister and restart"):
            raise ValueError("Restart after unregister changed instance identity or user data")
        session.login_and_check()
        session.chat()
        verify_background(destination, instance_root, marker)
    except Exception as exc:
        failure = exc
        runtime = instance_root / "runtime"
        for name in ("command-error.log", "resource.log", "resource.error.log", "execution.error.log",
                     "society.log", "society.error.log", "worker.error.log", "web.error.log"):
            path = runtime / name
            if path.is_file():
                detail = name + "\n" + path.read_text(errors="replace")[-6000:]
                print(detail, flush=True)
                annotation = detail.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
                print("::error title=macOS runtime diagnostic::" + annotation, flush=True)
        raise
    finally:
        if session is not None:
            session.close()
        if INSTANCE in host_instances.read_registry():
            # Retire the temporary instance: services, definitions, registration, root.
            try:
                command(retire, timeout=300)
                if registered_instance(destination) is not None or instance_root.exists():
                    raise RuntimeError("Retire left the instance registered or its root on disk")
            except Exception as exc:
                if failure is not None:
                    raise ExceptionGroup("Native smoke and retire both failed", [failure, exc]) from None
                raise RuntimeError(f"Native smoke retire failed; no release will be produced: {exc}") from exc


def update_smoke(argv, destination, instance_root):
    """Exercise a code update with a real local PostgreSQL row.

    A distinct receipt simulates an older compatible package; the update only
    replaces code and restarts, so the database row must survive unchanged.
    """
    probe = '\nimport os, pathlib, sys\nplatform, root = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\nsys.path.insert(0, str(platform / "code"))\nfrom management_common.instance.manifest import load\nfrom management_portal.execution.shared.service_runtime import clean_environment\nos.environ["PORTAL_INSTANCE_ROOT"] = str(root)\nfrom management_common.postgres.database import pooled_connection\nwith pooled_connection(clean_environment(load(root))["PORTAL_DATABASE_URL"]) as db:\n    if sys.argv[3] == "create":\n        db.execute("CREATE TABLE public.tfi_desktop_update_probe (value text)")\n        db.execute("INSERT INTO public.tfi_desktop_update_probe VALUES (\'local data survives\')")\n    else:\n        assert db.execute("SELECT value FROM public.tfi_desktop_update_probe").fetchall() == [("local data survives",)]\n'
    python = destination / "dependencies/python/bin/python3"
    command([python, "-c", probe, destination, instance_root, "create"])
    marker = destination / "macos-package.json"
    original = json.loads(marker.read_text())
    marker.write_text(json.dumps({**original, "source_commit": "0" * 40}))
    command([*argv, "--update"], timeout=600)
    if json.loads(marker.read_text()) != original:
        raise ValueError("Desktop update did not switch the application receipt")
    command([python, "-c", probe, destination, instance_root, "check"])


def build(repo, output):
    host = identify_host()
    if host["platform"] != "macos":
        raise ValueError("DMGs must be built and smoke-tested on a native macOS runner")
    arch = host["architecture"]
    runtime = json.loads((repo / "code/scripts/macos/runtime.json").read_text())[arch]
    output.mkdir(parents=True, exist_ok=True)
    cache = output / "cache"
    cache.mkdir(exist_ok=True)
    archive = cache / "python.tar.gz"
    if not archive.exists():
        with urlopen(runtime["url"], timeout=120) as response, archive.open("wb") as stream:
            shutil.copyfileobj(response, stream)
    if archive.stat().st_size != runtime["size"] or digest(archive) != runtime["sha256"]:
        archive.unlink(missing_ok=True)
        raise ValueError("Python runtime checksum mismatch; removed incomplete download")
    image_root = output / "image"
    if image_root.exists():
        shutil.rmtree(image_root)
    contents = image_root / "The Fourth Institute.app/Contents"
    payload = contents / "Resources/platform"
    payload.mkdir(parents=True)
    stage_sources(repo, payload, extra_documents=("LICENSE",))
    with tarfile.open(archive) as bundled:
        if any(not entry.name.startswith("python/") for entry in bundled.getmembers()):
            raise ValueError("Unexpected Python archive layout")
        bundled.extractall(payload / "dependencies", filter="data")
    python = payload / "dependencies/python/bin/python3"
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    for name in list(env):
        if name.startswith('PIP_'):
            env.pop(name)
    env['PIP_CONFIG_FILE'] = os.devnull
    python_packages = bundle_python_dependencies(repo, payload, cache_directory(repo, 'macos/' + arch),
                                                target='macos/' + arch)
    wheelhouse = payload / 'dependencies/python-wheels'
    command([python, '-I', '-m', 'pip', '--isolated', 'install', '--no-index',
             '--find-links', wheelhouse, '--require-hashes', '--only-binary=:all:',
             '--disable-pip-version-check', '--no-compile', '-r', wheelhouse / 'requirements.lock'], env=env)
    command([python, '-I', '-m', 'pip', '--isolated', 'check', '--disable-pip-version-check'], env=env)
    # Exercise the same local-only recovery path used when preinstalled core
    # packages are missing. A fresh venv cannot reuse packages in the app.
    with tempfile.TemporaryDirectory(prefix='tfi-offline-python-') as tmp:
        environment = Path(tmp) / 'venv'
        command([python, payload / 'code/scripts/bootstrap_portal', 'install', 'core',
                 '--venv', environment, '--wheelhouse', wheelhouse], env=env, timeout=300)
        command([environment / 'bin/python', payload / 'code/scripts/bootstrap_portal',
                 'doctor', 'core', '--tools-only', '--venv', environment, '--json'], env=env)
        command([environment / 'bin/python', '-I', '-c', '''
import json, ssl, OpenSSL, cbor2, cryptography
from webauthn import generate_registration_options, generate_authentication_options, options_to_json
from webauthn import verify_registration_response, verify_authentication_response
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, AuthenticatorTransport,
    PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement)
registration = generate_registration_options(rp_id='localhost', rp_name='TFI',
    user_name='offline-check', user_id=b'offline-check')
authentication = generate_authentication_options(rp_id='localhost')
assert json.loads(options_to_json(registration))['rp']['id'] == 'localhost'
assert json.loads(options_to_json(authentication))['rpId'] == 'localhost'
assert cbor2.loads(cbor2.dumps({'offline': True})) == {'offline': True}
'''], env=env)
    # Check GUI and native imports, not merely package metadata.
    command([python, "-c", "import tkinter,ssl,psycopg,cryptography,psutil; r=tkinter.Tk(); r.update(); r.destroy()"], env=env)
    # Exercise the real Darwin ACL API before starting any services.
    command([python, "-c", "\nfrom pathlib import Path\nimport os, pwd, socket, socketserver, subprocess, tempfile\nfrom management_common.file.permissions import atomic_write_private_bytes, read_private_bytes, PrivateFileError\nfrom management_common.service.endpoint import LocalServiceSocketMixin, service_endpoint\nwith tempfile.TemporaryDirectory() as tmp:\n    key = Path(tmp).resolve() / 'private/key'\n    atomic_write_private_bytes(key, b'fixture')\n    assert read_private_bytes(key) == b'fixture'\n    owner = pwd.getpwuid(os.geteuid()).pw_name\n    subprocess.run(['/bin/chmod', '+a', f'user:{owner} allow read,write', str(key)], check=True)\n    assert read_private_bytes(key) == b'fixture'\n    # Deny-only entries (including Finder's delete protection) cannot expose data.\n    subprocess.run(['/bin/chmod', '+a', 'group:everyone deny execute', str(key)], check=True)\n    assert read_private_bytes(key) == b'fixture'\n    subprocess.run(['/bin/chmod', '+a', 'everyone allow read', str(key)], check=True)\n    try:\n        read_private_bytes(key)\n    except PrivateFileError:\n        pass\n    else:\n        raise AssertionError('An extended ACL grant was accepted')\n    assert key.read_bytes() == b'fixture'\n    class Server(LocalServiceSocketMixin, socketserver.ThreadingUnixStreamServer):\n        def __init__(self, path):\n            self.endpoint = service_endpoint(path)\n            super().__init__(str(path), socketserver.StreamRequestHandler)\n    with Server(Path(tmp).resolve() / 'rpc.sock') as server:\n        server.socket.setblocking(False)\n        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:\n            client.connect(server.server_address)\n            accepted, _ = server.get_request()\n            with accepted:\n                assert os.get_blocking(accepted.fileno())\n                assert not os.get_blocking(server.socket.fileno())\n                client.sendall(b'fixture')\n                assert accepted.recv(7) == b'fixture'\n"], cwd=payload / "code", env=env)
    command([python, payload / "code/scripts/bootstrap_portal", "doctor", "core", "--tools-only",
             "--venv", python.parent.parent, "--json"], env=env)
    bundled = bundle_native_dependencies(repo, payload, cache, target="macos/" + arch)
    verify_prepared_payload(payload, target_platform="macos")
    for name in ('example-seed.zip', 'base-seed.zip'):
        (payload / name).unlink()
    receipt = {
        "schema": "tfi.macos-package", "target": "macos/" + arch,
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "source_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=repo)),
        "python": runtime, "bundled_native_dependencies": bundled,
        "bundled_python_dependencies": python_packages,
        "offline_dependency_validation": "passed: pinned wheels, closure, pip check, fresh venv install and doctor with --no-index",
        "native_preparation_requires_network": False,
        "engineering_sha256": digest(payload / "example-engineering.zip"),
        "base_engineering_sha256": digest(payload / "base-engineering.zip"),
        "engineering_prepared_at_build": True,
        "initialization_requires_network": False,
        "signed": True, "signing_identity": "ad-hoc", "notarized": False,
        "prepared_engineering_validation": "passed",
    }
    (payload / "macos-package.json").write_text(json.dumps(receipt, indent=2) + "\n")
    executables = contents / "MacOS"
    executables.mkdir()
    command(["cc", "-Wall", "-Wextra", "-O2", "-mmacosx-version-min=15.0",
             repo / "code/scripts/macos/launcher.c", "-o", executables / "TheFourthInstitute"])
    build_icon(payload / "branding/logo.png", contents / "Resources/tfi.icns")
    info = {
        "CFBundleIdentifier": "org.thefourthinstitute.desktop",
        "CFBundleName": "The Fourth Institute", "CFBundleDisplayName": "The Fourth Institute",
        "CFBundleExecutable": "TheFourthInstitute", "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "tfi.icns",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": json.loads((repo / "code/scripts/macos/release.json").read_text())["tag"].removeprefix("macos-preview-"),
        "LSMinimumSystemVersion": "15.0", "NSHighResolutionCapable": True,
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    seal_app(contents.parent)
    command([executables / "TheFourthInstitute", "--help"])
    # Drive a real Tk loop through a failed copy and retry before real installs.
    command([python, repo / 'code/tests/core/management_common/test_macos_desktop.py',
             "MacDesktopGUI", "MacAppSignature"],
            cwd=payload / "code", env={**env, "PYTHONPATH": str(payload / "code")}, timeout=180)
    # Exercise real user paths, including Unicode and addresses exceeding
    # Darwin's sun_path limit. A short /tmp-only install hid this startup bug.
    with tempfile.TemporaryDirectory(prefix="tfi-mac-", dir="/tmp") as tmp:
        for included in (False, True):
            destination = (Path(tmp) / "独立测试" / ("full" if included else "base")).resolve()
            instance_root = long_rpc_root(Path(tmp).resolve() / ("f" if included else "b"))
            smoke(executables / "TheFourthInstitute", destination, instance_root, included,
                  require_long_rpc_path=True)
    receipt["native_installation_smoke"] = "passed: temporary instance create/test/retire, native entry, long Unicode path, base/full, first administrator, AMA/PersonalFamily/project/chat reads, area move with session continuation, launcher exit survival, unregister/restart with password login, Unicode index worker, background log checks, code update with database row, GUI copy/retry"
    receipt["api_only_chat_smoke"] = "passed: loopback API and its compatible Harness routes only, no external credentials, Harness-only settings, default-model direct API chat, model catalog/save, persisted chat after service restart; no real model or key"
    verify_app(contents.parent)
    receipt["app_signature_verification"] = "passed"
    (image_root / "Applications").symlink_to("/Applications", target_is_directory=True)
    shutil.copyfile(repo / "code/scripts/macos/README.md", image_root / "README.md")
    dmg = output / ("TheFourthInstitute-macOS-" + ("arm64" if arch == "aarch64" else "x64") + ".dmg")
    command(["hdiutil", "create", "-ov", "-format", "UDZO", "-volname", "The Fourth Institute",
             "-srcfolder", image_root, dmg])
    command(["hdiutil", "verify", dmg])
    verify_dmg_app(dmg)
    receipt["dmg_app_signature_verification"] = "passed"
    receipt.update(dmg_sha256=digest(dmg), dmg_bytes=dmg.stat().st_size)
    (output / (dmg.name + ".sha256")).write_text(receipt["dmg_sha256"] + "  " + dmg.name + "\n")
    (output / (dmg.stem + ".json")).write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"path": str(dmg), "sha256": receipt["dmg_sha256"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPO / ".build/macos")
    try:
        build(REPO, parser.parse_args().output)
    except Exception as exc:
        message = traceback.format_exc()[-12000:].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print("::error title=macOS native build failed::" + message, flush=True)
        raise
