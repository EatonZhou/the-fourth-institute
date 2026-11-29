"""Build the 1.19.6 Portal edition with the configured budget on SDK initialize."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
from urllib.request import urlopen

from management_common.process_runtime import run_process


VERSION = "1.19.6"
ARCHIVE_SHA256 = "0dfc7c58a82a1f9ca635ebcfe8aad594009edb22a5ef752719d2b89fbe5918b8"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rebuild(prefix: Path) -> None:
    # Use the platform and CPU choice that the upstream npm installer actually validated.
    modules = prefix / ("node_modules" if os.name == "nt" else "lib/node_modules")
    package = modules / "opencode-ai"
    executable = package / "bin/opencode.exe"
    binaries = list((package / "node_modules").glob("opencode-*/bin/opencode*"))
    matches = [binary for binary in binaries if binary.samefile(executable)]
    if not matches:
        installed_digest = digest(executable)
        matches = [binary for binary in binaries if digest(binary) == installed_digest]
        if len(matches) > 1:
            matches = [binary for binary in matches if "-baseline" in binary.parent.parent.name]
    platforms = [binary.parent.parent.name for binary in matches]
    if len(platforms) != 1:
        raise RuntimeError("Cannot identify the upstream OpenCode platform binary")
    target, = platforms

    with tempfile.TemporaryDirectory(prefix="opencode-sdk-build-") as temporary:
        work = Path(temporary)
        archive = work / "source.tar.gz"
        url = f"https://codeload.github.com/anomalyco/opencode/tar.gz/refs/tags/v{VERSION}"
        with urlopen(url, timeout=120) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
        if digest(archive) != ARCHIVE_SHA256:
            raise RuntimeError("OpenCode source archive digest mismatch")
        with tarfile.open(archive) as source:
            source.extractall(work, filter="data")
        root = work / f"opencode-{VERSION}"
        mcp = root / "packages/opencode/src/mcp/index.ts"
        original = mcp.read_text(encoding="utf-8")
        before = "withTimeout(client.connect(t), timeout)"
        if original.count(before) != 1:
            raise RuntimeError("Unexpected OpenCode connectTransport implementation")
        mcp.write_text(original.replace(before, "withTimeout(client.connect(t, { timeout }), timeout)"), encoding="utf-8")
        compiler = json.loads((root / "package.json").read_text(encoding="utf-8"))["packageManager"]
        run_process(["npm", "install", "--prefix", str(work / "compiler"), "--no-audit", "--no-fund", compiler],
                    check=True, timeout=360)
        env = {**os.environ, "OPENCODE_VERSION": VERSION, "OPENCODE_CHANNEL": "latest",
               "PATH": str(work / "compiler/node_modules/.bin") + os.pathsep + os.environ["PATH"]}
        # Only build the requested platform. The upstream --single flag excludes musl.
        script = root / "packages/opencode/script/build.ts"
        text = script.read_text(encoding="utf-8")
        start = text.index("const targets = singleFlag")
        end = text.index("await $`rm -rf dist`", start)
        selector = ('const targets = allTargets.filter(t => [pkg.name, t.os === "win32" ? "windows" : t.os, '
                    't.arch, t.avx2 === false ? "baseline" : "", t.abi].filter(Boolean).join("-") === '
                    + json.dumps(target) + ')\n\n')
        script.write_text(text[:start] + selector + text[end:], encoding="utf-8")
        bun = shutil.which("bun", path=env["PATH"])
        if not bun:
            raise RuntimeError("OpenCode build compiler missing")
        run_process([bun, "install", "--frozen-lockfile"], cwd=root, env=env, check=True, timeout=1800)
        run_process([bun, "packages/opencode/script/build.ts", "--skip-install"], cwd=root, env=env,
                    check=True, timeout=1800)
        output = root / "packages/opencode/dist" / target / "bin"
        binary = output / ("opencode.exe" if os.name == "nt" else "opencode")
        staged = executable.with_suffix(".new")
        shutil.copy2(binary, staged)
        staged.replace(executable)
        (prefix / "OPENCODE_BUILD_SHA256").write_text(digest(executable) + "\n", encoding="ascii")
