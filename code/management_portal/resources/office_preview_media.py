"""Prepare a static Office preview copy in a disposable, time-bounded process.

Only replace package members. Never unpack archive paths or follow relationships.
Large image buffers are released before starting LibreOffice.
"""
from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
import re
import shutil
import sys
from xml.parsers import expat
import zipfile

from PIL import Image


_MAX_PIXELS = 210_000_000
_MAX_TOTAL_PIXELS = 320_000_000
_PREVIEW_PIXELS = 5_000_000
_MEDIA = {".docx": "word/media/", ".pptx": "ppt/media/"}
_PICTURES = (".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".gif")
_END_EFFECT = re.compile(rb"</(?:[^:\s>]+:)?(?:timing|transition)\s*>")
_SLIDE = re.compile(r"ppt/(?:slides/slide|slideLayouts/slideLayout|slideMasters/slideMaster)\d+\.xml")
_PRESENTATION_NAMESPACES = {
    "http://schemas.openxmlformats.org/presentationml/2006/main",
    "http://purl.oclc.org/ooxml/presentationml/main",
}


def _static_slide(data: bytes) -> bytes | None:
    """Omit playback markup without reserializing shapes, text or extension namespaces."""
    if not (b"timing" in data or b"transition" in data) or b"<!DOCTYPE" in data:
        return None
    parser = expat.ParserCreate(namespace_separator=" ")
    depth = 0
    start = None
    spans = []

    def enter(name, _attrs):
        nonlocal depth, start
        if depth == 1:
            namespace, _, local = name.rpartition(" ")
            if namespace in _PRESENTATION_NAMESPACES and local in {"timing", "transition"}:
                start = parser.CurrentByteIndex
        depth += 1

    def leave(_name):
        nonlocal depth, start
        depth -= 1
        if depth == 1 and start is not None:
            # For <p:transition/> Expat is already past the element.
            end = parser.CurrentByteIndex
            closing = _END_EFFECT.match(data, end)
            spans.append((start, closing.end() if closing else end))
            start = None

    parser.StartElementHandler = enter
    parser.EndElementHandler = leave
    parser.Parse(data, True)
    if not spans:
        return None
    pieces = []
    cursor = 0
    for a, b in spans:
        pieces.append(data[cursor:a])
        cursor = b
    pieces.append(data[cursor:])
    return b"".join(pieces)


def _static_image(image: Image.Image, factor: int) -> bytes:
    """Keep the relationship's file type, alpha and the first displayed frame."""
    kind = image.format
    options = {}
    if kind == "JPEG":
        # Ask the decoder to subsample before materializing a print-size photo.
        bounds = tuple(max(1, side // factor) for side in image.size)
        image.draft(None, bounds)
        image.thumbnail(bounds, Image.Resampling.LANCZOS)
        options.update(quality=90, subsampling=0)
        for key in ("exif", "icc_profile", "dpi"):
            if key in image.info:
                options[key] = image.info[key]
    else:
        image.seek(0)
        if factor > 1:
            if image.mode == "P" or "transparency" in image.info:
                image = image.convert("RGBA")
            image = image.reduce(factor)
        if kind == "GIF":
            options.update(save_all=False, optimize=False)
        else:
            options.update(compress_level=2)
    output = BytesIO()
    image.save(output, format=kind, **options)
    return output.getvalue()


def _replacements(package: zipfile.ZipFile, suffix: str, byte_limit: int) -> dict[zipfile.ZipInfo, bytes]:
    changes = {}
    remaining = _MAX_TOTAL_PIXELS
    media = _MEDIA[suffix]
    for item in package.infolist():
        name = item.filename
        try:
            if suffix == ".pptx" and _SLIDE.fullmatch(name) and item.file_size <= 8 * 1024 * 1024:
                changed = _static_slide(package.read(item))
            elif name.lower().startswith(media) and name.lower().endswith(_PICTURES):
                with package.open(item) as stream, Image.open(stream, formats=("PNG", "JPEG", "GIF")) as image:
                    pixels = image.width * image.height
                    if pixels > min(remaining, _MAX_PIXELS) or max(image.size) > 32768:
                        continue
                    large = pixels > 4 * _PREVIEW_PIXELS
                    if not large and not getattr(image, "is_animated", False):
                        continue
                    remaining -= pixels
                    factor = math.ceil(math.sqrt(pixels / _PREVIEW_PIXELS)) if large else 1
                    changed = _static_image(image, factor)
            else:
                continue
        except (Image.DecompressionBombError, OSError, ValueError, expat.ExpatError):
            # An unsupported media part need not prevent optimizing the rest.
            continue
        if changed is not None:
            byte_limit -= len(changed)
            if byte_limit < 0:
                return {}
            changes[item] = changed
    return changes


def prepare(source: Path, target: Path, byte_limit: int) -> None:
    suffix = source.suffix.lower()
    if suffix not in _MEDIA:
        return
    with zipfile.ZipFile(source) as package:
        entries = package.infolist()
        if len(entries) > 10000 or sum(item.file_size for item in entries) > byte_limit:
            return
        changes = _replacements(package, suffix, byte_limit)
        if not changes:
            return
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as output:
            for item in entries:
                if item in changes:
                    output.writestr(item.filename, changes.pop(item))
                else:
                    with package.open(item) as src, output.open(item.filename, "w") as dest:
                        shutil.copyfileobj(src, dest)
                if target.stat().st_size > byte_limit:
                    raise ValueError("Preview copy exceeds the source limit")


if __name__ == "__main__":
    # Only this disposable process accepts very large images.
    Image.MAX_IMAGE_PIXELS = _MAX_PIXELS
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
