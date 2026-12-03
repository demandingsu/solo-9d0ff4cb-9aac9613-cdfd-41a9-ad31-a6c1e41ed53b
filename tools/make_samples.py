#!/usr/bin/env python3
"""Generate the bundled sample mural pair (stdlib only).

Produces:
  samples/before.png  (slot A, 清理前) — mural artwork + crisp fiducials at a_i
  samples/after.png   (slot B, 清理后) — the same wall under affine F: B->A,
                      warped artwork + crisp fiducials at b_i = F^-1(a_i)
  samples/manifest.json — exact landmark coordinates and the ground-truth F

The app never reads the manifest during normal use; it is a fixture for manual
review and automated self-tests. Regenerate with:  python3 -I tools/make_samples.py
"""
from __future__ import annotations

import json
import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "samples"

WA, HA = 960, 640

# Ground-truth affine F mapping AFTER (B) pixel coords -> BEFORE (A) coords.
F = [1.06, 0.045, 150.0, -0.035, 0.97, 70.0]

# Three corresponding landmarks in BEFORE coordinates (ordered pairs 1..3).
A_LM = [(205.0, 165.0), (770.0, 150.0), (505.0, 485.0)]

# A compact 5x7 pixel font for digits 1..3 (rows of 5 bits, MSB = left).
FONT = {
    "1": [0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110],
    "2": [0b01110, 0b10001, 0b00001, 0b00010, 0b00100, 0b01000, 0b11111],
    "3": [0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110],
}


# ---------------------------------------------------------------- PNG writer
def write_png(path: Path, w: int, h: int, rgb: bytearray) -> None:
    assert len(rgb) == w * h * 3

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)  # filter type 0 (none)
        raw.extend(rgb[y * stride:(y + 1) * stride])
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


# ---------------------------------------------------------------- raster canvas
class Canvas:
    def __init__(self, w: int, h: int, bg=(214, 196, 160)):
        self.w, self.h = w, h
        self.px = bytearray(bytes(bg) * (w * h))

    def setp(self, x: int, y: int, c, alpha=1.0):
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            if alpha >= 1.0:
                self.px[i:i + 3] = bytes(c)
            else:
                for k in range(3):
                    self.px[i + k] = int(self.px[i + k] * (1 - alpha) + c[k] * alpha)

    def fill_rect(self, x0, y0, x1, y1, c, alpha=1.0):
        for y in range(max(0, int(y0)), min(self.h, int(y1) + 1)):
            for x in range(max(0, int(x0)), min(self.w, int(x1) + 1)):
                self.setp(x, y, c, alpha)

    def fill_circle(self, cx, cy, r, c, alpha=1.0):
        r2 = r * r
        for y in range(int(cy - r), int(cy + r) + 1):
            for x in range(int(cx - r), int(cx + r) + 1):
                if (x - cx) ** 2 + (y - cy) ** 2 <= r2:
                    self.setp(x, y, c, alpha)

    def ring(self, cx, cy, r, thickness, c):
        r2o = r * r
        r2i = (r - thickness) ** 2
        for y in range(int(cy - r) - 1, int(cy + r) + 2):
            for x in range(int(cx - r) - 1, int(cx + r) + 2):
                d2 = (x - cx) ** 2 + (y - cy) ** 2
                if r2i <= d2 <= r2o:
                    self.setp(x, y, c)

    def line(self, x0, y0, x1, y1, c, width=2):
        steps = max(abs(int(x1 - x0)), abs(int(y1 - y0)), 1)
        rad = width / 2
        for i in range(steps + 1):
            t = i / steps
            x = x0 + (x1 - x0) * t
            y = y0 + (y1 - y0) * t
            self.fill_circle(int(round(x)), int(round(y)), rad, c)

    def polyline(self, pts, c, width=2):
        for p0, p1 in zip(pts, pts[1:]):
            self.line(p0[0], p0[1], p1[0], p1[1], c, width)

    def fill_polygon(self, pts, c):
        ys = [p[1] for p in pts]
        for y in range(int(math.floor(min(ys))), int(math.ceil(max(ys))) + 1):
            crossings = []
            for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
                if (y0 <= y < y1) or (y1 <= y < y0):
                    crossings.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
            crossings.sort()
            for i in range(0, len(crossings) - 1, 2):
                xa, xb = crossings[i], crossings[i + 1]
                for x in range(int(math.ceil(xa)), int(math.floor(xb)) + 1):
                    self.setp(x, y, c)

    def draw_digit(self, ch, x, y, scale, c):
        glyph = FONT[ch]
        for row, bits in enumerate(glyph):
            for col in range(5):
                if bits & (1 << (4 - col)):
                    self.fill_rect(x + col * scale, y + row * scale,
                                   x + (col + 1) * scale - 1,
                                   y + (row + 1) * scale - 1, c)

    def marker(self, cx, cy, index):
        """Fiducial target: rings + crosshair + numbered badge."""
        cx, cy = int(round(cx)), int(round(cy))
        self.fill_circle(cx, cy, 27, (245, 243, 235))          # white plate
        self.ring(cx, cy, 27, 5, (196, 42, 42))               # red outer ring
        self.ring(cx, cy, 17, 3, (30, 60, 120))                # blue inner ring
        self.line(cx - 34, cy, cx + 34, cy, (30, 60, 120), 2)  # crosshair
        self.line(cx, cy - 34, cx, cy + 34, (30, 60, 120), 2)
        self.fill_circle(cx, cy, 5, (196, 42, 42))             # center dot
        # number badge (upper-right)
        bx, by = cx + 30, cy - 30
        self.fill_circle(bx, by, 14, (255, 255, 255))
        self.ring(bx, by, 14, 2, (20, 28, 44))
        self.draw_digit(str(index), bx - 5, by - 7, 2, (20, 28, 44))


# ---------------------------------------------------------------- mural artwork
def build_art(w: int, h: int, grime: bool) -> Canvas:
    """Paint a fictional mural scene on plaster. No fiducials here."""
    cv = Canvas(w, h, (216, 198, 162))

    # Warm plaster base with a soft vertical gradient + deterministic grain.
    for y in range(h):
        t = y / h
        base = (int(222 - 26 * t), int(204 - 24 * t), int(168 - 18 * t))
        cv.fill_rect(0, y, w - 1, y, base)
    rng_state = 1234567
    for _ in range(2600):
        rng_state = (rng_state * 1103515245 + 12345) & 0x7FFFFFFF
        x = rng_state % w
        rng_state = (rng_state * 1103515245 + 12345) & 0x7FFFFFFF
        y = rng_state % h
        shade = 180 + (rng_state % 50)
        cv.setp(x, y, (shade, int(shade * 0.92), int(shade * 0.75)), 0.25)

    # Stone arch frame (centered composition).
    ax0, ax1, arch_top, spring_y = 120, 840, 70, 300
    stone = (176, 150, 110)
    stone_dark = (140, 116, 82)
    cv.fill_rect(ax0 - 26, arch_top, ax0 + 26, h - 40, stone)
    cv.fill_rect(ax1 - 26, arch_top, ax1 + 26, h - 40, stone)
    # arch ring (half annulus)
    ccx, ccy, ro, ri = (ax0 + ax1) // 2, spring_y, (ax1 - ax0) // 2 + 26, (ax1 - ax0) // 2 - 26
    for y in range(int(ccy - ro), int(ccy) + 1):
        for x in range(int(ccx - ro), int(ccx + ro) + 1):
            d = math.hypot(x - ccx, y - ccy)
            if ri <= d <= ro:
                cv.setp(x, y, stone_dark if (x // 40 + y // 40) % 2 else stone)
    # arch inner painted sky
    cv.fill_polygon([(ax0 + 26, h - 40), (ax0 + 26, spring_y),
                     (ccx, arch_top + 40), (ax1 - 26, spring_y), (ax1 - 26, h - 40)],
                    (122, 168, 205))
    # sun
    cv.fill_circle(ccx + 150, 210, 52, (240, 205, 96))
    cv.ring(ccx + 150, 210, 58, 5, (214, 160, 60))
    # hills
    cv.fill_polygon([(ax0 + 26, 470), (330, 330), (520, 470)], (96, 150, 110))
    cv.fill_polygon([(360, 470), (620, 300), (ax1 - 26, 470)], (74, 128, 96))
    # cypress trees
    for tx, ty, th in ((250, 470, 150), (700, 470, 180)):
        cv.fill_rect(tx - 7, ty - 10, tx + 7, ty + 30, (96, 70, 46))
        cv.fill_polygon([(tx, ty - th), (tx - 42, ty + 20), (tx + 42, ty + 20)], (46, 96, 70))
        cv.fill_polygon([(tx, ty - th + 40), (tx - 34, ty + 30), (tx + 34, ty + 30)], (58, 112, 80))
    # decorative horizontal bands with geometric motifs
    for by, col in ((520, (168, 70, 60)), (560, (60, 96, 150))):
        cv.fill_rect(ax0 + 26, by, ax1 - 26, by + 16, col)
        for x in range(ax0 + 46, ax1 - 40, 44):
            cv.fill_polygon([(x, by + 2), (x + 10, by + 8), (x, by + 14), (x - 10, by + 8)],
                            (238, 220, 170))
    # a row of small fresco medallions
    for mx in (300, 480, 660):
        cv.fill_circle(mx, 250, 30, (232, 214, 178))
        cv.ring(mx, 250, 30, 4, (150, 96, 60))
        cv.fill_circle(mx, 250, 12, (178, 92, 74))

    # Cracks (shared wall damage, useful as visual correspondence).
    cracks = [
        [(120, 60), (150, 130), (140, 200), (180, 260), (170, 340)],
        [(880, 90), (850, 170), (872, 240), (840, 320), (855, 400)],
        [(420, 600), (470, 560), (520, 585), (560, 545)],
    ]
    for pts in cracks:
        cv.polyline(pts, (70, 58, 48), 2)
        cv.polyline([(x + 2, y + 1) for x, y in pts], (120, 104, 84), 1)

    if grime:
        # Before-cleaning: uneven grime veil + dark vignette.
        for _ in range(900):
            rng_state = (rng_state * 1103515245 + 12345) & 0x7FFFFFFF
            x = rng_state % w
            rng_state = (rng_state * 1103515245 + 12345) & 0x7FFFFFFF
            y = rng_state % h
            r = 6 + (rng_state % 26)
            cv.fill_circle(x, y, r, (96, 82, 60), alpha=0.10)
        for y in range(h):
            for x in range(w):
                v = math.hypot((x - w / 2) / (w / 2), (y - h / 2) / (h / 2))
                a = max(0.0, min(0.35, (v - 0.55) * 0.5))
                if a:
                    cv.setp(x, y, (60, 50, 38), alpha=a)
    return cv


# ---------------------------------------------------------------- affine warp
def mat_apply(m, p):
    x, y = p
    return (m[0] * x + m[1] * y + m[2], m[3] * x + m[4] * y + m[5])


def mat_invert(m):
    a, b, c, d, e, f = m
    det = a * e - b * d
    return [e / det, -b / det, (b * f - e * c) / det,
            -d / det, a / det, (d * c - a * f) / det]


def bilinear_sample(cv: Canvas, x: float, y: float):
    if x < 0 or y < 0 or x > cv.w - 1 or y > cv.h - 1:
        return (214, 196, 160)  # unpainted / outside the photo -> plaster blank
    x0, y0 = int(math.floor(x)), int(math.floor(y))
    x1, y1 = min(x0 + 1, cv.w - 1), min(y0 + 1, cv.h - 1)
    fx, fy = x - x0, y - y0

    def px(xx, yy):
        i = (yy * cv.w + xx) * 3
        return cv.px[i], cv.px[i + 1], cv.px[i + 2]

    p00, p10, p01, p11 = px(x0, y0), px(x1, y0), px(x0, y1), px(x1, y1)
    out = []
    for k in range(3):
        top = p00[k] * (1 - fx) + p10[k] * fx
        bot = p01[k] * (1 - fx) + p11[k] * fx
        out.append(int(top * (1 - fy) + bot * fy))
    return tuple(out)


def warp_through(art: Canvas, out_w: int, out_h: int, f_b_to_a, cleaned: bool) -> Canvas:
    """Render output B pixels by sampling artA at F(b)."""
    out = Canvas(out_w, out_h, (226, 214, 186))
    for y in range(out_h):
        for x in range(out_w):
            ax, ay = mat_apply(f_b_to_a, (x, y))
            c = bilinear_sample(art, ax, ay)
            if cleaned:
                # Post-cleaning photo: brighter, slightly less grime.
                c = (min(255, int(c[0] * 1.08 + 6)),
                     min(255, int(c[1] * 1.08 + 6)),
                     min(255, int(c[2] * 1.06 + 4)))
            out.setp(x, y, c)
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    f_inv = mat_invert(F)
    b_lm_float = [mat_apply(f_inv, p) for p in A_LM]
    # Markers are rasterized at integer pixels; manifest records exactly those
    # drawn coordinates so automated clicks can target them precisely.
    a_lm = [(int(round(x)), int(round(y))) for x, y in A_LM]
    b_lm = [(int(round(x)), int(round(y))) for x, y in b_lm_float]

    wb = int(math.ceil(max(p[0] for p in b_lm) + 96))
    hb = int(math.ceil(max(p[1] for p in b_lm) + 96))
    wb = max(wb, 680)
    hb = max(hb, 540)

    before = build_art(WA, HA, grime=True)
    for i, (x, y) in enumerate(a_lm, start=1):
        before.marker(x, y, i)
    write_png(OUT / "before.png", WA, HA, before.px)

    art_clean_source = build_art(WA, HA, grime=False)
    after = warp_through(art_clean_source, wb, hb, F, cleaned=True)
    for i, (x, y) in enumerate(b_lm, start=1):
        after.marker(x, y, i)
    write_png(OUT / "after.png", wb, hb, after.px)

    manifest = {
        "title": "Mural restoration sample pair",
        "description": "Synthetic mural photos with three baked fiducial markers. "
                       "before.png is slot A (cleaning before); after.png is slot B "
                       "(cleaning after) and is related to A by affine F (B->A).",
        "affine_ba_nominal": F,
        "affine_note": "F is the nominal warp used to render after.png; the landmark "
                       "coordinates below are the exact integer pixels of the markers.",
        "slots": {
            "a": {
                "file": "before.png",
                "width": WA,
                "height": HA,
                "landmarks": [
                    {"id": i + 1, "x": x, "y": y}
                    for i, (x, y) in enumerate(a_lm)
                ],
            },
            "b": {
                "file": "after.png",
                "width": wb,
                "height": hb,
                "landmarks": [
                    {"id": i + 1, "x": x, "y": y}
                    for i, (x, y) in enumerate(b_lm)
                ],
            },
        },
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"wrote {OUT/'before.png'} ({WA}x{HA})")
    print(f"wrote {OUT/'after.png'} ({wb}x{hb})")
    print("A landmarks:", a_lm)
    print("B landmarks:", b_lm)
    print("F det:", F[0] * F[4] - F[1] * F[3])


if __name__ == "__main__":
    main()
