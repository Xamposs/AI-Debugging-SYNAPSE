"""Generate the SYNAPSE icon with only the standard library."""

import math
import struct
import zlib
from pathlib import Path


def png(size: int) -> bytes:
    nodes = [(0.25, 0.30), (0.50, 0.18), (0.75, 0.33), (0.32, 0.69), (0.68, 0.72), (0.50, 0.48)]
    edges = [(0, 1), (1, 2), (0, 3), (2, 4), (3, 4), (0, 5), (1, 5), (2, 5), (3, 5), (4, 5)]
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            px, py = (x + 0.5) / size, (y + 0.5) / size
            color = (14, 20, 35, 255)
            for a, b in edges:
                ax, ay = nodes[a]
                bx, by = nodes[b]
                dx, dy = bx - ax, by - ay
                t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
                if math.hypot(px - ax - t * dx, py - ay - t * dy) < 0.012:
                    color = (41, 175, 195, 255)
            for nx, ny in nodes:
                if math.hypot(px - nx, py - ny) < 0.055:
                    color = (100, 235, 218, 255)
            rows.extend(color)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


out = Path(__file__).resolve().parents[1] / "src/encomm_synapse/web"
out.joinpath("synapse.png").write_bytes(png(512))
images = [(size, png(size)) for size in (16, 32, 48, 256)]
header = struct.pack("<HHH", 0, 1, len(images))
offset = 6 + 16 * len(images)
entries = bytearray()
for size, data in images:
    entries.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
    offset += len(data)
out.joinpath("synapse.ico").write_bytes(header + entries + b"".join(data for _, data in images))
