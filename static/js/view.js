/*
 * view.js — pan/zoom view transform and the base-map switch re-anchoring
 * rules required by the mural comparison workflow.
 *
 * A view is a uniform-scale similarity from BASE-image pixel coordinates to
 * CSS screen coordinates:
 *     screen = k * basePixel + (tx, ty)
 * (Original image orientation only — no rotation or flip is ever applied.)
 *
 * Switching the base map changes which image pixel frame is the base frame.
 * The new view is chosen so that:
 *   1. the divider midpoint keeps pointing at the same physical wall point;
 *   2. the screen distance between the first two landmark pairs is unchanged.
 *
 * The registration matrix affineBA maps after-image (B) pixels to
 * before-image (A) pixels and stays in the A frame regardless of base.
 */
(function () {
  'use strict';

  var Affine = (typeof window !== 'undefined' && window.Affine)
    ? window.Affine
    : (typeof require === 'function' ? require('./affine.js') : null);

  var K_MIN = 1e-4;
  var K_MAX = 100;

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  /* Fit an image of iw x ih pixels into a cw x ch CSS viewport. */
  function fitView(iw, ih, cw, ch, fill) {
    var pad = (fill === undefined ? 0.96 : fill);
    var k = Math.min(cw / iw, ch / ih) * pad;
    return {
      k: k,
      tx: (cw - k * iw) / 2,
      ty: (ch - k * ih) / 2
    };
  }

  function mapView(v, p) {
    return { x: v.k * p.x + v.tx, y: v.k * p.y + v.ty };
  }

  function unmapView(v, s) {
    return { x: (s.x - v.tx) / v.k, y: (s.y - v.ty) / v.k };
  }

  /*
   * Zoom by factor around a fixed screen anchor so the base pixel under the
   * cursor stays put. Returns a NEW view object.
   */
  function zoomAt(v, anchorScreen, factor) {
    var k = clamp(v.k * factor, K_MIN, K_MAX);
    var ratio = k / v.k;
    return {
      k: k,
      tx: anchorScreen.x - (anchorScreen.x - v.tx) * ratio,
      ty: anchorScreen.y - (anchorScreen.y - v.ty) * ratio
    };
  }

  function viewToMatrix(v) {
    // [x' = k*x + tx, y' = k*y + ty]
    return [v.k, 0, v.tx, 0, v.k, v.ty];
  }

  /*
   * Full image-pixel -> screen affine matrix for one slot under the current
   * base / registration. slot is 'a' (before) or 'b' (after).
   */
  function imageToScreenMatrix(state, slot) {
    var V = viewToMatrix(state.view);
    if (state.base === slot) return V.slice();
    if (!state.affineBA || !Affine) return V.slice();
    if (state.base === 'a' && slot === 'b') {
      // B pixels -> A pixels (F) -> screen (V)
      return Affine.compose(V, state.affineBA);
    }
    if (state.base === 'b' && slot === 'a') {
      // A pixels -> B pixels (F^-1) -> screen (V')
      var inv = Affine.invert(state.affineBA);
      return inv ? Affine.compose(V, inv) : V.slice();
    }
    return V.slice();
  }

  function screenToImagePoint(state, slot, screenPoint) {
    var m = imageToScreenMatrix(state, slot);
    var inv = Affine.invert(m);
    if (!inv) return null;
    return Affine.apply(inv, screenPoint);
  }

  function imageToScreenPoint(state, slot, imagePoint) {
    var m = imageToScreenMatrix(state, slot);
    return Affine.apply(m, imagePoint);
  }

  /* The divider line midpoint in CSS screen coordinates. */
  function dividerMidScreen(state, canvasW, canvasH) {
    return { x: state.dividerFrac * canvasW, y: canvasH / 2 };
  }

  /*
   * Re-anchor the view when the base map switches.
   *
   * opts: {
   *   base: current base ('a'|'b'), newBase: target base,
   *   view: current view in current-base pixel frame,
   *   dividerFrac, canvasW, canvasH,
   *   affineBA: F mapping B->A (must be valid),
   *   effectivePairs: [{a:{x,y},b:{x,y}}, ...] (>=2, first two used)
   * }
   * Returns the new view, or null when anchoring is impossible.
   */
  function reanchorForBaseSwitch(opts) {
    var base = opts.base, newBase = opts.newBase;
    var view = opts.view;
    var pairs = opts.effectivePairs;
    if (base === newBase) return { k: view.k, tx: view.tx, ty: view.ty };
    if (!opts.affineBA || !pairs || pairs.length < 2) return null;
    if (!Affine) return null;

    var D = { x: opts.dividerFrac * opts.canvasW, y: opts.canvasH / 2 };

    // 1) Same physical wall point at the divider midpoint.
    var pOld = unmapView(view, D); // in old-base pixel frame
    var pNew;
    if (base === 'a' && newBase === 'b') {
      var fInv = Affine.invert(opts.affineBA); // A -> B
      if (!fInv) return null;
      pNew = Affine.apply(fInv, pOld);
    } else if (base === 'b' && newBase === 'a') {
      pNew = Affine.apply(opts.affineBA, pOld); // B -> A
    } else {
      return null;
    }

    // 2) Keep the screen distance between landmark pairs #1 and #2 constant.
    var p1 = pairs[0], p2 = pairs[1];
    var oldL1 = base === 'a' ? p1.a : p1.b;
    var oldL2 = base === 'a' ? p2.a : p2.b;
    var newL1 = newBase === 'a' ? p1.a : p1.b;
    var newL2 = newBase === 'a' ? p2.a : p2.b;
    if (!oldL1 || !oldL2 || !newL1 || !newL2) return null;

    var oldDist = Math.hypot(oldL2.x - oldL1.x, oldL2.y - oldL1.y);
    var newDist = Math.hypot(newL2.x - newL1.x, newL2.y - newL1.y);
    if (!(oldDist > 0) || !(newDist > 0)) return null;

    var kNew = view.k * oldDist / newDist;
    return {
      k: kNew,
      tx: D.x - kNew * pNew.x,
      ty: D.y - kNew * pNew.y
    };
  }

  /*
   * Verify the two base-switch invariants numerically (used by tests and the
   * on-screen diagnostic readout). Returns {dividerWallError, pairDistanceError}.
   */
  function checkSwitchInvariants(beforeState, afterState, canvasW, canvasH) {
    // Divider midpoint physical correspondence, expressed in A frame.
    var D = dividerMidScreen(afterState, canvasW, canvasH);
    var pAfterBase = unmapView(afterState.view, D); // in new base frame
    var pA;
    if (afterState.base === 'a') {
      pA = pAfterBase;
    } else {
      pA = Affine.apply(afterState.affineBA, pAfterBase); // B -> A
    }
    var Dbefore = dividerMidScreen(beforeState, canvasW, canvasH);
    var pABefore = unmapView(beforeState.view, Dbefore); // old base was the other
    if (beforeState.base === 'b') {
      pABefore = Affine.apply(beforeState.affineBA, pABefore);
    }
    var dividerErr = Math.hypot(pA.x - pABefore.x, pA.y - pABefore.y);

    // First-two-landmark screen distances in each state's base frame.
    function pairScreenDist(state) {
      var p1 = state.effectivePairs[0], p2 = state.effectivePairs[1];
      var l1 = state.base === 'a' ? p1.a : p1.b;
      var l2 = state.base === 'a' ? p2.a : p2.b;
      var s1 = mapView(state.view, l1);
      var s2 = mapView(state.view, l2);
      return Math.hypot(s2.x - s1.x, s2.y - s1.y);
    }
    var dBefore = pairScreenDist(beforeState);
    var dAfter = pairScreenDist(afterState);
    var distRelErr = Math.abs(dAfter - dBefore) / dBefore;
    return { dividerWallErrorPx: dividerErr, pairDistanceBefore: dBefore,
             pairDistanceAfter: dAfter, pairDistanceRelError: distRelErr };
  }

  var ViewMath = {
    K_MIN: K_MIN, K_MAX: K_MAX,
    clamp: clamp,
    fitView: fitView,
    mapView: mapView,
    unmapView: unmapView,
    zoomAt: zoomAt,
    viewToMatrix: viewToMatrix,
    imageToScreenMatrix: imageToScreenMatrix,
    screenToImagePoint: screenToImagePoint,
    imageToScreenPoint: imageToScreenPoint,
    dividerMidScreen: dividerMidScreen,
    reanchorForBaseSwitch: reanchorForBaseSwitch,
    checkSwitchInvariants: checkSwitchInvariants
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = ViewMath;
  }
  if (typeof window !== 'undefined') {
    window.ViewMath = ViewMath;
  }
})();
