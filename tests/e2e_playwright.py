#!/usr/bin/env python3
"""End-to-end self-tests for the mural comparison app (Playwright/Chromium).

Runs against an already-started server (default http://127.0.0.1:8000):

    PLAYWRIGHT_BROWSERS_PATH=/tmp/pw-browsers \
    LD_LIBRARY_PATH=/tmp/chromelibs/lib/x86_64-linux-gnu:/tmp/chromelibs/usr/lib/x86_64-linux-gnu: \
    XDG_DATA_HOME=/tmp/xdg-data \
    /tmp/venv/bin/python tests/e2e_playwright.py

Screenshots land in tests/shots/. Exits non-zero if any check fails.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "samples" / "manifest.json").read_text(encoding="utf-8"))
A_LM = [(p["x"], p["y"]) for p in MANIFEST["slots"]["a"]["landmarks"]]
B_LM = [(p["x"], p["y"]) for p in MANIFEST["slots"]["b"]["landmarks"]]
PAIRS = [{"a": {"x": a[0], "y": a[1]}, "b": {"x": b[0], "y": b[1]}}
         for a, b in zip(A_LM, B_LM)]
BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
SHOTS = ROOT / "tests" / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)

CHECKS: list[tuple[str, bool, str]] = []
PAGE_ERRORS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))


def click_image_point(page, slot: str, x: float, y: float) -> None:
    """Real mouse click at the screen position of an image pixel."""
    sx = page.evaluate(
        "([s,x,y]) => window.__MURAL__.api.geometry.imageToScreen(s,x,y)",
        [slot, x, y],
    )
    box = page.locator("#canvas").bounding_box()
    page.mouse.click(box["x"] + sx["x"], box["y"] + sx["y"])
    page.wait_for_timeout(70)


def upload_samples(page) -> None:
    page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
    page.wait_for_function("() => !!(window.__MURAL__ && window.__MURAL__.state.images.a)", timeout=15000)
    page.locator('[data-testid="upload-b"]').set_input_files(str(ROOT / "samples" / "after.png"))
    page.wait_for_function(
        "() => !!(window.__MURAL__.state.images.a && window.__MURAL__.state.images.b)",
        timeout=15000,
    )
    page.wait_for_timeout(300)


def mark_good_pairs(page, mode: str = "forced") -> None:
    if mode == "forced-a-b":
        page.click('[data-testid="target-a"]')
        for x, y in A_LM:
            click_image_point(page, "a", x, y)
        page.click('[data-testid="target-b"]')
        for x, y in B_LM:
            click_image_point(page, "b", x, y)
    elif mode == "auto":
        page.click('[data-testid="target-auto"]')
        for x, y in A_LM:
            click_image_point(page, "a", x, y)
        for x, y in B_LM:
            click_image_point(page, "b", x, y)


def reg_state(page) -> str:
    return page.locator('[data-testid="reg-status"]').get_attribute("data-state") or ""


def run() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--force-color-profile=srgb"],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 760}, device_scale_factor=1)
        context.on("page", lambda p: p.on("pageerror", lambda e: PAGE_ERRORS.append(str(e))))

        # ------------------------------------------------------------ Scenario 1
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"scenario1: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        page.wait_for_selector("#canvas")
        check("page title", "仿射配准" in page.title(), page.title())

        upload_samples(page)
        st = page.evaluate("() => ({base: window.__MURAL__.state.base, "
                            "wa: window.__MURAL__.state.images.a.width, "
                            "wb: window.__MURAL__.state.images.b.width})")
        check("both images uploaded via /api/upload", st["wa"] == 960 and st["wb"] == 680, str(st))
        check("default base is image A", st["base"] == "a", st["base"])

        mark_good_pairs(page, "forced-a-b")
        page.wait_for_selector('[data-testid="reg-status"][data-state="ok"]', timeout=8000)
        check("three good pairs -> registration ok", reg_state(page) == "ok", reg_state(page))

        affine = page.evaluate("() => window.__MURAL__.state.affineBA")
        resid = 0.0
        for a, b in zip(A_LM, B_LM):
            x = affine[0] * b[0] + affine[1] * b[1] + affine[2]
            y = affine[3] * b[0] + affine[4] * b[1] + affine[5]
            resid = max(resid, abs(x - a[0]), abs(y - a[1]))
        check("solved affine fits clicked integer landmarks", resid < 1e-3, f"resid={resid}")

        # JS client solver vs Python /api/register parity on the ACTUAL clicked
        # point pairs (recovered through the pointer inverse mapping).
        actual_pairs = page.evaluate(
            """() => {
                const s = window.__MURAL__.state;
                const n = Math.min(s.marksA.length, s.marksB.length);
                return Array.from({length: n}, (_, i) => ({a: s.marksA[i], b: s.marksB[i]}));
            }"""
        )
        server_res = page.evaluate(
            """async (pairs) => {
                const r = await fetch('/api/register', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({pairs})});
                return await r.json();
            }""",
            actual_pairs,
        )
        check("server /api/register returns ok", server_res.get("ok") is True, str(server_res)[:200])
        if server_res.get("ok"):
            maxdiff = max(abs(a - b) for a, b in zip(affine, server_res["affine"]))
            check("JS and Python affine solvers agree on clicked pairs", maxdiff < 1e-9, f"maxdiff={maxdiff}")

        page.screenshot(path=str(SHOTS / "01_registered_baseA.png"))

        # ---- Base switch invariants (the core contract) ----
        # Measure against the app's OWN effective pairs (the clicked/recovered
        # coordinates), which are the pairs the re-anchoring rule is defined on.
        before = page.evaluate(
            """() => {
                const M = window.__MURAL__, g = M.api.geometry;
                const p0 = M.state.effectivePairs[0], p1 = M.state.effectivePairs[1];
                const s = g.canvasSize();
                const d = M.state.dividerFrac * s.w;
                const pA = g.screenToImage('a', d, s.h/2);
                const q1 = g.imageToScreen('a', p0.a.x, p0.a.y);
                const q2 = g.imageToScreen('a', p1.a.x, p1.a.y);
                return {view: {...M.state.view}, pA, d, H: s.h, W: s.w,
                        dist: Math.hypot(q2.x-q1.x, q2.y-q1.y)};
            }"""
        )
        page.click('[data-testid="base-b"]')
        page.wait_for_function("() => window.__MURAL__.state.base === 'b'", timeout=3000)
        page.wait_for_timeout(200)
        after = page.evaluate(
            """() => {
                const M = window.__MURAL__, g = M.api.geometry, Aff = window.Affine;
                const p0 = M.state.effectivePairs[0], p1 = M.state.effectivePairs[1];
                const s = g.canvasSize();
                const d = M.state.dividerFrac * s.w;
                const pB = g.screenToImage('b', d, s.h/2);
                const pAwall = Aff.apply(M.state.affineBA, pB);
                const q1 = g.imageToScreen('b', p0.b.x, p0.b.y);
                const q2 = g.imageToScreen('b', p1.b.x, p1.b.y);
                return {view: {...M.state.view}, pB, pAwall,
                        dist: Math.hypot(q2.x-q1.x, q2.y-q1.y),
                        inv: M.state.invariant};
            }"""
        )
        wall_err = math.hypot(after["pAwall"]["x"] - before["pA"]["x"],
                               after["pAwall"]["y"] - before["pA"]["y"])
        dist_rel = abs(after["dist"] - before["dist"]) / before["dist"]
        check("switch A->B: divider midpoint maps to same wall point", wall_err < 1e-4,
              f"wall_err={wall_err:.2e} px")
        check("switch A->B: first-two landmark screen distance kept", dist_rel < 1e-9,
              f"before={before['dist']:.6f} after={after['dist']:.6f} rel={dist_rel:.2e}")
        check("invariant panel reports good",
              "is-good" in (page.locator('[data-testid="invariant-readout"]').get_attribute("class") or ""))
        check("view actually re-anchored (scale changed for this fixture)",
              abs(after["view"]["k"] - before["view"]["k"]) > 1e-6,
              f"k {before['view']['k']:.6f} -> {after['view']['k']:.6f}")
        page.screenshot(path=str(SHOTS / "02_switched_baseB.png"))

        # Round trip back to A restores the original view exactly.
        page.click('[data-testid="base-a"]')
        page.wait_for_function("() => window.__MURAL__.state.base === 'a'", timeout=3000)
        back = page.evaluate("() => ({...window.__MURAL__.state.view})")
        rt_err = max(abs(back["k"] - before["view"]["k"]),
                     abs(back["tx"] - before["view"]["tx"]),
                     abs(back["ty"] - before["view"]["ty"]))
        check("switch B->A round-trip restores view", rt_err < 1e-6, f"rt_err={rt_err:.2e}")

        # ---- Pan / zoom / divider drag real interactions ----
        # Pick a canvas point clear of the divider hit strip (which sits at
        # the horizontal center and would otherwise swallow the events).
        box = page.locator("#canvas").bounding_box()
        cx, cy = box["x"] + 220, box["y"] + 260
        k0 = page.evaluate("() => window.__MURAL__.state.view.k")
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -500)
        page.wait_for_timeout(250)
        k1 = page.evaluate("() => window.__MURAL__.state.view.k")
        check("wheel zoom changes scale", k1 > k0 * 1.01, f"k {k0:.4f} -> {k1:.4f}")

        t0 = page.evaluate("() => ({...window.__MURAL__.state.view})")
        page.mouse.move(cx, cy)
        page.mouse.down()
        for i in range(1, 7):
            page.mouse.move(cx + 10 * i, cy + 5 * i)
            page.wait_for_timeout(20)
        page.mouse.up()
        page.wait_for_timeout(150)
        t1 = page.evaluate("() => ({...window.__MURAL__.state.view})")
        pan_dx = t1["tx"] - t0["tx"]
        pan_dy = t1["ty"] - t0["ty"]
        check("drag pans the view", abs(pan_dx - 60) < 10 and abs(pan_dy - 30) < 10,
              f"dx={pan_dx:.1f} dy={pan_dy:.1f}")

        f0 = page.evaluate("() => window.__MURAL__.state.dividerFrac")
        hb = page.locator('[data-testid="divider-handle"]').bounding_box()
        hx, hy = hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2
        page.mouse.move(hx, hy)
        page.mouse.down()
        for i in range(1, 7):
            page.mouse.move(hx + 25 * i, hy)
            page.wait_for_timeout(15)
        page.mouse.up()
        page.wait_for_timeout(150)
        f1 = page.evaluate("() => window.__MURAL__.state.dividerFrac")
        expect_df = 150 / box["width"]
        check("divider handle drag moves divider", abs((f1 - f0) - expect_df) < 0.02,
              f"frac {f0:.3f} -> {f1:.3f}, expected delta {expect_df:.3f}")
        page.screenshot(path=str(SHOTS / "03_pan_zoom_divider.png"))
        page.close()

        # ------------------------------------------------------------ Scenario 2
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"scenario2: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_samples(page)
        mark_good_pairs(page, "forced-a-b")
        page.wait_for_selector('[data-testid="reg-status"][data-state="ok"]', timeout=8000)
        affine_good = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        pairs_good = page.evaluate("() => JSON.stringify(window.__MURAL__.state.effectivePairs)")

        # Re-select: clear must keep the base view untouched.
        view_before_clear = page.evaluate("() => JSON.stringify(window.__MURAL__.state.view)")
        page.click('[data-testid="clear-marks"]')
        page.wait_for_timeout(150)
        marks_after_clear = page.evaluate(
            "() => [window.__MURAL__.state.marksA.length, window.__MURAL__.state.marksB.length]")
        view_after_clear = page.evaluate("() => JSON.stringify(window.__MURAL__.state.view)")
        affine_after_clear = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        check("clear empties marks", marks_after_clear == [0, 0], str(marks_after_clear))
        check("clear keeps base view exactly", view_before_clear == view_after_clear)
        check("clear keeps last valid registration", affine_good == affine_after_clear)

        # New degenerate set: three collinear points on each image.
        page.click('[data-testid="target-a"]')
        for x, y in [(120, 120), (320, 120), (560, 120)]:
            click_image_point(page, "a", x, y)
        page.click('[data-testid="target-b"]')
        for x, y in [(140, 140), (380, 140), (560, 140)]:
            click_image_point(page, "b", x, y)
        page.wait_for_selector('[data-testid="reg-status"][data-state="error"]', timeout=8000)
        msg = page.locator('[data-testid="reg-message"]').inner_text()
        check("degenerate new set shows error status", reg_state(page) == "error", reg_state(page))
        check("failure message says previous registration retained",
              "沿用" in msg and "上一组有效配准" in msg, msg)
        affine_after_bad = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        fallback = page.evaluate("() => window.__MURAL__.state.reg.fallback")
        check("applied affine is still the previous valid one", affine_after_bad == affine_good)
        check("reg.fallback flag set", fallback is True)
        eff_after_bad = page.evaluate("() => JSON.stringify(window.__MURAL__.state.effectivePairs)")
        check("effective pairs still the previous valid set", eff_after_bad == pairs_good)
        page.screenshot(path=str(SHOTS / "04_failure_fallback.png"))

        # Base switch after a failed re-selection must anchor on the GOOD pairs.
        page.click('[data-testid="base-b"]')
        page.wait_for_function("() => window.__MURAL__.state.base === 'b'", timeout=3000)
        page.wait_for_timeout(200)
        inv_good = page.evaluate("() => window.__MURAL__.state.invariant")
        check("base switch after failed marks still satisfies invariants",
              inv_good["dividerWallErrorPx"] < 1e-4 and inv_good["pairDistanceRelError"] < 1e-9,
              json.dumps(inv_good, ensure_ascii=False)[:200])
        page.close()

        # ------------------------------------------------------------ Scenario 3
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"scenario3: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_samples(page)
        page.click('[data-testid="target-auto"]')
        page.evaluate("() => window.__MURAL__.api.setDividerFrac(0.95)")
        w = page.evaluate("() => window.__MURAL__.api.geometry.canvasSize().w")
        for x, y in A_LM:
            sx = page.evaluate("([s,x,y]) => window.__MURAL__.api.geometry.imageToScreen(s,x,y)",
                               ["a", x, y])
            check(f"auto-route A marker ({x},{y}) left of divider", sx["x"] < 0.95 * w,
                  f"sx={sx['x']:.1f} d={0.95*w:.1f}")
            click_image_point(page, "a", x, y)
        ma = page.evaluate("() => window.__MURAL__.state.marksA.length")
        mb = page.evaluate("() => window.__MURAL__.state.marksB.length")
        check("side-routed A clicks all landed on image A", ma == 3 and mb == 0, f"A={ma} B={mb}")

        page.evaluate("() => window.__MURAL__.api.setDividerFrac(0.05)")
        for x, y in B_LM:
            sx = page.evaluate("([s,x,y]) => window.__MURAL__.api.geometry.imageToScreen(s,x,y)",
                               ["b", x, y])
            check(f"auto-route B marker ({x},{y}) right of divider", sx["x"] >= 0.05 * w,
                  f"sx={sx['x']:.1f} d={0.05*w:.1f}")
            click_image_point(page, "b", x, y)
        page.wait_for_selector('[data-testid="reg-status"][data-state="ok"]', timeout=8000)
        check("natural divider-side click flow registers", reg_state(page) == "ok", reg_state(page))
        page.screenshot(path=str(SHOTS / "05_side_routed.png"))
        page.close()

        # ------------------------------------------------------------ Scenario 4
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"scenario4: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        page.click('[data-testid="sample"]')
        page.wait_for_function(
            "() => !!(window.__MURAL__.state.images.a && window.__MURAL__.state.images.b)",
            timeout=15000)
        check("sample button loads both images", True)
        mark_good_pairs(page, "forced-a-b")
        page.wait_for_selector('[data-testid="reg-status"][data-state="ok"]', timeout=8000)
        check("sample flow registration ok", reg_state(page) == "ok", reg_state(page))
        page.screenshot(path=str(SHOTS / "06_sample_flow.png"))
        page.close()

        context.close()
        browser.close()

    time.sleep(0.1)
    print("\n=== page errors ===")
    if PAGE_ERRORS:
        for e in PAGE_ERRORS:
            print("PAGEERROR:", e)
    else:
        print("none")

    failed = [n for n, ok, _ in CHECKS if not ok]
    print(f"\n=== {len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed ===")
    if failed or PAGE_ERRORS:
        print("FAILED:", failed)
        return 1
    print("ALL E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        exit_code = run()
    except Exception:
        import traceback
        traceback.print_exc()
        failed = [n for n, ok, _ in CHECKS if not ok]
        print(f"\n=== {len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed before abort ===")
        print("FAILED:", failed)
        exit_code = 1
    sys.exit(exit_code)
