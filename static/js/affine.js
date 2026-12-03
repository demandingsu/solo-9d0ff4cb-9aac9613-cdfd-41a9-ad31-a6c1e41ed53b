/*
 * affine.js — 2D affine registration math, shared by the browser app and
 * Node-based unit tests. No DOM dependencies.
 *
 * Matrix convention (row-ish, six numbers):
 *   x' = m[0] * x + m[1] * y + m[2]
 *   y' = m[3] * x + m[4] * y + m[5]
 *
 * A matrix maps coordinates of the SOURCE image pixel frame into the TARGET
 * image pixel frame. For the mural workflow the stored registration is
 * F: after-image (B) pixels -> before-image (A) pixels.
 */
(function () {
  'use strict';

  // Normalized collinearity tolerance: |cross| / (|e1| * |e2|) below this
  // means the three points are treated as exactly/degenerately collinear.
  var COLLINEAR_SIN_EPS = 1e-9;
  var DET_EPS = 1e-12;

  function isFiniteNumber(n) {
    return typeof n === 'number' && Number.isFinite(n);
  }

  function finiteMatrix(m) {
    return Array.isArray(m) && m.length === 6 && m.every(isFiniteNumber);
  }

  function apply(m, p) {
    return {
      x: m[0] * p.x + m[1] * p.y + m[2],
      y: m[3] * p.x + m[4] * p.y + m[5]
    };
  }

  function det(m) {
    return m[0] * m[4] - m[1] * m[3];
  }

  /* Signed doubled area of triangle (p0,p1,p2). */
  function crossArea2(p0, p1, p2) {
    return (p1.x - p0.x) * (p2.y - p0.y) - (p1.y - p0.y) * (p2.x - p0.x);
  }

  function triangleDegenerate(p0, p1, p2) {
    var c = crossArea2(p0, p1, p2);
    var e1 = Math.hypot(p1.x - p0.x, p1.y - p0.y);
    var e2 = Math.hypot(p2.x - p0.x, p2.y - p0.y);
    if (e1 === 0 || e2 === 0) return true; // duplicated points
    return Math.abs(c) <= COLLINEAR_SIN_EPS * e1 * e2;
  }

  /*
   * Solve the 3x3 system  A * x = b  with partial pivoting.
   * Returns null when the matrix is singular.
   */
  function solve3(mat, rhs) {
    var a = [
      [mat[0][0], mat[0][1], mat[0][2]],
      [mat[1][0], mat[1][1], mat[1][2]],
      [mat[2][0], mat[2][1], mat[2][2]]
    ];
    var b = [rhs[0], rhs[1], rhs[2]];

    for (var col = 0; col < 3; col++) {
      var pivot = col;
      for (var row = col + 1; row < 3; row++) {
        if (Math.abs(a[row][col]) > Math.abs(a[pivot][col])) pivot = row;
      }
      if (Math.abs(a[pivot][col]) < 1e-14) return null;
      if (pivot !== col) {
        var tmpRow = a[col]; a[col] = a[pivot]; a[pivot] = tmpRow;
        var tmpB = b[col]; b[col] = b[pivot]; b[pivot] = tmpB;
      }
      for (var r = col + 1; r < 3; r++) {
        var factor = a[r][col] / a[col][col];
        for (var c = col; c < 3; c++) a[r][c] -= factor * a[col][c];
        b[r] -= factor * b[col];
      }
    }
    var x = [0, 0, 0];
    for (var i = 2; i >= 0; i--) {
      var sum = b[i];
      for (var j = i + 1; j < 3; j++) sum -= a[i][j] * x[j];
      x[i] = sum / a[i][i];
    }
    return x;
  }

  /*
   * Estimate the unique affine mapping src[i] -> dst[i] from exactly three
   * point pairs. Returns the six-number matrix, or null when the landmarks
   * cannot determine an invertible affine (collinear / duplicated / singular).
   */
  function solveFromPoints(src, dst) {
    if (!Array.isArray(src) || !Array.isArray(dst)) return null;
    if (src.length !== 3 || dst.length !== 3) return null;
    for (var i = 0; i < 3; i++) {
      if (!src[i] || !dst[i] ||
          !isFiniteNumber(src[i].x) || !isFiniteNumber(src[i].y) ||
          !isFiniteNumber(dst[i].x) || !isFiniteNumber(dst[i].y)) {
        return null;
      }
    }
    if (triangleDegenerate(src[0], src[1], src[2])) return null;
    if (triangleDegenerate(dst[0], dst[1], dst[2])) return null;

    var coeff = function (pts, axis) {
      // rows: [x, y, 1]
      return [
        [pts[0].x, pts[0].y, 1],
        [pts[1].x, pts[1].y, 1],
        [pts[2].x, pts[2].y, 1]
      ];
    };
    var rx = solve3(coeff(src), [dst[0].x, dst[1].x, dst[2].x]);
    var ry = solve3(coeff(src), [dst[0].y, dst[1].y, dst[2].y]);
    if (!rx || !ry) return null;

    var m = [rx[0], rx[1], rx[2], ry[0], ry[1], ry[2]];
    if (!finiteMatrix(m)) return null;
    if (Math.abs(det(m)) <= DET_EPS) return null;
    var inv = invert(m);
    if (!inv) return null;
    return m;
  }

  /*
   * Convenience: pairs like [{a:{x,y}, b:{x,y}}, ...] (three pairs).
   * The returned matrix maps B (after) coordinates -> A (before) coordinates.
   */
  function solvePairsBA(pairs) {
    if (!Array.isArray(pairs) || pairs.length < 3) return null;
    var src = pairs.slice(0, 3).map(function (p) { return p.b; });
    var dst = pairs.slice(0, 3).map(function (p) { return p.a; });
    return solveFromPoints(src, dst);
  }

  function invert(m) {
    if (!finiteMatrix(m)) return null;
    var d = det(m);
    if (!Number.isFinite(d) || Math.abs(d) <= DET_EPS) return null;
    var a = m[0], b = m[1], c = m[2], e = m[3], f = m[4], g = m[5];
    // Linear part L = [[a,b],[e,f]] (m[3] is the y-row x coefficient).
    var invDet = 1 / d;
    return [
      f * invDet,
      -b * invDet,
      (b * g - f * c) * invDet,
      -e * invDet,
      a * invDet,
      (e * c - a * g) * invDet
    ];
  }

  /* Returns mOuter composed with mInner: p -> mOuter(mInner(p)). */
  function compose(mOuter, mInner) {
    if (!finiteMatrix(mOuter) || !finiteMatrix(mInner)) return null;
    var o = mOuter, n = mInner;
    return [
      o[0] * n[0] + o[1] * n[3],
      o[0] * n[1] + o[1] * n[4],
      o[0] * n[2] + o[1] * n[5] + o[2],
      o[3] * n[0] + o[4] * n[3],
      o[3] * n[1] + o[4] * n[4],
      o[3] * n[2] + o[4] * n[5] + o[5]
    ];
  }

  function clonePairs(pairs) {
    return pairs.map(function (p) {
      return { a: { x: p.a.x, y: p.a.y }, b: { x: p.b.x, y: p.b.y } };
    });
  }

  var Affine = {
    COLLINEAR_SIN_EPS: COLLINEAR_SIN_EPS,
    apply: apply,
    det: det,
    invert: invert,
    compose: compose,
    solveFromPoints: solveFromPoints,
    solvePairsBA: solvePairsBA,
    triangleDegenerate: triangleDegenerate,
    crossArea2: crossArea2,
    finiteMatrix: finiteMatrix,
    clonePairs: clonePairs
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = Affine;
  }
  if (typeof window !== 'undefined') {
    window.Affine = Affine;
  }
})();
