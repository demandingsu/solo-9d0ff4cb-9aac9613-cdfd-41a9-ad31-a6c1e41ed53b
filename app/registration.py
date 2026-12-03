"""Affine registration math for the mural comparison app.

Pure standard library so the Docker image only needs Flask. This mirrors the
browser-side implementation in static/js/affine.js (same matrix convention
and degeneracy rules) and backs the POST /api/register endpoint.

Matrix convention:
    x' = m[0]*x + m[1]*y + m[2]
    y' = m[3]*x + m[4]*y + m[5]
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

COLLINEAR_SIN_EPS = 1e-9
DET_EPS = 1e-12

Point = Dict[str, float]
Matrix = List[float]


class RegistrationError(ValueError):
    """Raised when three landmark pairs cannot give an invertible affine."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


def _finite(p: Any) -> bool:
    return (
        isinstance(p, dict)
        and isinstance(p.get("x"), (int, float))
        and isinstance(p.get("y"), (int, float))
        and math.isfinite(float(p["x"]))
        and math.isfinite(float(p["y"]))
    )


def cross_area2(p0: Point, p1: Point, p2: Point) -> float:
    return (
        (p1["x"] - p0["x"]) * (p2["y"] - p0["y"])
        - (p1["y"] - p0["y"]) * (p2["x"] - p0["x"])
    )


def triangle_degenerate(p0: Point, p1: Point, p2: Point) -> bool:
    c = cross_area2(p0, p1, p2)
    e1 = math.hypot(p1["x"] - p0["x"], p1["y"] - p0["y"])
    e2 = math.hypot(p2["x"] - p0["x"], p2["y"] - p0["y"])
    if e1 == 0.0 or e2 == 0.0:
        return True
    return abs(c) <= COLLINEAR_SIN_EPS * e1 * e2


def determinant(m: Sequence[float]) -> float:
    return m[0] * m[4] - m[1] * m[3]


def invert(m: Sequence[float]) -> Optional[Matrix]:
    d = determinant(m)
    if not math.isfinite(d) or abs(d) <= DET_EPS:
        return None
    a, b, c, e, f, g = m
    inv_det = 1.0 / d
    return [
        f * inv_det,
        -b * inv_det,
        (b * g - f * c) * inv_det,
        -e * inv_det,
        a * inv_det,
        (e * c - a * g) * inv_det,
    ]


def _solve3(mat: List[List[float]], rhs: List[float]) -> Optional[List[float]]:
    a = [row[:] for row in mat]
    b = rhs[:]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-14:
            return None
        if pivot != col:
            a[col], a[pivot] = a[pivot], a[col]
            b[col], b[pivot] = b[pivot], b[col]
        for r in range(col + 1, 3):
            factor = a[r][col] / a[col][col]
            for c in range(col, 3):
                a[r][c] -= factor * a[col][c]
            b[r] -= factor * b[col]
    x = [0.0, 0.0, 0.0]
    for i in range(2, -1, -1):
        total = b[i]
        for j in range(i + 1, 3):
            total -= a[i][j] * x[j]
        x[i] = total / a[i][i]
    return x


def solve_from_points(src: Sequence[Point], dst: Sequence[Point]) -> Matrix:
    """Solve affine src->dst from exactly three pairs; raise on degeneracy."""
    if len(src) != 3 or len(dst) != 3:
        raise RegistrationError("count", "需要恰好三对地标")
    for p in list(src) + list(dst):
        if not _finite(p):
            raise RegistrationError("bad_point", "地标坐标无效")
    if triangle_degenerate(src[0], src[1], src[2]):
        raise RegistrationError(
            "collinear_source", "图2（清理后）的三个地标共线或重合，无法确定可逆仿射"
        )
    if triangle_degenerate(dst[0], dst[1], dst[2]):
        raise RegistrationError(
            "collinear_target", "图1（清理前）的三个地标共线或重合，无法确定可逆仿射"
        )

    def coeff(pts: Sequence[Point]) -> List[List[float]]:
        return [[pts[i]["x"], pts[i]["y"], 1.0] for i in range(3)]

    rx = _solve3(coeff(src), [dst[0]["x"], dst[1]["x"], dst[2]["x"]])
    ry = _solve3(coeff(src), [dst[0]["y"], dst[1]["y"], dst[2]["y"]])
    if rx is None or ry is None:
        raise RegistrationError("singular", "仿射方程组奇异，无法配准")

    m = [rx[0], rx[1], rx[2], ry[0], ry[1], ry[2]]
    if not all(math.isfinite(v) for v in m):
        raise RegistrationError("nonfinite", "配准结果包含非有限数值")
    if abs(determinant(m)) <= DET_EPS or invert(m) is None:
        raise RegistrationError("noninvertible", "仿射变换不可逆，已保留上一组有效配准")
    return m


def solve_pairs_ba(pairs: Sequence[Dict[str, Point]]) -> Matrix:
    """pairs: [{'a': {x,y}, 'b': {x,y}}] -> matrix mapping B (after) to A (before)."""
    if len(pairs) < 3:
        raise RegistrationError("count", "需要三对地标")
    src = [p["b"] for p in pairs[:3]]
    dst = [p["a"] for p in pairs[:3]]
    return solve_from_points(src, dst)


def register_payload(pairs: Any) -> Dict[str, Any]:
    """API helper returning a JSON-serializable result dict."""
    if not isinstance(pairs, list):
        return {"ok": False, "reason": "bad_payload", "message": "pairs 必须是数组"}
    try:
        m = solve_pairs_ba(pairs)
    except RegistrationError as exc:
        return {"ok": False, "reason": exc.reason, "message": exc.message}
    return {
        "ok": True,
        "affine": m,
        "det": determinant(m),
        "message": "仿射配准成功",
    }


def read_png_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Parse width/height from a PNG's IHDR without decoding pixels."""
    sig = b"\x89PNG\r\n\x1a\n"
    if len(data) < 24 or data[:8] != sig:
        return None
    # IHDR chunk: 4-byte length (13), 4-byte 'IHDR', then width/height.
    if data[12:16] != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0 or width > 20000 or height > 20000:
        return None
    return width, height
