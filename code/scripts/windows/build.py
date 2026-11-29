#!/usr/bin/env python3
"""Build the Windows preview from explicit public inputs, on Linux or Windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from urllib.request import urlopen

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "code"))
from prepare_install import digest
from management_common.code_environment import source_inventory
from scripts.desktop_package import stage_sources, bundle_native_dependencies, verify_prepared_payload
from scripts.desktop_wheelhouse import bundle as bundle_python_dependencies
from scripts.windows.msvc_runtime import bundle as bundle_msvc_runtime


def prepare_python_runtime(runtime):
    """Keep platform detection independent of optional COM/WMI permissions.

    CPython 3.12's _wmi worker may outlive its stack-owned query data after
    ConnectServer times out for an ordinary Windows user. This can crash the
    entire process later, even after platform.system() returned successfully.
    The stdlib explicitly supports importing platform without _wmi and then
    uses Windows version/registry/environment APIs. Package that supported path
    for every process (including third-party imports), without monkeypatching
    platform or changing the host's WMI permissions.
    """
    (runtime / 'DLLs/_wmi.pyd').unlink()


def stage(repo, destination, archive, *, source_commit=None, source_dirty=None, native_cache=None, python_cache=None):
    if destination.exists():
        raise ValueError("Use a new staging directory")
    destination.mkdir(parents=True)
    stage_sources(repo, destination)
    shutil.copyfile(repo / "code/scripts/windows/README.md", destination / "WINDOWS.md")
    verify_prepared_payload(destination)
    for name in ('example-seed.zip', 'base-seed.zip'):
        (destination / name).unlink()
    with tarfile.open(archive) as bundle:
        for entry in bundle.getmembers():
            if not (entry.isfile() or entry.isdir()) or not entry.name.startswith("python/"):
                raise ValueError("Unexpected Python runtime member")
        bundle.extractall(destination / "dependencies", filter="data")
    runtime = destination / "dependencies/python"
    prepare_python_runtime(runtime)
    for relative in ("python.exe", "pythonw.exe", "DLLs/_tkinter.pyd", "tcl/tcl8.6/init.tcl",
                     "tcl/tk8.6/tk.tcl", "Lib/venv/__init__.py", "vcruntime140.dll", "LICENSE.txt"):
        if not (runtime / relative).is_file():
            raise ValueError("Incomplete Python runtime: " + relative)
    native_cache = native_cache or repo / ".build/windows/native-cache"
    bundled = bundle_native_dependencies(repo, destination, native_cache)
    bundled.append(bundle_msvc_runtime(destination, native_cache))
    python_packages = bundle_python_dependencies(repo, destination,
        python_cache or repo / '.build/windows/python-cache')
    receipt = {
        "schema": "tfi.windows-package.v1", "target": "windows/x86_64",
        "native_verification": "not_run", "signed": False,
        "source_commit": source_commit if source_commit is not None else subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "source_dirty": source_dirty if source_dirty is not None else bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--", "code", "prepare_install.py", "code/scripts/windows"], cwd=repo)),
        "source_tree_sha256": hashlib.sha256(json.dumps(source_inventory(repo / "code"), sort_keys=True).encode()).hexdigest(),
        "python": json.loads((repo / "code/scripts/windows/runtime.json").read_text(encoding="utf-8")),
        "python_omitted_optional_extensions": ["_wmi"],
        "engineering_sha256": digest(destination / "example-engineering.zip"),
        "base_engineering_sha256": digest(destination / "base-engineering.zip"),
        "engineering_prepared_at_build": True,
        "initialization_requires_network": False,
        "bundled_python_dependencies": python_packages,
        "bundled_native_dependencies": bundled,
        "native_preparation_requires_network": False,
        "prepared_engineering_validation": "passed",
    }
    (destination / "windows-package.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--makensis", default="makensis")
    parser.add_argument("--python-archive", type=Path)
    args = parser.parse_args()
    build = REPO / ".build/windows"
    build.mkdir(parents=True, exist_ok=True)
    runtime = json.loads((Path(__file__).with_name("runtime.json")).read_text())
    archive = args.python_archive or build / "python-windows.tar.gz"
    if not archive.exists():
        temporary = archive.with_suffix(".partial")
        with urlopen(runtime["url"], timeout=120) as source, temporary.open("wb") as out:
            shutil.copyfileobj(source, out)
        temporary.replace(archive)
    if archive.stat().st_size != runtime["size"] or digest(archive) != runtime["sha256"]:
        raise ValueError("Python download failed SHA-256 verification")
    payload = build / "payload"
    if payload.exists():
        shutil.rmtree(payload)
    receipt = stage(REPO, payload, archive)
    output = build / "TheFourthInstitute-Setup-x64.exe"
    define = "/D" if os.name == "nt" else "-D"
    subprocess.run([args.makensis, define + "PAYLOAD=" + str(payload),
                    define + "OUTPUT=" + str(output), str(Path(__file__).with_name("setup.nsi"))], check=True)
    receipt.update(exe_sha256=digest(output), exe_bytes=output.stat().st_size)
    (build / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    (build / (output.name + ".sha256")).write_text(receipt["exe_sha256"] + "  " + output.name + "\n")
    print(json.dumps({"path": str(output), "size": receipt["exe_bytes"], "sha256": receipt["exe_sha256"]}))


if __name__ == "__main__":
    main()
