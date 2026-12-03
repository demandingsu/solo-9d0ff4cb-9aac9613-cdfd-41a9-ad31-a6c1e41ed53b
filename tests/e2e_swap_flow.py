#!/usr/bin/env python3
"""Image-swap contract E2E tests (Playwright/Chromium).

Covers the fix for "changing photos" races and resets:
  S1 out-of-order selections on the SAME side: last pick wins, stale result
     and stale prompts are voided;
  S2 the two sides load independently (a slow side never blocks the other);
  S3 sample batch only applies when BOTH images are ready; a failure of
     either side or a newer selection during loading voids the whole batch;
  S4 a successful swap clears that side's landmarks + its undo records,
     keeps the other side's landmarks, and invalidates the old registration
     and base-switch error readout;
  S5 swapping the non-base photo keeps the current field of view; swapping
     the current base re-fits the window;
  S6 first registration failure after a swap stays unregistered; a failed
     re-selection on the SAME photo pair keeps the previous valid affine;
  S7 failed loads keep the current photos and all work products;
  S8 while a load is in flight the canvas (mark/pan) stays operable.

Run with the server already started on BASE_URL (default 127.0.0.1:8000).
Exits non-zero on any failure.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "samples" / "manifest.json").read_text(encoding="utf-8"))
A_LM = [(p["x"], p["y"]) for p in MANIFEST["slots"]["a"]["landmarks"]]
B_LM = [(p["x"], p["y"]) for p in MANIFEST["slots"]["b"]["landmarks"]]
BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")

CHECKS: list[tuple[str, bool, str]] = []
PAGE_ERRORS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))


def reg_state(page) -> str:
    return page.locator('[data-testid="reg-status"]').get_attribute("data-state") or ""


def reg_msg(page) -> str:
    return page.locator('[data-testid="reg-message"]').inner_text()


def toast_text(page) -> str:
    return page.locator('[data-testid="toast"]').inner_text()


def click_image_point(page, slot: str, x: float, y: float) -> None:
    sx = page.evaluate(
        "([s,x,y]) => window.__MURAL__.api.geometry.imageToScreen(s,x,y)",
        [slot, x, y],
    )
    box = page.locator("#canvas").bounding_box()
    page.mouse.click(box["x"] + sx["x"], box["y"] + sx["y"])
    page.wait_for_timeout(40)


def mark_good_pairs(page) -> None:
    page.click('[data-testid="target-a"]')
    for x, y in A_LM:
        click_image_point(page, "a", x, y)
    page.click('[data-testid="target-b"]')
    for x, y in B_LM:
        click_image_point(page, "b", x, y)
    page.wait_for_selector('[data-testid="reg-status"][data-state="ok"]', timeout=8000)


def upload_both(page) -> None:
    page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
    page.locator('[data-testid="upload-b"]').set_input_files(str(ROOT / "samples" / "after.png"))
    page.wait_for_function(
        "() => !!(window.__MURAL__.state.images.a && window.__MURAL__.state.images.b)",
        timeout=15000,
    )
    page.wait_for_timeout(200)


def install_delayed_uploads(page, delays_ms: dict[str, int], blocked: set[str] | None = None):
    """Route /api/upload so a pick for a slot is delayed / failed on demand.

    delays_ms maps server-returned slot name ('before.png' -> a, 'after.png' -> b).
    blocked filenames get an HTTP 500, forcing the object-URL fallback path or
    a decode failure depending on the test.
    """
    blocked = blocked or set()

    def handler(route):
        req = route.request
        # Multipart payload: the filename is visible in the raw request bytes.
        raw_bytes = req.post_data_buffer or b""
        raw = raw_bytes.decode("latin-1", errors="ignore")
        name = "before.png" if 'filename="before.png"' in raw else (
            "after.png" if 'filename="after.png"' in raw else "")
        slot = "a" if name == "before.png" else ("b" if name == "after.png" else "")
        if name in blocked:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "error": "forced upload failure"}))
            return
        delay = delays_ms.get(slot, 0)
        page.wait_for_timeout(delay)
        route.continue_()

    page.route("**/api/upload", handler)


def stall_image_decodes(page, url_substring: str, gate: dict):
    """Hold responses for an image URL until gate['open'] is set."""
    def handler(route):
        if url_substring in route.request.url and not gate.get("open"):
            page.wait_for_function("(g) => g.open", arg=gate, timeout=30000)
        route.continue_()
    page.route("**" + url_substring + "**", handler)


def run() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 760})
        context.on("page", lambda p: p.on("pageerror", lambda e: PAGE_ERRORS.append(str(e))))

        # ------------------------------------------- S1: same-side race, last wins
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S1: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        # First pick (a DIFFERENT file) is held back; the second pick wins first.
        calls = {"n": 0}

        def slow_first_upload(route):
            calls["n"] += 1
            if calls["n"] == 1:
                page.wait_for_timeout(1200)
            route.continue_()

        page.route("**/api/upload", slow_first_upload)
        page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "after.png"))
        page.wait_for_function("() => window.__MURAL__.state.loading.a === true")
        page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
        seq_after_second = page.evaluate("() => window.__MURAL__.loadSeq.a")
        page.wait_for_function("() => !!window.__MURAL__.state.images.a", timeout=15000)
        page.wait_for_timeout(1600)  # let the stale first response land late
        seq_now = page.evaluate("() => window.__MURAL__.loadSeq.a")
        rec_a = page.evaluate("() => window.__MURAL__.state.images.a")
        check("S1 late stale result never overwrites the latest pick",
              rec_a["name"] == "before.png" and rec_a["width"] == 960,
              json.dumps(rec_a, ensure_ascii=False))
        check("S1 no extra token churn from the stale response", seq_now == seq_after_second,
              f"{seq_now} vs {seq_after_second}")
        check("S1 loading flag cleared for the winning selection",
              page.evaluate("() => window.__MURAL__.state.loading.a") is False)
        check("S1 stale pick left no error prompt",
              "失败" not in page.locator('[data-testid="status-line"]').inner_text())
        page.close()

        # ------------------------------------------- S2: sides load independently
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S2: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_both(page)
        # Now REPLACE side B slowly; side A and the original comparison stay
        # fully operable while B's replacement is in flight.
        install_delayed_uploads(page, {"b": 1500})
        page.locator('[data-testid="upload-b"]').set_input_files(str(ROOT / "samples" / "after.png"))
        page.wait_for_function("() => window.__MURAL__.state.loading.b === true")
        check("S2 side B replacement is in flight while A stays available",
              page.evaluate("() => !!window.__MURAL__.state.images.a"))
        # Continue landmark work on the loaded side during the load.
        page.click('[data-testid="target-a"]')
        click_image_point(page, "a", *A_LM[0])
        check("S2 marking landmarks works during the other side's load",
              page.evaluate("() => window.__MURAL__.state.marksA.length") == 1)
        # View controls also stay operable.
        k0 = page.evaluate("() => window.__MURAL__.state.view.k")
        page.click('[data-testid="zoom-in"]')
        check("S2 zoom control operable during load",
              page.evaluate("() => window.__MURAL__.state.view.k") > k0)
        page.wait_for_function("() => window.__MURAL__.state.loading.b === false", timeout=15000)
        page.wait_for_timeout(200)
        check("S2 B replacement committed; A-side work product preserved",
              page.evaluate("() => window.__MURAL__.state.marksA.length") == 1 and
              page.evaluate("() => window.__MURAL__.state.marksB.length") == 0)
        page.close()

        # ---------------------- S3: sample atomicity — failure and interruption
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S3: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_both(page)
        url_before = page.evaluate("() => window.__MURAL__.state.images.a.url")
        # S3a: make one sample image decode fail -> whole sample must be void.
        page.route("**/samples/after.png", lambda route: route.fulfill(
            status=500, content_type="text/plain", body="boom"))
        page.click('[data-testid="sample"]')
        page.wait_for_timeout(800)
        urls = page.evaluate("() => ({a: window.__MURAL__.state.images.a.url, "
                             "b: window.__MURAL__.state.images.b.url})")
        check("S3a failed sample keeps the original photos untouched",
              urls["a"] == url_before and urls["b"].startswith("/api/images/"), str(urls))
        check("S3a failure prompt shown", "示例载入失败" in page.locator('[data-testid="status-line"]').inner_text())
        check("S3a no loading flags left on",
              page.evaluate("() => window.__MURAL__.state.loading.a === false && "
                            "window.__MURAL__.state.loading.b === false"))
        page.unroute("**/samples/after.png")

        # S3b: a manual pick during sample loading supersedes the whole batch.
        gate = {"open": False}
        stall_image_decodes(page, "/samples/before.png", gate)
        page.click('[data-testid="sample"]')
        page.wait_for_function("() => window.__MURAL__.state.loading.a === true")
        # Manual re-pick on A while the sample batch is blocked on the gate.
        page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
        gate["open"] = True
        page.wait_for_timeout(1000)
        check("S3b interrupted sample never lands (manual pick owns slot A)",
              page.evaluate("() => window.__MURAL__.state.images.a.url").startswith("/api/images/"))
        check("S3b no stale sample toast/status",
              "示例壁画已载入" not in toast_text(page) and
              "示例已载入" not in page.locator('[data-testid="status-line"]').inner_text())
        check("S3b loading flags settle after the interrupted batch",
              page.evaluate("() => window.__MURAL__.state.loading.a === false && "
                            "window.__MURAL__.state.loading.b === false"))
        page.unroute("**/samples/before.png**")

        # S3c: two sample clicks in a row — only the latest generation may apply.
        gen_before = page.evaluate("() => window.__MURAL__.sampleGen()")
        page.click('[data-testid="sample"]')
        page.click('[data-testid="sample"]')
        page.wait_for_function(
            "(g0) => window.__MURAL__.state.images.a && "
            "window.__MURAL__.state.images.b && window.__MURAL__.sampleGen() >= g0 + 2",
            arg=gen_before, timeout=15000)
        page.wait_for_timeout(500)
        check("S3c latest sample generation applied atomically",
              page.evaluate("() => window.__MURAL__.state.images.a.url") == "/samples/before.png" and
              page.evaluate("() => window.__MURAL__.state.images.b.url") == "/samples/after.png")
        check("S3c no stale sample prompt lingers",
              "示例载入失败" not in page.locator('[data-testid="status-line"]').inner_text())
        check("S3c loading flags cleared",
              page.evaluate("() => window.__MURAL__.state.loading.a === false && "
                            "window.__MURAL__.state.loading.b === false"))
        page.close()

        # ---------- S4/S5: landmark reset, registration invalidation, view rules
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S4: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_both(page)
        mark_good_pairs(page)
        check("S4 baseline registration ok", reg_state(page) == "ok", reg_state(page))
        affine_before = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        # Do a base switch so an invariant readout exists and must be invalidated.
        page.click('[data-testid="base-b"]')
        page.wait_for_function("() => window.__MURAL__.state.base === 'b'")
        page.wait_for_timeout(150)
        check("S4 invariant readout populated before swap",
              "is-good" in (page.locator('[data-testid="invariant-readout"]').get_attribute("class") or ""))
        view_before_swap = page.evaluate("() => JSON.stringify(window.__MURAL__.state.view)")
        marks_b_before = page.evaluate("() => window.__MURAL__.state.marksB.length")
        marks_a_before = page.evaluate("() => window.__MURAL__.state.marksA.length")
        check("S4 fixture has three marks per side", marks_a_before == 3 and marks_b_before == 3)

        # Swap the NON-base photo (A, while base is B): view must stay identical.
        page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
        page.wait_for_function("() => window.__MURAL__.state.loading.a === false")
        page.wait_for_timeout(200)
        view_after_nonswap = page.evaluate("() => JSON.stringify(window.__MURAL__.state.view)")
        check("S5 non-base swap keeps the field of view exactly",
              view_before_swap == view_after_nonswap)
        check("S4 swapped side A landmarks cleared",
              page.evaluate("() => window.__MURAL__.state.marksA.length") == 0)
        check("S4 other side B landmarks preserved",
              page.evaluate("() => window.__MURAL__.state.marksB.length") == 3)
        check("S4 undo records for side A removed (undo log contains only B)",
              page.evaluate(
                  "() => window.__MURAL__.state.clickLog.every(s => s === 'b') && "
                  "window.__MURAL__.state.clickLog.length === 3"))
        # Undo must only consume the surviving B records (three undos -> zero
        # B marks, no phantom A marks reappearing).
        for expected in (2, 1, 0):
            page.click('[data-testid="undo"]')
            page.wait_for_timeout(30)
            check(f"S4 undo after swap only pops side B (left {expected})",
                  page.evaluate("() => window.__MURAL__.state.marksB.length") == expected and
                  page.evaluate("() => window.__MURAL__.state.marksA.length") == 0)
        check("S4 old affine invalidated",
              page.evaluate("() => window.__MURAL__.state.affineBA") is None)
        check("S4 reg status back to idle", reg_state(page) == "idle", reg_state(page))
        check("S4 invariant readout invalidated text",
              "失效" in page.locator('[data-testid="invariant-readout"]').inner_text())

        # Swap the CURRENT base photo (B): view must be re-fitted.
        # Re-pick B landmarks first (the undo checks above consumed them).
        page.click('[data-testid="target-b"]')
        for x, y in B_LM:
            click_image_point(page, "b", x, y)
        page.wait_for_timeout(150)
        page.locator('[data-testid="upload-b"]').set_input_files(str(ROOT / "samples" / "after.png"))
        page.wait_for_function("() => window.__MURAL__.state.loading.b === false")
        page.wait_for_timeout(200)
        view_after_base_swap = page.evaluate("() => JSON.stringify(window.__MURAL__.state.view)")
        check("S5 current-base swap re-fits (view changed)",
              view_after_base_swap != view_after_nonswap)
        fitted = page.evaluate(
            "() => { const s = window.__MURAL__.api.geometry.canvasSize();"
            " const v = window.__MURAL__.state.view;"
            " const r = window.__MURAL__.state.images.b;"
            " const k = Math.min(s.w / r.width, s.h / r.height) * 0.96;"
            " return { k, tx: (s.w - k * r.width) / 2, ty: (s.h - k * r.height) / 2 }; }")
        actual = page.evaluate("() => window.__MURAL__.state.view")
        check("S5 re-fitted view matches fitView for the new base",
              abs(actual["k"] - fitted["k"]) < 1e-9 and
              abs(actual["tx"] - fitted["tx"]) < 1e-9 and
              abs(actual["ty"] - fitted["ty"]) < 1e-9,
              json.dumps({"actual": actual, "expected": fitted}))
        check("S4 B landmarks cleared by its own swap",
              page.evaluate("() => window.__MURAL__.state.marksB.length") == 0)
        page.close()

        # ---------------------- S6: post-swap failure idle, same-pair fallback
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S6: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_both(page)
        mark_good_pairs(page)
        good_affine = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        good_pairs = page.evaluate("() => JSON.stringify(window.__MURAL__.state.effectivePairs)")

        # Swap photo A: registration must reset to idle (no fallback on new pair).
        page.locator('[data-testid="upload-a"]').set_input_files(str(ROOT / "samples" / "before.png"))
        page.wait_for_function("() => window.__MURAL__.state.loading.a === false")
        check("S6 after swap there is no applied affine",
              page.evaluate("() => window.__MURAL__.state.affineBA") is None)
        # First (degenerate) registration attempt on the NEW pair -> stays unregistered.
        page.click('[data-testid="target-a"]')
        for x, y in [(120, 120), (320, 120), (560, 120)]:
            click_image_point(page, "a", x, y)
        page.click('[data-testid="target-b"]')
        for x, y in [(140, 140), (380, 140), (560, 140)]:
            click_image_point(page, "b", x, y)
        page.wait_for_selector('[data-testid="reg-status"][data-state="error"]', timeout=8000)
        check("S6 first failure after a swap stays unregistered",
              page.evaluate("() => window.__MURAL__.state.affineBA") is None and
              reg_state(page) == "error" and "没有有效配准" in reg_msg(page),
              reg_msg(page))

        # Recover with a good set, then fail again on the SAME photo pair.
        page.click('[data-testid="clear-marks"]')
        mark_good_pairs(page)
        check("S6 re-registration on the new pair succeeds", reg_state(page) == "ok")
        affine_second = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        page.click('[data-testid="clear-marks"]')
        page.click('[data-testid="target-a"]')
        for x, y in [(120, 120), (320, 120), (560, 120)]:
            click_image_point(page, "a", x, y)
        page.click('[data-testid="target-b"]')
        for x, y in [(140, 140), (380, 140), (560, 140)]:
            click_image_point(page, "b", x, y)
        page.wait_for_selector('[data-testid="reg-status"][data-state="error"]', timeout=8000)
        check("S6 same-pair re-selection failure keeps the previous valid affine",
              page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)") == affine_second and
              "沿用" in reg_msg(page), reg_msg(page))
        check("S6 effective pairs unchanged after fallback",
              page.evaluate("() => JSON.stringify(window.__MURAL__.state.effectivePairs)") == good_pairs)
        check("S6 solver is deterministic on the same fixture", affine_second == good_affine)
        page.close()

        # ---------------------- S7: failed load preserves photos and work
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S7: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        upload_both(page)
        mark_good_pairs(page)
        url_a = page.evaluate("() => window.__MURAL__.state.images.a.url")
        affine_keep = page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)")
        # Block the upload AND make the local decode fail by picking a .png-named
        # non-image file: the object-URL <img> also errors -> full failure path.
        bogus = ROOT / "tests" / "shots" / "not-an-image.png"
        bogus.write_bytes(b"this is definitely not a png")
        try:
            install_delayed_uploads(page, {}, blocked={"before.png"})
            page.locator('[data-testid="upload-a"]').set_input_files(str(bogus))
            page.wait_for_selector('[data-testid="status-line"]:has-text("图片打开失败")', timeout=15000)
        finally:
            bogus.unlink(missing_ok=True)
        check("S7 failed load keeps the previous photo URL",
              page.evaluate("() => window.__MURAL__.state.images.a.url") == url_a)
        check("S7 failed load keeps landmarks",
              page.evaluate("() => window.__MURAL__.state.marksA.length") == 3)
        check("S7 failed load keeps the valid registration",
              page.evaluate("() => JSON.stringify(window.__MURAL__.state.affineBA)") == affine_keep)
        check("S7 loading flag cleared after failure",
              page.evaluate("() => window.__MURAL__.state.loading.a") is False)
        page.close()

        # ---------------------- S8: full sample happy path still atomic
        page = context.new_page()
        page.on("pageerror", lambda e: PAGE_ERRORS.append(f"S8: {e}"))
        page.goto(BASE + "/", wait_until="networkidle")
        page.click('[data-testid="sample"]')
        page.wait_for_function(
            "() => !!(window.__MURAL__.state.images.a && window.__MURAL__.state.images.b)",
            timeout=15000)
        check("S8 sample loads both images", True)
        check("S8 sample images are the bundled assets",
              page.evaluate("() => window.__MURAL__.state.images.a.url") == "/samples/before.png" and
              page.evaluate("() => window.__MURAL__.state.images.b.url") == "/samples/after.png")
        mark_good_pairs(page)
        check("S8 registration works after sample", reg_state(page) == "ok", reg_state(page))
        page.close()

        context.close()
        browser.close()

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
    print("ALL SWAP-CONTRACT E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        rc = run()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
