"""Render the Aether "Æ" mark (brand direction B) to .ico files with no dependencies.

Strokes are drawn as anti-aliased round-capped segments (distance-to-segment coverage),
so every size is rendered natively instead of being scaled down from one bitmap.

Outputs (in this folder):
  aether-tray-dark.ico   light strokes, for a dark taskbar
  aether-tray-light.ico  dark strokes, for a light taskbar
  aether-app.ico         the app tile (Surface square + mark), for shortcuts and the installer
  aether-mark.svg        the master vector
"""
import math
import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))

# The mark on a 64-unit grid: (x1, y1, x2, y2, role)
SEGMENTS = [
    (8, 54, 28, 10, "ink"),   # A, left leg
    (28, 10, 54, 10, "ink"),  # top bar, shared by A and E
    (28, 10, 28, 54, "ink"),  # stem, shared by A and E
    (28, 54, 54, 54, "ink"),  # E, bottom bar
    (17, 34, 48, 34, "accent"),  # crossbar through both letters: the voice line
]

VOID = (0x0A, 0x0C, 0x10)
SURFACE = (0x12, 0x15, 0x1C)
LINE = (0x2A, 0x31, 0x42)
MIST = (0xE8, 0xEC, 0xF4)
ION = (0x8B, 0x9B, 0xFF)
INK_LIGHT = (0x1B, 0x1F, 0x2A)
ION_DEEP = (0x4F, 0x5F, 0xE8)


def stroke_width(size):
    """Thicker strokes at small sizes so the mark survives 16 px."""
    if size <= 16:
        return 8.5
    if size <= 24:
        return 7.5
    if size <= 32:
        return 6.5
    if size <= 48:
        return 6.0
    return 5.0


def seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    cx, cy = x1 + t * dx, y1 + t * dy
    return math.hypot(px - cx, py - cy)


def render(size, ink, accent, tile=None, inset=0.0):
    """Return RGBA rows. `inset` shrinks the mark inside the canvas (used for the app tile)."""
    sw = stroke_width(size)
    scale = size / 64.0
    span = 64.0 * (1 - 2 * inset)
    off = 64.0 * inset
    px_per_unit = scale * span / 64.0
    half = sw / 2.0
    rows = []
    radius = size * 0.22
    for y in range(size):
        row = []
        for x in range(size):
            # pixel centre in mark units
            ux = ((x + 0.5) / scale - off) * 64.0 / span
            uy = ((y + 0.5) / scale - off) * 64.0 / span
            r, g, b, a = 0.0, 0.0, 0.0, 0.0
            if tile is not None:
                # rounded-square tile with a 1px border
                d = rounded_rect_sd(x + 0.5, y + 0.5, size, radius)
                cov = max(0.0, min(1.0, 0.5 - d))
                border = max(0.0, min(1.0, 0.5 - abs(d + 0.75) + 0.25)) if size >= 32 else 0.0
                col = mix(tile, LINE, border)
                r, g, b, a = col[0], col[1], col[2], 255 * cov
            for x1, y1, x2, y2, role in SEGMENTS:
                d_units = seg_dist(ux, uy, x1, y1, x2, y2)
                d_px = (d_units - half) * px_per_unit
                cov = max(0.0, min(1.0, 0.5 - d_px))
                if cov <= 0:
                    continue
                col = accent if role == "accent" else ink
                # "over" compositing in straight alpha
                sa = cov
                da = a / 255.0
                oa = sa + da * (1 - sa)
                if oa > 0:
                    r = (col[0] * sa + r * da * (1 - sa)) / oa
                    g = (col[1] * sa + g * da * (1 - sa)) / oa
                    b = (col[2] * sa + b * da * (1 - sa)) / oa
                a = oa * 255
            row.append((int(round(r)), int(round(g)), int(round(b)), int(round(a))))
        rows.append(row)
    return rows


def rounded_rect_sd(px, py, size, radius):
    """Signed distance (px) to a rounded square filling the canvas; negative inside."""
    cx = cy = size / 2.0
    hx = hy = size / 2.0 - 0.5
    qx = abs(px - cx) - (hx - radius)
    qy = abs(py - cy) - (hy - radius)
    outside = math.hypot(max(qx, 0), max(qy, 0))
    inside = min(max(qx, qy), 0)
    return outside + inside - radius


def mix(a, b, t):
    return tuple(a[i] * (1 - t) + b[i] * t for i in range(3))


def png_bytes(rows):
    h = len(rows)
    w = len(rows[0])
    raw = b"".join(b"\x00" + bytes(c for px in row for c in px) for row in rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write_ico(path, images):
    """images: list of (size, rows). Every entry is stored as PNG (supported since Vista)."""
    entries = [(size, png_bytes(rows)) for size, rows in images]
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory = b""
    blobs = b""
    for size, data in entries:
        dim = 0 if size >= 256 else size
        directory += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    with open(path, "wb") as f:
        f.write(header + directory + blobs)


def write_svg(path):
    body = []
    for x1, y1, x2, y2, role in SEGMENTS:
        colour = "#8B9BFF" if role == "accent" else "#E8ECF4"
        body.append(f'  <line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{colour}" '
                    f'stroke-width="5" stroke-linecap="round"/>')
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">\n'
           + "\n".join(body) + "\n</svg>\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


def main():
    tray_sizes = [16, 20, 24, 32, 40, 48, 64]
    write_ico(os.path.join(HERE, "aether-tray-dark.ico"),
              [(s, render(s, MIST, ION)) for s in tray_sizes])
    write_ico(os.path.join(HERE, "aether-tray-light.ico"),
              [(s, render(s, INK_LIGHT, ION_DEEP)) for s in tray_sizes])
    app_sizes = [16, 24, 32, 48, 64, 128, 256]
    write_ico(os.path.join(HERE, "aether-app.ico"),
              [(s, render(s, MIST, ION, tile=SURFACE, inset=0.2)) for s in app_sizes])
    write_svg(os.path.join(HERE, "aether-mark.svg"))
    print("icons written to", HERE)


if __name__ == "__main__":
    main()
