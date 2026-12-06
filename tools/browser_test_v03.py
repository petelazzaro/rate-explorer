"""Real-browser test of the v03 explorer (encrypted data) (Playwright, Chromium): dashboard map (click, shift-click, zoom, tooltip,
color modes), scope carrying over to other pages, statistic / payer-set controls, every page renders without errors,
CSV export, URL round trip, offline reload through the service worker, and screenshots (desktop + mobile).

    RATE_EXPLORER_PASSWORD=... python tools/browser_test_v03.py   -> screens/v03/*.png and screens/v03/report.json

The password of the current data_v03.enc comes from the RATE_EXPLORER_PASSWORD environment variable (never a file).
Security checks first: wrong password rejected, unticked = refresh stays unlocked (key in the tab session, no data stored), new tab asks, ticked =
remembered, Lock clears it, the page never requests unencrypted data, and the service worker holds only the
encrypted file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8767
V = "v03"
PW = os.environ.get("RATE_EXPLORER_PASSWORD", "")


def wait_server(url, secs=10):
    t = time.time()
    while time.time() - t < secs:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("server did not start")


def main():
    out = os.path.join(HERE, "screens", V)
    os.makedirs(out, exist_ok=True)
    srv = subprocess.Popen([sys.executable, os.path.join(HERE, "serve.py"), "--port", str(PORT), "--no-open"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{PORT}/rate_explorer_{V}.html"
    rep, errors, fails = {}, [], []

    def check(name, cond, detail=""):
        rep.setdefault("checks", {})[name] = "pass" if cond else f"FAIL {detail}"
        if not cond:
            fails.append(name)

    try:
        wait_server(base)
        with sync_playwright() as p:
            br = p.chromium.launch()
            if not PW:
                sys.exit("Set RATE_EXPLORER_PASSWORD to the password data_v03.enc was built with.")

            def unlock(page, remember, pw=None):
                page.wait_for_selector("#pw", state="visible", timeout=30000)
                page.fill("#pw", pw if pw is not None else PW)
                if remember:
                    page.check("#remember")
                page.click("#unlockBtn")

            def stored(page):
                return page.evaluate("""() => new Promise((res) => { const r = indexedDB.open("rate-explorer-secure", 1);
                    r.onupgradeneeded = () => r.result.createObjectStore("kv");
                    r.onsuccess = () => { const tx = r.result.transaction("kv"); const q = tx.objectStore("kv").count();
                      q.onsuccess = () => { res(q.result); r.result.close(); }; }; })""")

            def is_ready(page):
                page.wait_for_function("window.__re && window.__re.readyMs > 0 && !document.getElementById('loading')", timeout=60000)

            # ---------------- security ----------------
            sc = br.new_context(viewport={"width": 1200, "height": 800})
            sp = sc.new_page()
            reqs = []
            sp.on("request", lambda r: reqs.append(r.url))
            sp.goto(base)
            unlock(sp, False, "wrong password " + PW[:0] + "x")
            sp.wait_for_function("document.getElementById('pwerr').textContent.length > 0", timeout=60000)
            check("wrong password: 'Incorrect password'", sp.inner_text("#pwerr").strip() == "Incorrect password.", sp.inner_text("#pwerr"))
            check("wrong password: data not opened", sp.evaluate("!(window.__re && window.__re.readyMs > 0)"))
            unlock(sp, False); is_ready(sp)
            check("right password opens the explorer", "#/dashboard" in sp.url)
            check("unticked: nothing stored on the device", stored(sp) == 0, str(stored(sp)))
            sp.reload(); is_ready(sp)
            check("unticked: refresh stays unlocked (same tab)", not sp.locator("#pw").count())
            check("unticked: tab session holds a key only, no data", sp.evaluate("""() => { const v = sessionStorage.getItem("rate-explorer-session"); return !!v && v.length < 200 && Object.keys(sessionStorage).length === 1; }"""))
            check("unticked: still nothing stored on the device", stored(sp) == 0, str(stored(sp)))
            sp2 = sc.new_page(); sp2.goto(base)
            sp2.wait_for_selector("#pw", state="visible", timeout=30000)
            check("unticked: a new tab asks for the password", sp2.is_visible("#pw"))
            sp2.close()
            sp.click("#lockBtn")
            sp.wait_for_selector("#pw", state="visible", timeout=30000)
            check("Lock in a tab session: password asked again", sp.is_visible("#pw") and sp.evaluate("sessionStorage.getItem('rate-explorer-session') === null"))
            unlock(sp, True); is_ready(sp)
            check("ticked: decrypted data remembered on this device", stored(sp) == 1, str(stored(sp)))
            sp.reload(); is_ready(sp)
            check("ticked: next visit opens without the password", not sp.locator("#pw").count())
            check("stamp says remembered", "remembered here" in sp.inner_text("#stamp"))
            caches = sp.evaluate("""async () => { const out = [];
                for (const k of await caches.keys()) { const c = await caches.open(k);
                  for (const r of await c.keys()) { const b = new Uint8Array(await (await c.match(r)).arrayBuffer());
                    out.push([k, new URL(r.url).pathname, String.fromCharCode(...b.slice(0, 4))]); } }
                return out; }""")
            data_entries = [c for c in caches if "data_" in c[1]]
            rep["sw_cache_data_entries"] = data_entries
            check("service worker cache: only the encrypted file", data_entries and all(c[1].endswith(".enc") and c[2] == "REX1" for c in data_entries), str(data_entries))
            rep["sw_cache_json"] = [c[1] for c in caches if c[1].endswith((".json", ".json.gz"))]   # expected: the US map outline only
            check("service worker cache: no unencrypted data anywhere", not any(c[1].endswith((".json", ".json.gz")) and "states-albers" not in c[1] for c in caches),
                  str(rep["sw_cache_json"]))
            sp.click("#lockBtn")
            sp.wait_for_selector("#pw", state="visible", timeout=30000)
            check("Lock / forget: back to the password screen", sp.is_visible("#pw"))
            check("Lock / forget: nothing stored on the device", stored(sp) == 0, str(stored(sp)))
            check("page never requests unencrypted data", not any(("json.gz" in u or ".json" in u.split("?")[0].split("/")[-1] and "data_" in u) for u in reqs),
                  str([u for u in reqs if "data_" in u]))
            check("page requests the encrypted file", any(u.endswith("data_v03.enc") for u in reqs))
            sc.close()
            ctx = br.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            pg = ctx.new_page()
            pg.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
            pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            def ready():
                pg.wait_for_function("window.__re && window.__re.readyMs > 0 && !document.getElementById('loading')", timeout=30000)

            def map_ready():
                pg.wait_for_selector("#mapHost svg path.st", timeout=30000)

            t0 = time.time(); pg.goto(base); unlock(pg, True); ready(); map_ready()
            rep["cold_load_s"] = round(time.time() - t0, 2)
            check("opens on dashboard", "#/dashboard" in pg.url, pg.url)
            n_paths = pg.eval_on_selector_all("#mapHost [data-st]", "els => new Set(els.map(e => e.dataset.st)).size")
            check("map has 51 clickable areas (50 states + DC)", n_paths == 51, str(n_paths))
            pg.wait_for_timeout(300)
            pg.screenshot(path=os.path.join(out, "01_dashboard_us.png"), full_page=True)

            # tooltip
            pg.locator('#mapHost path[data-st="TX"]').scroll_into_view_if_needed()
            box = pg.locator('#mapHost path[data-st="TX"]').bounding_box()
            pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            pg.wait_for_timeout(150)
            tip = pg.inner_text(".maptip")
            rep["tooltip_TX"] = tip
            check("tooltip shows state, level, $ and n", "Texas" in tip and "$" in tip and "n=" in tip, tip)

            # click selects TX
            t0 = time.time()
            pg.locator('#mapHost path[data-st="TX"]').click(position={"x": box["width"] / 2, "y": box["height"] / 2})
            pg.wait_for_function("document.querySelector('.vhead h1').textContent === 'Texas'")
            rep["map_click_ms"] = round((time.time() - t0) * 1000)
            check("click selects state", "st=TX" in pg.url, pg.url)
            check("rank card shown for one state", pg.locator(".tile .l", has_text="Rank vs other states").count() == 1)
            # shift-click adds OK
            pg.locator('#mapHost path[data-st="OK"]').scroll_into_view_if_needed()
            ob = pg.locator('#mapHost path[data-st="OK"]').bounding_box()
            pg.keyboard.down("Shift")
            pg.mouse.click(ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2)
            pg.keyboard.up("Shift")
            pg.wait_for_timeout(300)
            check("shift-click adds a state", "st=TX~OK" in pg.url or "st=OK~TX" in pg.url, pg.url)
            check("thin-share card for multi-state", pg.locator(".tile .l", has_text="Thin-panel states").count() == 1)
            # DC, AK, HI clickable
            for st in ["DC", "AK", "HI"]:
                pg.locator(f'#mapHost [data-st="{st}"]').first.dispatch_event("click")
                pg.wait_for_timeout(200)
                check(f"{st} clickable", f"st={st}" in pg.url, pg.url)
            # zoom
            pg.click("#zin"); pg.wait_for_timeout(400)
            tr = pg.get_attribute("#mapHost svg > g", "transform") or ""
            check("zoom button zooms", "scale" in tr, tr)
            pg.click("#zre"); pg.wait_for_timeout(400)
            # region scope + color modes
            pg.select_option("#scReg", "South"); pg.wait_for_timeout(300)
            check("region scope label", pg.inner_text(".scope-label") == "South", pg.inner_text(".scope-label"))
            pg.click('#cmSeg button[data-cm="lean"]'); pg.wait_for_timeout(200)
            fills = pg.eval_on_selector_all("#mapHost path.st", "els => [...new Set(els.map(e => e.getAttribute('fill')))]")
            check("political leaning uses 3 category colors only", len(fills) == 3, str(fills))
            pg.screenshot(path=os.path.join(out, "02_dashboard_south_leaning.png"), full_page=True)
            pg.click('#cmSeg button[data-cm="medicaid"]'); pg.wait_for_timeout(200)
            fills = pg.eval_on_selector_all("#mapHost path.st", "els => [...new Set(els.map(e => e.getAttribute('fill')))]")
            check("Medicaid uses 2 category colors only", len(fills) == 2, str(fills))
            pg.click('#cmSeg button[data-cm="rate"]'); pg.wait_for_timeout(200)

            # statistic + payer set
            med = pg.inner_text(".tile .v")
            pg.select_option("#statSel", "max"); pg.wait_for_timeout(200)
            mx = pg.inner_text(".tile .v")
            check("statistic switch changes headline", med != mx, f"{med} vs {mx}")
            pg.select_option("#statSel", "med")
            pg.click('#psSeg button[data-ps="key"]'); pg.wait_for_timeout(300)
            check("Key payers preset in URL", "p=" in pg.url)
            pg.click('#psSeg button[data-ps="all"]'); pg.wait_for_timeout(300)

            # scope carries to Rankings
            pg.click('#tabs a[data-v="rankings"]'); pg.wait_for_selector(".chart svg")
            check("scope carries to Rankings", "South" in pg.inner_text(".vhead p"))
            rows = pg.locator("#tRank tbody tr").count()
            check("rankings rows only South states", 0 < rows <= 17, str(rows))
            pg.screenshot(path=os.path.join(out, "03_rankings.png"), full_page=True)

            # every page
            pages = {"grid": None, "state": "TX", "payer": None, "provider": None, "screener": None, "compare": None, "search": None}
            for i, (v, arg) in enumerate(pages.items()):
                pg.goto(base + f"#/{v}" + (f"/{arg}" if arg else "")); pg.wait_for_timeout(500)
                check(f"{v} page renders", pg.locator("#view h1").count() >= 1)
                pg.screenshot(path=os.path.join(out, f"{4 + i:02d}_{v}.png"), full_page=False)
            # payer page + provider page via links
            pg.goto(base + "#/payer"); pg.wait_for_selector("#tPays tbody tr")
            pg.locator("#tPays tbody tr").first.click(); pg.wait_for_selector(".chart svg")
            check("payer page opens", "#/payer/" in pg.url, pg.url)
            pg.screenshot(path=os.path.join(out, "11_payer_page.png"), full_page=False)
            # Regions in the left panel: pick two, scope = their states; pick one again to drop it; then back to All US
            pg.goto(base + "#/dashboard"); pg.wait_for_timeout(300)
            closed = pg.evaluate("[...document.querySelectorAll('#filters details.fsec')].filter((d) => d.open).length")
            check("filters panel: every section starts collapsed", closed == 0, str(closed))
            pg.evaluate("document.querySelector('details[data-sec=\"reg\"]').open = true")
            pg.click('button[data-reg="Northeast"]'); pg.click('button[data-reg="West"]'); pg.wait_for_timeout(300)
            rg = pg.evaluate("""() => ({ label: scopeLabel(), n: F.st ? F.st.size : 0, want: ["Northeast", "West"].reduce((a, r) => a + L.regions[r].filter((c) => D.stIdx.has(c)).length, 0),
                pressed: [...document.querySelectorAll('button[data-reg][aria-pressed="true"]')].map((b) => b.dataset.reg), hash: location.hash })""")
            rep["regions_two"] = rg
            check("regions: two picked = their states", rg["n"] == rg["want"] and rg["label"] == "Northeast + West" and rg["pressed"] == ["Northeast", "West"], str(rg))
            pg.reload(); pg.wait_for_timeout(800)
            check("regions: survive a refresh (URL)", pg.evaluate("scopeLabel()") == "Northeast + West", pg.evaluate("scopeLabel()"))
            pg.evaluate("document.querySelector('details[data-sec=\"reg\"]').open = true")
            pg.click('button[data-reg="Northeast"]'); pg.wait_for_timeout(200)
            check("regions: picking one again drops it", pg.evaluate("scopeLabel()") == "West", pg.evaluate("scopeLabel()"))
            pg.click('button[data-reg="West"]'); pg.wait_for_timeout(200)
            check("regions: none picked = All US", pg.evaluate("F.st === null && scopeLabel() === 'All US'"))
            pg.evaluate("""() => { const d = document.querySelector('details[data-sec="mo"]'); d.open = true; d.scrollIntoView(); }""")
            pg.hover('details[data-sec="mo"] [data-tip="fmonth"]'); pg.wait_for_timeout(250)
            check("network month has a ? tip", "MRF file" in pg.inner_text("#tipbox"), pg.inner_text("#tipbox")[:80])
            # Export all: one row per listing x payer x level; ties out to the engine
            pg.goto(base + "#/dashboard"); pg.wait_for_timeout(300)
            with pg.expect_download() as dla: pg.click("#exportBtn")
            ex_path = os.path.join(out, "export_all.csv"); dla.value.save_as(ex_path)
            import csv as _csv, statistics as _st
            ex = list(_csv.DictReader(open(ex_path, encoding="utf-8-sig")))
            want = pg.evaluate("() => { let n = 0; const m = {}; R.fac.forEach((f) => { n += f.pay.size; }); R.state.forEach((S) => { m[D.states[S.st].c + '|' + L.code[S.code]] = S.med; }); return { n, m }; }")
            figs = {}
            for r in ex: figs.setdefault((r["State"], r["Level code"]), {})[r["Listing name as posted"] + "|" + r["Provider"]] = float(r["Provider All Payers ($)"])
            badm = [k for k, v in figs.items() if abs(_st.median(v.values()) - want["m"][k[0] + "|" + k[1]]) > 0.01]
            rep["export_all"] = {"rows": len(ex), "engine_payer_figures": want["n"], "cells": len(figs), "median_mismatches": len(badm)}
            check("export all: one row per payer figure", len(ex) == want["n"], str(rep["export_all"]))
            check("export all: state medians tie out", not badm and len(figs) == len(want["m"]), str(badm[:3]))
            pg.goto(base + "#/provider"); pg.wait_for_selector("#tProvs tbody tr")
            t3 = pg.evaluate("""() => { const r = scopeFacs(G.lv).sort((a, b) => b.v - a.v)[0]; const pv = new Map();
                r.parts.forEach((f) => f.pay.forEach((c, u) => pv.set(u, (pv.get(u) || []).concat(c.v))));
                const want = [...pv].map(([u, a]) => [unit(u).short, avg(a)]).sort((x, y) => y[1] - x[1]).slice(0, 3).map(([n, v]) => n + " " + money(v)).join("; ");
                const heads = [...document.querySelectorAll("#tProvs thead th")].map((th) => th.dataset.k);
                const cell = document.querySelectorAll("#tProvs tbody tr")[0].children[heads.indexOf("top3")].innerText.replace(/\s*·\s*/g, "; ");
                return { want, cell, after: heads[heads.indexOf("top3") - 1] }; }""")
            rep["top3"] = t3
            check("providers: Top 3 payers column after Payers", t3["after"] == "np", str(t3))
            check("providers: Top 3 payers match the engine", t3["cell"].strip() == t3["want"], str(t3))
            pg.locator("#tProvs tbody tr").first.click(); pg.wait_for_selector("#tOrg tbody tr")
            check("provider page opens", "#/provider/" in pg.url, pg.url)
            pg.screenshot(path=os.path.join(out, "12_provider_page.png"), full_page=False)
            # screener + compare via URL
            pg.goto(base + "#/screener?sc.thr=900&sc.k=2"); pg.wait_for_timeout(500)
            rep["screener_sentence"] = pg.inner_text(".sentence")
            check("screener filters", "paid over" in rep["screener_sentence"])
            pg.goto(base + "#/compare?cmp.t=state&cmp.i=TX~FL~CA"); pg.wait_for_timeout(500)
            check("compare draws", pg.locator("#tCmp tbody tr").count() > 0)
            pg.screenshot(path=os.path.join(out, "13_compare.png"), full_page=False)
            # groups: Red / Blue / Purple pooled figures equal the engine's pooled stats; the other groupings render
            pg.goto(base + "#/compare?cmp.t=group"); pg.wait_for_selector("#tCmp tbody tr"); pg.wait_for_timeout(300)
            want = pg.evaluate("""() => ["Red", "Blue", "Purple"].map((g) => { const s = scopeIdx().filter((si) => L.facts[D.states[si].c].leaning === g);
                const P = Engine.pooled(D, R, s, D.codeIdx.get("1002")); return P ? "$" + Math.round(P.med).toLocaleString("en-US") : "—"; })""")
            row = pg.locator("#tCmp tbody tr", has_text="Res. SUD").first.inner_text()
            check("compare groups: Red / Blue / Purple medians match the engine", all(w in row for w in want), f"{want} vs {row!r}")
            pg.screenshot(path=os.path.join(out, "14_compare_groups.png"), full_page=False)
            pg.click('#cmpForm button[data-g="mcd"]'); pg.wait_for_timeout(300)
            check("compare groups: Medicaid expansion", pg.locator("#tCmp thead th").count() >= 4 and "cmp.g=mcd" in pg.url)
            pg.click('#cmpForm button[data-g="reg"]'); pg.wait_for_timeout(300)
            check("compare groups: Census region (4 groups)", pg.locator("#tCmp thead th", has_text="Northeast").count() == 1)
            # Reset: everything back to the defaults, on the page being viewed
            pg.goto(base + "#/compare?cmp.t=group&cmp.g=reg&lv=0126&stat=p75&cm=lean&ln=Blue&st=CA~NY"); pg.wait_for_timeout(500)
            pg.click("#resetBtn"); pg.wait_for_timeout(600)
            state = pg.evaluate("() => ({ hash: location.hash, G: { ...G }, def: serializeF() === (() => { const s = F; F = Engine.defaults(D); const x = serializeF(); F = s; return x; })() })")
            check("Reset: stays on the page, URL has no settings left", state["hash"] in ("#/compare", "#/compare?lv=1002&stat=med&cm=rate") or "?" not in state["hash"] or all(k not in state["hash"] for k in ("cmp.", "ln=", "st=", "0126", "p75", "lean")), state["hash"])
            check("Reset: level, statistic and map coloring back to defaults", state["G"] == {"lv": "1002", "stat": "med", "cm": "rate"}, str(state["G"]))
            check("Reset: every filter back to defaults", state["def"])
            check("Reset: Compare back to States", pg.locator('#cmpForm button[data-t="state"][aria-pressed="true"]').count() == 1)

            # CSV export
            pg.goto(base + "#/rankings"); pg.wait_for_selector("#tRank tbody tr")
            with pg.expect_download() as dl:
                pg.click('#tRank [data-act="csv"]')
            path = dl.value.path()
            head = open(path, encoding="utf-8-sig").readline().strip()
            check("CSV export", head.startswith("#,State"), head)

            # URL round trip
            url = base + "#/dashboard?st=NY&lv=0126&stat=p75&m=wb&cap=2000"
            pg.goto(url); pg.reload(); ready(); pg.wait_for_timeout(500)
            check("URL round trip", all(k in pg.url for k in ["st=NY", "lv=0126", "stat=p75", "m=wb", "cap=2000"]), pg.url)
            check("method chip shown", "Workbook v02" in pg.inner_text("#fbar"))

            # money never wraps
            wrapped = pg.evaluate("""() => [...document.querySelectorAll('.m')].filter(e => e.getClientRects().length > 1).length""")
            check("no wrapped money figures", wrapped == 0, str(wrapped))

            # offline: service worker serves the shell + libraries + map, data from IndexedDB
            pg.goto(base + "#/dashboard"); ready(); map_ready()
            pg.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller", timeout=15000)
            pg.reload(); ready(); map_ready(); pg.wait_for_timeout(800)
            ctx.set_offline(True)
            t0 = time.time(); pg.reload(); ready(); map_ready()
            rep["offline_reload_s"] = round(time.time() - t0, 2)
            check("offline reload: remembered data, no password", not pg.locator("#pw").count())
            check("offline reload with map", pg.locator("#mapHost path.st").count() > 40)
            ctx.set_offline(False)

            # mobile
            m = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            mp = m.new_page()
            mp.goto(base + "#/dashboard"); unlock(mp, True); mp.wait_for_function("window.__re && window.__re.readyMs > 0", timeout=30000)
            mp.wait_for_selector("#mapHost svg path.st", timeout=30000); mp.wait_for_timeout(300)
            mp.screenshot(path=os.path.join(out, "20_mobile_dashboard.png"), full_page=True)
            fold = lambda: mp.evaluate("({ h: document.querySelector('#top').offsetHeight, folded: document.body.classList.contains('folded'), sum: document.querySelector('#foldSum').textContent })")
            f0 = fold(); rep["mobile_fold"] = f0
            check("mobile: controls start folded (+) with a summary line", f0["folded"] and f0["h"] < 260 and "All US" in f0["sum"], str(f0))
            mp.click("#foldBtn"); mp.wait_for_timeout(200); f1 = fold()
            check("mobile: + opens the controls", not f1["folded"] and mp.locator("#lvSel").is_visible(), str(f1))
            mp.screenshot(path=os.path.join(out, "20b_mobile_controls_open.png"), full_page=False)
            mp.click("#foldBtn"); mp.wait_for_timeout(200)
            check("mobile: - folds them again", fold()["folded"])
            sw = mp.evaluate("document.documentElement.scrollWidth")
            check("mobile: no sideways scroll", sw <= 392, str(sw))
            mp.goto(base + "#/state/TX"); mp.wait_for_timeout(600)
            mp.screenshot(path=os.path.join(out, "21_mobile_state.png"), full_page=False)
            br.close()
    finally:
        srv.terminate()
    rep["errors"] = [e for e in errors if "ERR_INTERNET_DISCONNECTED" not in e]   # offline step: expected
    rep["failed"] = fails
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=2)
    print(json.dumps(rep, indent=2))
    sys.exit(1 if fails or rep['errors'] else 0)


if __name__ == "__main__":
    main()
