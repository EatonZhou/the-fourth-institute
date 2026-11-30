"""Shared test fixtures for paper figure contract."""

from __future__ import annotations
from pathlib import Path


def write_synthetic_axes_pdf(path: Path) -> None:
    def text(content, horizontal, vertical, size=12):
        escaped = content.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        return f'BT /F1 {size} Tf {horizontal} {vertical} Td ({escaped}) Tj ET\n'

    first = text('TAU SYNTHETIC SAMPLE - NOT A REAL PAPER', 45, 790, 18)
    first += text('All data are fabricated for a two-page figure crop regression.', 45, 720)
    second = text('TAU SYNTHETIC SAMPLE - FIGURE PAGE', 45, 790, 18)
    second += text('Figure 1. Toy mean latency: lower is faster.', 45, 705, 16)
    second += '0 0 0 RG 2 w 100 300 m 100 620 l S 100 300 m 490 300 l S\n'
    second += '0.1 0.55 0.6 rg 170 300 90 240 re f\n0.9 0.5 0.15 rg 340 300 90 120 re f\n0 0 0 rg\n'
    for label, horizontal, vertical in [('20 ms', 190, 555), ('10 ms', 355, 435),
                                        ('Algorithm A', 170, 275), ('Algorithm B', 340, 275),
                                        ('0', 75, 295), ('10', 70, 415), ('20', 70, 535), ('Latency (ms)', 45, 645)]:
        second += text(label, horizontal, vertical)
    second += text('The teal bar is twice as high as the orange bar.', 45, 220)
    second += text('This visual encodes A=20 ms and B=10 ms; B uses half the time.', 45, 198)
    second += text('Page 2 of 2 - TAU synthetic content', 45, 45)
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>']
    for content_id in (6, 7):
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents {content_id} 0 R >>'.encode())
    objects.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
    for content in (first, second):
        encoded = content.encode('ascii')
        objects.append(f'<< /Length {len(encoded)} >>\nstream\n'.encode() + encoded + b'endstream')
    output = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for index, item in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f'{index} 0 obj\n'.encode() + item + b'\nendobj\n')
    xref = len(output)
    output.extend(f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode())
    for offset in offsets[1:]:
        output.extend(f'{offset:010d} 00000 n \n'.encode())
    output.extend(f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    path.write_bytes(output)
