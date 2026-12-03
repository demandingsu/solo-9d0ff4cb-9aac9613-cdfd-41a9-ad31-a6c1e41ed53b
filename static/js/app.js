/*
 * app.js — Mural comparison workbench front-end.
 *
 * All geometry lives in affine.js / view.js (also unit-tested in Node).
 * This file owns DOM, canvas rendering, pointer/wheel interaction and the
 * registration state machine:
 *   - three ordered clicks per image form three pairs;
 *   - a complete, invertible solve replaces the applied registration;
 *   - a degenerate new set leaves the previous valid registration in place.
 * The view (pan/zoom) is only changed by explicit view actions or by the
 * base-map switch re-anchoring rule; re-selecting landmarks never touches it.
 */
(function () {
  'use strict';

  var Affine = window.Affine;
  var ViewMath = window.ViewMath;

  /* ---------------- State ---------------- */

  var state = {
    images: { a: null, b: null }, // {slot,name,url,img,width,height,serverId}
    base: 'a',                    // 'a' (before/图1) | 'b' (after/图2)
    view: { k: 1, tx: 0, ty: 0 }, // base pixel -> CSS screen (similarity)
    viewInitialized: false,
    dividerFrac: 0.5,
    targetMode: 'auto',           // 'auto' | 'a' | 'b'
    tool: 'mark',                 // 'mark' | 'pan'
    spaceDown: false,
    marksA: [],                   // [{x,y}] ordered clicks on image 1 (max 3)
    marksB: [],                   // [{x,y}] ordered clicks on image 2 (max 3)
    clickLog: [],                 // 'a' | 'b' in chronological order
    affineBA: null,               // [6] F: B pixels -> A pixels (applied)
    effectivePairs: null,         // pairs that produced affineBA
    reg: { phase: 'idle', message: '尚未配准：请在两图上点齐三对地标', fallback: false },
    invariant: null,
    loading: { a: false, b: false } // true while a selection for that side is in flight
  };

  /*
   * Per-side monotonic selection tokens. Every new selection on a side
   * (manual file or a sample batch) takes a new token; only the holder of the
   * latest token may commit its decoded image. Stale results are discarded
   * silently — no state swap, no toast, no status line. The two sides use
   * independent tokens and never block each other.
   */
  var loadSeq = { a: 0, b: 0 };
  // Sample-batch generations: a sample is applied atomically only when BOTH
  // images have decoded and no newer selection (sample or manual) intervened.
  var sampleGen = 0;

  /* ---------------- DOM ---------------- */

  var $ = function (id) { return document.getElementById(id); };
  var canvas = $('canvas');
  var ctx = canvas.getContext('2d');
  var viewer = $('viewer');
  var dividerEl = $('divider');
  var dividerHit = $('divider-hit');
  var dividerRange = $('divider-range');
  var fileA = $('file-a');
  var fileB = $('file-b');
  var statusLine = $('status-line');
  var regStatus = $('reg-status');
  var regMessage = $('reg-message');
  var matrixReadout = $('matrix-readout');
  var invariantReadout = $('invariant-readout');
  var pairList = $('pair-list');
  var pairCount = $('pair-count');
  var zoomLabel = $('zoom-label');
  var toastEl = $('toast');
  var emptyA = $('empty-a');
  var emptyB = $('empty-b');

  var SLOT_NAME = { a: '图1（清理前）', b: '图2（清理后）' };
  var SLOT_COLOR = { a: '#4cc2ff', b: '#ffb454' };

  /* ---------------- Small UI helpers ---------------- */

  var toastTimer = null;
  function toast(message, isError) {
    toastEl.textContent = message;
    toastEl.classList.toggle('is-error', !!isError);
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 3200);
  }

  function setStatus(message, kind) {
    statusLine.textContent = message;
    statusLine.classList.remove('is-ok', 'is-error');
    if (kind === 'ok') statusLine.classList.add('is-ok');
    if (kind === 'error') statusLine.classList.add('is-error');
  }

  function canvasSize() {
    return { w: canvas.clientWidth || viewer.clientWidth, h: canvas.clientHeight || viewer.clientHeight };
  }

  function dividerX() {
    return state.dividerFrac * canvasSize().w;
  }

  function localPos(e) {
    var r = canvas.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  function fmt(n, digits) {
    if (typeof n !== 'number' || !Number.isFinite(n)) return '—';
    return n.toFixed(digits === undefined ? 1 : digits);
  }

  /* ---------------- Image loading (stale-safe, per side) ---------------- */

  function loadImageElement(url) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error('图片解码失败：' + url)); };
      img.src = url;
    });
  }

  function fitCurrentBase() {
    var rec = state.images[state.base];
    if (!rec) return;
    var s = canvasSize();
    state.view = ViewMath.fitView(rec.width, rec.height, s.w, s.h, 0.96);
    state.viewInitialized = true;
    updateZoomLabel();
  }

  function resetRegistrationForImageChange() {
    // The old affine was solved against the previous photo pair; any photo
    // replacement invalidates it together with the base-switch error readout.
    state.affineBA = null;
    state.effectivePairs = null;
    state.invariant = null;
    state.reg = {
      phase: 'idle',
      message: '照片已更换，旧配准已失效：请在两图上重新点齐三对地标。',
      fallback: false
    };
    invariantReadout.innerHTML =
      '换底图校验：照片更换后旧配准与误差读数已失效；重新配准并切换底图后在此显示。';
    updateRegStatus();
  }

  /*
   * Commit one fully decoded photo into its slot. Returns false (and changes
   * nothing) when `token` is no longer the latest selection for that side.
   * Rules implemented here:
   *   - only the newest selection per side may commit; stale results are
   *     discarded without any state change or user prompt;
   *   - the replaced side's landmarks and its undo records are cleared, the
   *     other side's landmarks are preserved;
   *   - any replacement invalidates the registration / invariant readout;
   *   - replacing the non-base photo keeps the current field of view;
   *     replacing the current base photo re-fits the window;
   *   - the first usable photo becomes the base and is fitted to the window.
   */
  function commitSlotImage(slot, token, img, meta) {
    if (token !== loadSeq[slot]) return false;

    var hadBaseImage = !!state.images[state.base];
    var replacingCurrentBase = slot === state.base;
    var oldRec = state.images[slot];
    var rec = {
      slot: slot,
      name: (meta && meta.name) || (meta && meta.url ? meta.url.split('/').pop() : 'image.png'),
      url: meta.url,
      img: img,
      width: (meta && meta.width) || img.naturalWidth,
      height: (meta && meta.height) || img.naturalHeight,
      serverId: (meta && meta.serverId) || null
    };

    state.images[slot] = rec;
    if (oldRec && oldRec.url && oldRec.url.indexOf('blob:') === 0 && oldRec.url !== rec.url) {
      try { URL.revokeObjectURL(oldRec.url); } catch (e) { /* noop */ }
    }

    // Drop this side's landmarks and their undo entries; keep the other side.
    if (slot === 'a') state.marksA = [];
    else state.marksB = [];
    state.clickLog = state.clickLog.filter(function (s) { return s !== slot; });

    resetRegistrationForImageChange();

    if (slot === 'a') emptyA.classList.add('is-hidden');
    if (slot === 'b') emptyB.classList.add('is-hidden');

    if (!hadBaseImage) {
      state.base = slot;
      fitCurrentBase();
    } else if (replacingCurrentBase) {
      fitCurrentBase();
    }
    // else: non-base photo replaced — keep the current view exactly.

    updateBaseButtons();
    renderPairList();
    requestRender();
    return true;
  }

  async function handleFile(slot, file) {
    if (!file) return;
    var isPng = file.type === 'image/png' || /\.png$/i.test(file.name);
    if (!isPng) { toast('仅支持 PNG 格式图片', true); setStatus('打开失败：仅支持 PNG。', 'error'); return; }

    // Newest selection on this side wins; any in-flight selection becomes stale.
    var token = ++loadSeq[slot];
    state.loading[slot] = true;
    // No controls are disabled while loading — the current comparison,
    // landmark edits and selections on the other side stay fully operable.
    setStatus('正在打开 ' + file.name + ' …');

    var localUrl = null;
    try {
      var fd = new FormData();
      fd.append('image', file, file.name);
      var resp = await fetch('/api/upload', { method: 'POST', body: fd });
      var data = await resp.json().catch(function () { return null; });
      if (!resp.ok || !data || !data.ok) {
        throw new Error((data && data.error) || ('服务器返回 ' + resp.status));
      }
      var img = await loadImageElement(data.url);
      if (token !== loadSeq[slot]) return; // superseded: result and prompts void
      var applied = commitSlotImage(slot, token, img, {
        name: data.name || file.name,
        url: data.url,
        serverId: data.id,
        width: data.width,
        height: data.height
      });
      if (applied) {
        setStatus(SLOT_NAME[slot] + '已打开（' + data.width + '×' + data.height + '）。旧配准已失效，请重新点选地标。', 'ok');
        toast(SLOT_NAME[slot] + '新照片已载入');
      }
    } catch (err) {
      // Offline / server issue: still render via a local object URL.
      try {
        localUrl = URL.createObjectURL(file);
        var localImg = await loadImageElement(localUrl);
        if (token !== loadSeq[slot]) {
          try { URL.revokeObjectURL(localUrl); } catch (e2) { /* noop */ }
          return;
        }
        var appliedLocal = commitSlotImage(slot, token, localImg, { name: file.name, url: localUrl });
        if (appliedLocal) {
          setStatus(SLOT_NAME[slot] + '已通过本地方式打开（上传接口不可用，不影响配准）。旧配准已失效，请重新点选地标。', 'ok');
        }
      } catch (err2) {
        if (token !== loadSeq[slot]) return; // stale failure must not prompt
        setStatus('图片打开失败：' + (err2.message || err2) + '；现有照片与操作成果保持不变。', 'error');
        toast('图片打开失败，现有照片未改动', true);
      }
    } finally {
      if (token === loadSeq[slot]) state.loading[slot] = false;
    }
  }

  async function loadSample() {
    // One generation per sample click; per-side tokens also invalidate any
    // manual selection that was in flight on either side.
    var gen = ++sampleGen;
    var tokenA = ++loadSeq.a;
    var tokenB = ++loadSeq.b;
    state.loading.a = true;
    state.loading.b = true;
    setStatus('正在载入示例壁画…');

    try {
      var resp = await fetch('/api/samples');
      var data = await resp.json();
      if (!data || !data.ok || !data.images || data.images.length < 2) {
        throw new Error('示例资源缺失');
      }
      var bySlot = {};
      data.images.forEach(function (im) { bySlot[im.slot] = im; });
      if (!bySlot.a || !bySlot.b) throw new Error('示例资源缺失');

      // Both sides decode independently (neither blocks the other); the batch
      // only proceeds once BOTH are ready.
      var decoded = await Promise.all(['a', 'b'].map(function (slot) {
        return loadImageElement(bySlot[slot].url).then(function (img) {
          return { slot: slot, img: img, im: bySlot[slot] };
        });
      }));

      // A newer sample click or any manual pick voids this whole batch.
      if (gen !== sampleGen || tokenA !== loadSeq.a || tokenB !== loadSeq.b) return;

      var startedEmpty = !state.images.a && !state.images.b;
      decoded.forEach(function (r) {
        commitSlotImage(r.slot, r.slot === 'a' ? tokenA : tokenB, r.img, {
          name: r.im.name,
          url: r.im.url,
          width: r.im.width,
          height: r.im.height
        });
      });
      if (startedEmpty) {
        // Initial framing for a fresh workspace: 图1 as base, fitted once.
        state.base = 'a';
        fitCurrentBase();
        updateBaseButtons();
      }
      setStatus('示例已载入：旧配准已失效，请按编号在两图上重新点击三对相同地标。', 'ok');
      toast('示例壁画已载入（两张同时替换）');
    } catch (err) {
      if (gen !== sampleGen) return; // superseded batch: no prompts, no changes
      // This batch still owns the loading flags; clear them before voiding
      // the in-flight side tokens so late decodes can never partially land.
      state.loading.a = false;
      state.loading.b = false;
      if (tokenA === loadSeq.a) loadSeq.a++;
      if (tokenB === loadSeq.b) loadSeq.b++;
      setStatus('示例载入失败：' + err.message + '；本次示例不生效，现有照片与操作成果保持不变。', 'error');
      toast('示例载入失败，现有照片未改动', true);
    } finally {
      if (tokenA === loadSeq.a) state.loading.a = false;
      if (tokenB === loadSeq.b) state.loading.b = false;
    }
  }

  /* ---------------- Landmark state machine ---------------- */

  function buildPairs() {
    var n = Math.min(state.marksA.length, state.marksB.length);
    var pairs = [];
    for (var i = 0; i < n; i++) {
      pairs.push({ a: { x: state.marksA[i].x, y: state.marksA[i].y },
                   b: { x: state.marksB[i].x, y: state.marksB[i].y } });
    }
    return pairs;
  }

  function addMark(slot, point) {
    var arr = slot === 'a' ? state.marksA : state.marksB;
    if (arr.length >= 3) {
      toast(SLOT_NAME[slot] + ' 已点满 3 个地标；可「撤销上一点」或「清空重选」。', true);
      return false;
    }
    arr.push({ x: point.x, y: point.y });
    state.clickLog.push(slot);
    renderPairList();
    refreshRegUiAfterEdit();
    maybeAttemptRegistration();
    requestRender();
    return true;
  }

  function undoLast() {
    var slot = state.clickLog.pop();
    if (!slot) { toast('没有可撤销的点'); return; }
    var arr = slot === 'a' ? state.marksA : state.marksB;
    arr.pop();
    renderPairList();
    refreshRegUiAfterEdit();
    requestRender();
    setStatus('已撤销一个地标点；底图视野保持不变。');
  }

  function clearMarks() {
    state.marksA = [];
    state.marksB = [];
    state.clickLog = [];
    // The last VALID registration stays applied (spec: 新地标失败时沿用;
    // clearing to re-select likewise keeps the working registration).
    if (state.affineBA) {
      state.reg = {
        phase: 'warn',
        message: '地标已清空，正在重新点选；画面继续沿用最近一组有效配准，点齐三对后自动更新。',
        fallback: true
      };
    } else {
      state.reg = { phase: 'idle', message: '尚未配准：请在两图上点齐三对地标', fallback: false };
    }
    renderPairList();
    updateRegStatus();
    requestRender();
    setStatus('已清空全部地标，底图视野与当前有效配准均保持原样。');
    toast('已清空地标，可重新点选');
  }

  function refreshRegUiAfterEdit() {
    var complete = state.marksA.length === 3 && state.marksB.length === 3;
    if (!complete) {
      if (state.affineBA) {
        state.reg = {
          phase: 'warn',
          message: '地标点选进行中（图1 ' + state.marksA.length + '/3，图2 ' + state.marksB.length + '/3）；画面仍使用最近一组有效配准。',
          fallback: true
        };
      } else {
        state.reg = {
          phase: 'idle',
          message: '点选进度：图1 ' + state.marksA.length + '/3，图2 ' + state.marksB.length + '/3。三对齐全后自动仿射配准。',
          fallback: false
        };
      }
      updateRegStatus();
    }
  }

  function maybeAttemptRegistration() {
    if (state.marksA.length !== 3 || state.marksB.length !== 3) return;
    var pairs = buildPairs();
    var m = Affine.solvePairsBA(pairs);
    if (m) {
      state.affineBA = m;
      state.effectivePairs = Affine.clonePairs(pairs);
      state.reg = {
        phase: 'ok',
        message: '三对地标确定了可逆仿射，配准已应用（det=' + fmt(Affine.det(m), 6) + '）。可切换底图或拖线核对。',
        fallback: false
      };
      setStatus('仿射配准成功：三对地标非共线、变换可逆，对齐已更新。', 'ok');
      toast('配准成功');
    } else {
      var had = !!state.affineBA;
      state.reg = {
        phase: 'error',
        fallback: had,
        message: had
          ? '新的三对地标无法确定可逆配准（三点共线 / 重合 / 退化），已沿用上一组有效配准。'
          : '新的三对地标无法确定可逆配准（三点共线 / 重合 / 退化）；当前还没有有效配准，请重新点选。'
      };
      setStatus(had ? '配准失败：新地标退化，已保留上一组有效配准。' : '配准失败：地标退化，请重新点选。', 'error');
      toast(had ? '配准失败，已保留上一组有效配准' : '配准失败：地标共线或退化', true);
    }
    updateRegStatus();
    updateMatrixReadout();
  }

  /* ---------------- Base switch ---------------- */

  function snapshotState() {
    return {
      base: state.base,
      view: { k: state.view.k, tx: state.view.tx, ty: state.view.ty },
      dividerFrac: state.dividerFrac,
      affineBA: state.affineBA,
      effectivePairs: state.effectivePairs
    };
  }

  function switchBase(newBase) {
    if (newBase !== 'a' && newBase !== 'b') return;
    if (state.base === newBase) return;
    if (!state.images[newBase]) { toast(SLOT_NAME[newBase] + ' 尚未打开', true); return; }

    var s = canvasSize();
    var before = snapshotState();
    var newView = null;
    if (state.affineBA && state.effectivePairs && state.effectivePairs.length >= 2) {
      newView = ViewMath.reanchorForBaseSwitch({
        base: state.base,
        newBase: newBase,
        view: state.view,
        dividerFrac: state.dividerFrac,
        canvasW: s.w,
        canvasH: s.h,
        affineBA: state.affineBA,
        effectivePairs: state.effectivePairs
      });
    }
    if (!newView) {
      // Before any valid registration there is no wall correspondence to
      // anchor with; frame the newly chosen base image instead.
      var rec = state.images[newBase];
      newView = ViewMath.fitView(rec.width, rec.height, s.w, s.h, 0.96);
    }

    state.base = newBase;
    state.view = newView;
    updateBaseButtons();
    updateZoomLabel();

    var after = snapshotState();
    var inv = ViewMath.checkSwitchInvariants(before, after, s.w, s.h);
    state.invariant = inv;
    renderInvariant(inv, newBase);

    setStatus(
      '底图已切换为' + SLOT_NAME[newBase] + '：分界中点仍指向墙上同一处（误差 ' +
      fmt(inv.dividerWallErrorPx, 6) + ' px），前两地标屏距 ' +
      fmt(inv.pairDistanceAfter, 2) + ' px（相对误差 ' +
      (inv.pairDistanceRelError * 100).toExponential(2) + '%）。',
      inv.pairDistanceRelError < 1e-8 && inv.dividerWallErrorPx < 1e-4 ? 'ok' : 'error'
    );
    requestRender();
  }

  function renderInvariant(inv, newBase) {
    var good = inv.pairDistanceRelError < 1e-8 && inv.dividerWallErrorPx < 1e-4;
    invariantReadout.classList.toggle('is-good', good);
    invariantReadout.classList.toggle('is-bad', !good);
    invariantReadout.innerHTML =
      '已切换到底图 <b>' + SLOT_NAME[newBase] + '</b><br>' +
      '分界中点对应墙点误差：<b>' + fmt(inv.dividerWallErrorPx, 8) + ' px</b><br>' +
      '前两地标屏距：' + fmt(inv.pairDistanceBefore, 3) + ' → <b>' +
      fmt(inv.pairDistanceAfter, 3) + ' px</b>（相对误差 ' +
      (inv.pairDistanceRelError * 100).toExponential(2) + '%）';
  }

  /* ---------------- Side panel rendering ---------------- */

  function renderPairList() {
    pairCount.textContent = Math.min(state.marksA.length, state.marksB.length) + ' / 3';
    var html = '';
    for (var i = 0; i < 3; i++) {
      var a = state.marksA[i];
      var b = state.marksB[i];
      var complete = !!(a && b);
      html += '<li class="pair-row' + (complete ? ' is-complete' : '') + '" data-pair-i="' + i + '">' +
        '<span class="pair-num">' + (i + 1) + '</span>' +
        '<span class="pair-coords">' +
          '<span class="ca">图1 (' + (a ? fmt(a.x) + ', ' + fmt(a.y) : '—') + ')</span><br>' +
          '<span class="cb">图2 (' + (b ? fmt(b.x) + ', ' + fmt(b.y) : '—') + ')</span>' +
        '</span>' +
        '<span class="pair-flag">' + (complete ? '成对' : '待点') + '</span>' +
        '</li>';
    }
    pairList.innerHTML = html;
  }

  function updateRegStatus() {
    regStatus.setAttribute('data-state', state.reg.phase === 'ok' ? 'ok'
      : state.reg.phase === 'error' ? 'error'
      : state.reg.phase === 'warn' ? 'warn' : 'idle');
    regMessage.textContent = state.reg.message;
    updateMatrixReadout();
  }

  function updateMatrixReadout() {
    if (state.affineBA) {
      var m = state.affineBA;
      matrixReadout.textContent =
        'F (图2 B → 图1 A) =\n' +
        '[ ' + fmt(m[0], 5) + '  ' + fmt(m[1], 5) + '  ' + fmt(m[2], 4) + ' ]\n' +
        '[ ' + fmt(m[3], 5) + '  ' + fmt(m[4], 5) + '  ' + fmt(m[5], 4) + ' ]\n' +
        'det = ' + fmt(Affine.det(m), 6) +
        (state.reg.fallback ? '\n（当前生效：上一组有效配准）' : '');
    } else {
      matrixReadout.textContent = 'F (图2 → 图1)：—';
    }
  }

  function updateBaseButtons() {
    var ba = $('base-a'), bb = $('base-b');
    ba.classList.toggle('is-active', state.base === 'a');
    bb.classList.toggle('is-active', state.base === 'b');
    ba.setAttribute('aria-pressed', state.base === 'a' ? 'true' : 'false');
    bb.setAttribute('aria-pressed', state.base === 'b' ? 'true' : 'false');
    ba.disabled = !state.images.a;
    bb.disabled = !state.images.b;
  }

  function updateTargetButtons() {
    ['auto', 'a', 'b'].forEach(function (mode) {
      var btn = $('target-' + mode);
      var active = state.targetMode === mode;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function updateZoomLabel() {
    zoomLabel.textContent = Math.round(state.view.k * 100) + '%';
  }

  function syncDividerDom() {
    dividerEl.style.left = (state.dividerFrac * 100) + '%';
    dividerRange.value = String(Math.round(state.dividerFrac * 1000));
  }

  /* ---------------- Canvas rendering ---------------- */

  var renderQueued = false;
  function requestRender() {
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(function () {
      renderQueued = false;
      render();
    });
  }

  function render() {
    var s = canvasSize();
    var cw = Math.max(1, s.w), ch = Math.max(1, s.h);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var bw = Math.round(cw * dpr), bh = Math.round(ch * dpr);
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);

    var dX = state.dividerFrac * cw;

    drawImageClipped('a', 'left', dX, cw, ch, dpr);
    drawImageClipped('b', 'right', dX, cw, ch, dpr);
    drawMarkersClipped('a', state.marksA, SLOT_COLOR.a, 'left', dX, cw, ch, dpr);
    drawMarkersClipped('b', state.marksB, SLOT_COLOR.b, 'right', dX, cw, ch, dpr);
  }

  function drawImageClipped(slot, side, dX, cw, ch, dpr) {
    var rec = state.images[slot];
    if (!rec || !rec.img) return;
    var m = ViewMath.imageToScreenMatrix(state, slot);
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.beginPath();
    if (side === 'left') ctx.rect(0, 0, dX, ch);
    else ctx.rect(dX, 0, cw - dX, ch);
    ctx.clip();
    ctx.transform(m[0], m[3], m[1], m[4], m[2], m[5]);
    ctx.imageSmoothingEnabled = true;
    try { ctx.imageSmoothingQuality = 'high'; } catch (e) { /* older browsers */ }
    ctx.drawImage(rec.img, 0, 0, rec.width, rec.height);
    ctx.restore();
  }

  function drawMarkersClipped(slot, pts, color, side, dX, cw, ch, dpr) {
    if (!pts || !pts.length) return;
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.beginPath();
    if (side === 'left') ctx.rect(0, 0, dX, ch);
    else ctx.rect(dX, 0, cw - dX, ch);
    ctx.clip();
    for (var i = 0; i < pts.length; i++) {
      var sp = ViewMath.imageToScreenPoint(state, slot, pts[i]);
      if (!sp) continue;
      drawMarker(sp.x, sp.y, i + 1, color);
    }
    ctx.restore();
  }

  function drawMarker(x, y, label, color) {
    // outer halo
    ctx.beginPath();
    ctx.arc(x, y, 11, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(8,10,15,0.55)';
    ctx.fill();
    // numbered disc
    ctx.beginPath();
    ctx.arc(x, y, 8.5, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = '#0c0f16';
    ctx.stroke();
    // label
    ctx.font = '700 11px ui-sans-serif, system-ui, "PingFang SC", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = '#0c0f16';
    ctx.fillText(String(label), x, y + 0.5);
  }

  /* ---------------- Pointer / wheel interaction ---------------- */

  var pointers = new Map();
  var gesture = null;

  function resolveTargetSlot(screenX) {
    if (state.targetMode === 'a' || state.targetMode === 'b') return state.targetMode;
    return screenX < dividerX() ? 'a' : 'b';
  }

  canvas.addEventListener('contextmenu', function (e) { e.preventDefault(); });

  canvas.addEventListener('pointerdown', function (e) {
    var p = localPos(e);
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* noop */ }
    pointers.set(e.pointerId, p);

    if (pointers.size === 1) {
      gesture = {
        kind: 'single',
        id: e.pointerId,
        start: p,
        last: p,
        moved: false,
        panForce: state.tool === 'pan' || state.spaceDown || e.button === 1 || e.button === 2
      };
    } else if (pointers.size === 2) {
      var ids = Array.from(pointers.keys());
      var p1 = pointers.get(ids[0]), p2 = pointers.get(ids[1]);
      gesture = {
        kind: 'pinch',
        startDist: Math.hypot(p2.x - p1.x, p2.y - p1.y),
        startMid: { x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 },
        startView: { k: state.view.k, tx: state.view.tx, ty: state.view.ty }
      };
    }
  });

  canvas.addEventListener('pointermove', function (e) {
    if (!pointers.has(e.pointerId)) return;
    var p = localPos(e);
    pointers.set(e.pointerId, p);
    if (!gesture) return;

    if (gesture.kind === 'pinch' && pointers.size >= 2) {
      var ids = Array.from(pointers.keys());
      var q1 = pointers.get(ids[0]), q2 = pointers.get(ids[1]);
      var dist = Math.hypot(q2.x - q1.x, q2.y - q1.y);
      var mid = { x: (q1.x + q2.x) / 2, y: (q1.y + q2.y) / 2 };
      if (gesture.startDist > 1) {
        var k = ViewMath.clamp(gesture.startView.k * dist / gesture.startDist,
          ViewMath.K_MIN, ViewMath.K_MAX);
        var base = ViewMath.unmapView(gesture.startView, gesture.startMid);
        state.view = { k: k, tx: mid.x - k * base.x, ty: mid.y - k * base.y };
        updateZoomLabel();
        requestRender();
      }
      return;
    }

    if (gesture.kind === 'single' && gesture.id === e.pointerId) {
      var dx = p.x - gesture.last.x;
      var dy = p.y - gesture.last.y;
      gesture.last = p;
      if (Math.hypot(p.x - gesture.start.x, p.y - gesture.start.y) > 5) gesture.moved = true;
      if (gesture.panForce || gesture.moved) {
        state.view.tx += dx;
        state.view.ty += dy;
        canvas.classList.add('is-panning');
        requestRender();
      }
    }
  });

  function endPointer(e) {
    var p = localPos(e);
    var endedGesture = gesture;
    var wasSingle = endedGesture && endedGesture.kind === 'single' && endedGesture.id === e.pointerId;
    pointers.delete(e.pointerId);
    try { canvas.releasePointerCapture(e.pointerId); } catch (err) { /* noop */ }
    canvas.classList.remove('is-panning');

    if (wasSingle) {
      var isLeftClick = e.button === 0 || e.pointerType === 'touch' || e.pointerType === 'pen';
      if (!endedGesture.moved && !endedGesture.panForce && isLeftClick) {
        handleCanvasTap(p);
      }
      gesture = null;
    } else if (endedGesture && endedGesture.kind === 'pinch') {
      if (pointers.size === 1) {
        var entry = pointers.entries().next();
        var id = entry.value[0], pt = entry.value[1];
        gesture = { kind: 'single', id: id, start: pt, last: pt, moved: true, panForce: false };
      } else {
        gesture = null;
      }
    }
  }
  canvas.addEventListener('pointerup', endPointer);
  canvas.addEventListener('pointercancel', function (e) {
    pointers.delete(e.pointerId);
    gesture = null;
    canvas.classList.remove('is-panning');
  });

  function handleCanvasTap(p) {
    if (!state.images.a || !state.images.b) {
      toast('请先打开两张 PNG（或载入示例）', true);
      setStatus('两张图片都打开后才能点选地标。', 'error');
      return;
    }
    var slot = resolveTargetSlot(p.x);
    var pt = ViewMath.screenToImagePoint(state, slot, p);
    if (!pt || !Number.isFinite(pt.x) || !Number.isFinite(pt.y)) {
      toast('该点无法映射到图片坐标', true);
      return;
    }
    addMark(slot, pt);
  }

  canvas.addEventListener('wheel', function (e) {
    e.preventDefault();
    var p = localPos(e);
    var delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
    var factor = Math.exp(-delta * 0.0015);
    state.view = ViewMath.zoomAt(state.view, p, factor);
    updateZoomLabel();
    requestRender();
  }, { passive: false });

  /* ---------------- Divider dragging ---------------- */

  var dividerDrag = false;
  function moveDividerToClientX(clientX) {
    var r = canvas.getBoundingClientRect();
    var x = Math.max(0, Math.min(r.width, clientX - r.left));
    state.dividerFrac = r.width > 0 ? x / r.width : 0.5;
    syncDividerDom();
    requestRender();
  }
  dividerHit.addEventListener('pointerdown', function (e) {
    e.preventDefault();
    e.stopPropagation();
    dividerDrag = true;
    dividerHit.classList.add('is-dragging');
    try { dividerHit.setPointerCapture(e.pointerId); } catch (err) { /* noop */ }
    moveDividerToClientX(e.clientX);
  });
  dividerHit.addEventListener('pointermove', function (e) {
    if (!dividerDrag) return;
    e.preventDefault();
    moveDividerToClientX(e.clientX);
  });
  function endDividerDrag(e) {
    if (!dividerDrag) return;
    dividerDrag = false;
    dividerHit.classList.remove('is-dragging');
    try { dividerHit.releasePointerCapture(e.pointerId); } catch (err) { /* noop */ }
    setStatus('分界线已移动到 ' + Math.round(state.dividerFrac * 100) + '% 位置。');
  }
  dividerHit.addEventListener('pointerup', endDividerDrag);
  dividerHit.addEventListener('pointercancel', endDividerDrag);

  dividerRange.addEventListener('input', function () {
    state.dividerFrac = Number(dividerRange.value) / 1000;
    syncDividerDom();
    requestRender();
  });

  /* ---------------- Toolbar wiring ---------------- */

  $('btn-open-a').addEventListener('click', function () { fileA.click(); });
  $('btn-open-b').addEventListener('click', function () { fileB.click(); });
  $('empty-open-a').addEventListener('click', function () { fileA.click(); });
  $('empty-open-b').addEventListener('click', function () { fileB.click(); });
  emptyA.addEventListener('click', function (e) { if (e.target === emptyA) fileA.click(); });
  emptyB.addEventListener('click', function (e) { if (e.target === emptyB) fileB.click(); });

  fileA.addEventListener('change', function () {
    if (fileA.files && fileA.files[0]) handleFile('a', fileA.files[0]);
    fileA.value = '';
  });
  fileB.addEventListener('change', function () {
    if (fileB.files && fileB.files[0]) handleFile('b', fileB.files[0]);
    fileB.value = '';
  });

  $('btn-sample').addEventListener('click', loadSample);
  $('base-a').addEventListener('click', function () { switchBase('a'); });
  $('base-b').addEventListener('click', function () { switchBase('b'); });

  ['auto', 'a', 'b'].forEach(function (mode) {
    $('target-' + mode).addEventListener('click', function () {
      state.targetMode = mode;
      updateTargetButtons();
      setStatus('地标点选目标：' + (mode === 'auto' ? '按分界线所在侧自动判定'
        : mode === 'a' ? '强制点到图1（清理前）' : '强制点到图2（清理后）') + '。');
    });
  });

  $('btn-undo').addEventListener('click', undoLast);
  $('btn-clear').addEventListener('click', clearMarks);

  function zoomByCenter(factor) {
    var s = canvasSize();
    state.view = ViewMath.zoomAt(state.view, { x: s.w / 2, y: s.h / 2 }, factor);
    updateZoomLabel();
    requestRender();
  }
  $('zoom-in').addEventListener('click', function () { zoomByCenter(1.2); });
  $('zoom-out').addEventListener('click', function () { zoomByCenter(1 / 1.2); });
  $('btn-fit').addEventListener('click', function () {
    var rec = state.images[state.base];
    if (!rec) { toast('当前底图尚未打开', true); return; }
    var s = canvasSize();
    state.view = ViewMath.fitView(rec.width, rec.height, s.w, s.h, 0.96);
    state.viewInitialized = true;
    updateZoomLabel();
    requestRender();
    setStatus('视图已适应' + SLOT_NAME[state.base] + '窗口（此操作仅由「适应窗口」触发）。');
  });

  /* Keyboard shortcuts (only when focus is not in a form control). */
  window.addEventListener('keydown', function (e) {
    var t = e.target;
    var typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
    if (e.code === 'Space' && (!t || t === document.body || t === canvas)) {
      state.spaceDown = true;
      canvas.classList.add('tool-pan');
      e.preventDefault();
    } else if (!typing && (e.key === '+' || e.key === '=')) {
      zoomByCenter(1.2);
    } else if (!typing && e.key === '-') {
      zoomByCenter(1 / 1.2);
    } else if (!typing && (e.key === 'f' || e.key === 'F')) {
      $('btn-fit').click();
    }
  });
  window.addEventListener('keyup', function (e) {
    if (e.code === 'Space') {
      state.spaceDown = false;
      canvas.classList.remove('tool-pan');
    }
  });

  /* ---------------- Resize ---------------- */

  if (typeof ResizeObserver !== 'undefined') {
    var ro = new ResizeObserver(function () { requestRender(); });
    ro.observe(viewer);
  }
  window.addEventListener('resize', requestRender);

  /* ---------------- Boot / public test API ---------------- */

  syncDividerDom();
  updateBaseButtons();
  updateTargetButtons();
  renderPairList();
  updateRegStatus();
  updateMatrixReadout();
  updateZoomLabel();
  requestRender();

  // Deterministic hooks for automated verification / assistive tooling.
  window.__MURAL__ = {
    state: state,
    // Monotonic per-side selection tokens + sample generations; tests use
    // these to drive and verify the "last selection wins" race rules.
    loadSeq: loadSeq,
    sampleGen: function () { return sampleGen; },
    api: {
      loadSample: loadSample,
      handleFile: handleFile,
      addMark: addMark,
      undoLast: undoLast,
      clearMarks: clearMarks,
      switchBase: switchBase,
      setTargetMode: function (mode) { state.targetMode = mode; updateTargetButtons(); },
      setDividerFrac: function (f) { state.dividerFrac = Math.max(0, Math.min(1, f)); syncDividerDom(); requestRender(); },
      zoomByCenter: zoomByCenter,
      fitView: function () { $('btn-fit').click(); },
      attemptRegistration: maybeAttemptRegistration,
      geometry: {
        canvasSize: canvasSize,
        dividerX: dividerX,
        dividerMidScreen: function () { var s = canvasSize(); return ViewMath.dividerMidScreen(state, s.w, s.h); },
        screenToImage: function (slot, x, y) { return ViewMath.screenToImagePoint(state, slot, { x: x, y: y }); },
        imageToScreen: function (slot, x, y) { return ViewMath.imageToScreenPoint(state, slot, { x: x, y: y }); }
      }
    }
  };
  window.muralApp = window.__MURAL__;
})();
