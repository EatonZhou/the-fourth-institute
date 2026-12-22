"""Shrink oversized slide rasters in a private PPTX copy before PDF export.

Run in a short-lived process. Decoding a single print-resolution master may
require hundreds of MiB, which should be released before starting Impress.
"""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import sys
import zipfile

from PIL import Image


_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_MAX_PIXELS = 210_000_000
_MAX_TOTAL_PIXELS = 320_000_000
_PREVIEW_PIXELS = 5_000_000


def _reductions(deck: zipfile.ZipFile) -> dict[str, int]:
    """Probe only PNG headers. Never expand the archive into a filesystem tree."""
    sizes = {}
    total = 0
    for item in deck.infolist():
        if not item.filename.lower().startswith("ppt/media/") or not item.filename.lower().endswith(".png"):
            continue
        with deck.open(item) as stream:
            header = stream.read(24)
        if len(header) != 24 or not header.startswith(_PNG):
            continue
        width, height = struct.unpack(">II", header[16:])
        pixels = width * height
        if pixels <= 4 * _PREVIEW_PIXELS or pixels > _MAX_PIXELS or max(width, height) > 32768:
            continue
        total += pixels
        if total > _MAX_TOTAL_PIXELS:
            break
        sizes[item.filename] = math.ceil(math.sqrt(pixels / _PREVIEW_PIXELS))
    return sizes


def prepare(source: Path, target: Path, byte_limit: int) -> None:
    with zipfile.ZipFile(source) as deck:
        entries = deck.infolist()
        if len(entries) > 10000 or sum(item.file_size for item in entries) > byte_limit:
            return
        factors = _reductions(deck)
        if not factors:
            return
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as output:
            for item in entries:
                factor = factors.get(item.filename)
                with deck.open(item) as src, output.open(item.filename, "w") as dest:
                    if factor:
                        with Image.open(src, formats=["PNG"]) as image:
                            # Palette images require explicit RGBA for area averaging.
                            if image.mode == "P":
                                image = image.convert("RGBA")
                            with image.reduce(factor) as thumbnail:
                                thumbnail.save(dest, format="PNG", compress_level=2)
                    else:
                        shutil.copyfileobj(src, dest)
                if target.stat().st_size > byte_limit:
                    raise ValueError("Preview copy exceeds the source limit")


if __name__ == "__main__":
    # Only this disposable process accepts very large masters. The Web
    # process and every other image consumer keep Pillow's normal limits.
    Image.MAX_IMAGE_PIXELS = _MAX_PIXELS
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
