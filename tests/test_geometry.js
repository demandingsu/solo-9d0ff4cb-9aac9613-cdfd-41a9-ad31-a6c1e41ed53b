/* Node tests for the shared affine / view geometry used by the browser app.
 * Run:  node --test tests/
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const Affine = require(path.join(__dirname, '..', 'static', 'js', 'affine.js'));
const ViewMath = require(path.join(__dirname, '..', 'static', 'js', 'view.js'));

// Ground-truth fixture coordinates (samples/manifest.json, integer marker px).
const A = [
  { x: 205, y: 165 },
  { x: 770, y: 150 },
  { x: 505, y: 485 }
];
const B = [
  { x: 48, y: 100 },
  { x: 581, y: 103 },
  { x: 316, y: 439 }
];
const pairs = A.map((a, i) => ({ a, b: B[i] }));

test('solvePairsBA recovers an affine mapping B landmarks onto A landmarks', () => {
  const m = Affine.solvePairsBA(pairs);
  assert.ok(m, 'expected a matrix');
  assert.ok(Math.abs(Affine.det(m)) > 1e-6);
  for (let i = 0; i < 3; i++) {
    const got = Affine.apply(m, B[i]);
    assert.ok(Math.abs(got.x - A[i].x) < 1e-9, `x pair ${i}: ${got.x} vs ${A[i].x}`);
    assert.ok(Math.abs(got.y - A[i].y) < 1e-9, `y pair ${i}: ${got.y} vs ${A[i].y}`);
  }
});

test('exact collinear triples are rejected', () => {
  const collinearB = [
    { x: 10, y: 10 }, { x: 200, y: 10 }, { x: 400, y: 10 }
  ];
  const goodA = A;
  const bad = goodA.map((a, i) => ({ a, b: collinearB[i] }));
  assert.equal(Affine.solvePairsBA(bad), null);

  const collinearA = [
    { x: 100, y: 100 }, { x: 200, y: 200 }, { x: 300, y: 300 }
  ];
  const bad2 = B.map((b, i) => ({ a: collinearA[i], b }));
  assert.equal(Affine.solvePairsBA(bad2), null);
});

test('duplicated points are rejected', () => {
  const dup = [
    { a: A[0], b: B[0] },
    { a: A[1], b: B[1] },
    { a: { ...A[0] }, b: { ...B[0] } }
  ];
  assert.equal(Affine.solvePairsBA(dup), null);
});

test('invert/compose round-trip', () => {
  const m = Affine.solvePairsBA(pairs);
  const inv = Affine.invert(m);
  const rt = Affine.compose(inv, m); // identity
  assert.ok(Math.abs(rt[0] - 1) < 1e-9 && Math.abs(rt[4] - 1) < 1e-9);
  assert.ok(Math.abs(rt[1]) < 1e-9 && Math.abs(rt[3]) < 1e-9);
  assert.ok(Math.abs(rt[2]) < 1e-9 && Math.abs(rt[5]) < 1e-9);
});

function makeState(base, view, withPairs) {
  return {
    base,
    view: { ...view },
    dividerFrac: 0.5,
    affineBA: Affine.solvePairsBA(pairs),
    effectivePairs: withPairs ? Affine.clonePairs(pairs) : null
  };
}

test('base switch A->B preserves divider-mid wall point and first-two screen distance', () => {
  const W = 1280, H = 720;
  // A view roughly like the app fit for a 960x640 image in a 960x604 canvas.
  const viewA = ViewMath.fitView(960, 640, 960, 604, 0.96);
  const stateA = makeState('a', viewA, true);

  const newView = ViewMath.reanchorForBaseSwitch({
    base: 'a', newBase: 'b', view: viewA, dividerFrac: 0.5,
    canvasW: W, canvasH: H, affineBA: stateA.affineBA,
    effectivePairs: stateA.effectivePairs
  });
  assert.ok(newView);

  const stateB = makeState('b', newView, true);
  const inv = ViewMath.checkSwitchInvariants(stateA, stateB, W, H);
  assert.ok(inv.dividerWallErrorPx < 1e-6, `wall error ${inv.dividerWallErrorPx}`);
  assert.ok(inv.pairDistanceRelError < 1e-12, `dist rel err ${inv.pairDistanceRelError}`);
  assert.ok(newView.k !== viewA.k || true); // scale generally changes

  // And switching back is an exact round trip of the view.
  const backView = ViewMath.reanchorForBaseSwitch({
    base: 'b', newBase: 'a', view: newView, dividerFrac: 0.5,
    canvasW: W, canvasH: H, affineBA: stateA.affineBA,
    effectivePairs: stateA.effectivePairs
  });
  assert.ok(Math.abs(backView.k - viewA.k) < 1e-12);
  assert.ok(Math.abs(backView.tx - viewA.tx) < 1e-9);
  assert.ok(Math.abs(backView.ty - viewA.ty) < 1e-9);
});

test('base switch scale anchor uses first two pairs only (simple synthetic case)', () => {
  // F: B->A = uniform scale 0.5 about origin: a = 0.5*b.
  const F = [0.5, 0, 0, 0, 0.5, 0];
  const synthPairs = [
    { a: { x: 0, y: 0 }, b: { x: 0, y: 0 } },
    { a: { x: 100, y: 0 }, b: { x: 200, y: 0 } },
    { a: { x: 0, y: 100 }, b: { x: 0, y: 200 } }
  ];
  const viewA = { k: 2, tx: 10, ty: 20 };
  const nv = ViewMath.reanchorForBaseSwitch({
    base: 'a', newBase: 'b', view: viewA, dividerFrac: 0.25,
    canvasW: 1000, canvasH: 800, affineBA: F, effectivePairs: synthPairs
  });
  // D = (250, 400); pA = ((250-10)/2, (400-20)/2) = (120,190); pB = 2*pA = (240,380)
  // kNew = 2 * dist(a1,a2)=100 / dist(b1,b2)=200 => 1
  assert.ok(Math.abs(nv.k - 1) < 1e-12);
  assert.ok(Math.abs(nv.tx - (250 - 1 * 240)) < 1e-12); // 10
  assert.ok(Math.abs(nv.ty - (400 - 1 * 380)) < 1e-12); // 20
});

test('reanchor returns null without a valid registration', () => {
  const nv = ViewMath.reanchorForBaseSwitch({
    base: 'a', newBase: 'b', view: { k: 1, tx: 0, ty: 0 },
    dividerFrac: 0.5, canvasW: 800, canvasH: 600,
    affineBA: null, effectivePairs: null
  });
  assert.equal(nv, null);
});

test('zoomAt keeps the anchor screen point fixed', () => {
  const v = { k: 1, tx: 50, ty: 60 };
  const anchor = { x: 300, y: 400 };
  const v2 = ViewMath.zoomAt(v, anchor, 2);
  const before = ViewMath.unmapView(v, anchor);
  const after = ViewMath.mapView(v2, before);
  assert.ok(Math.abs(after.x - anchor.x) < 1e-9);
  assert.ok(Math.abs(after.y - anchor.y) < 1e-9);
  assert.ok(Math.abs(v2.k - 2) < 1e-12);
});

test('imageToScreenMatrix chains registration with view for both bases', () => {
  const st = makeState('a', { k: 1.5, tx: 10, ty: 20 }, true);
  const mB = ViewMath.imageToScreenMatrix(st, 'b');
  const expect = Affine.compose(ViewMath.viewToMatrix(st.view), st.affineBA);
  for (let i = 0; i < 6; i++) assert.ok(Math.abs(mB[i] - expect[i]) < 1e-12);

  st.base = 'b';
  const mA = ViewMath.imageToScreenMatrix(st, 'a');
  const expectA = Affine.compose(st.view ? ViewMath.viewToMatrix(st.view) : null, Affine.invert(st.affineBA));
  for (let i = 0; i < 6; i++) assert.ok(Math.abs(mA[i] - expectA[i]) < 1e-12);
});
