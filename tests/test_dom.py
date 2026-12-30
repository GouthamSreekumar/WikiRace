"""Browser DOM tests for WikiRace collapsibles, TOC generation, and iframe sizing."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest
import websockets


def _find_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("msedge"),
    ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _cdp_eval(ws, expression: str, msg_id: int = 1):
    await ws.send(
        json.dumps(
            {
                "id": msg_id,
                "method": "Runtime.evaluate",
                "params": {
                    "expression": expression,
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            }
        )
    )
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if "error" in data:
                raise AssertionError(f"CDP error: {data['error']}")
            result = data["result"].get("result", {})
            if result.get("subtype") == "error":
                raise AssertionError(f"JS error: {result.get('description')}")
            return result.get("value")


@pytest.mark.anyio
async def test_collapsibles_and_toc_in_real_browser() -> None:
    browser_bin = _find_browser()
    if not browser_bin:
        pytest.skip("No headless Chrome/Edge browser installed")

    server_port = _free_port()
    cdp_port = _free_port()
    user_data_dir = tempfile.mkdtemp(prefix="wikirace_cdp_")

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(server_port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    browser_proc = None
    try:
        for _ in range(40):
            try:
                r = httpx.get(f"http://127.0.0.1:{server_port}/health", timeout=0.5)
                if r.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.15)

        root_resp = httpx.get(f"http://127.0.0.1:{server_port}/", timeout=2.0)
        csp = root_resp.headers.get("Content-Security-Policy", "")
        assert "script-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "ws: wss:" in csp
        assert "*.wikimedia.org" in csp

        browser_proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={user_data_dir}",
                "--no-sandbox",
                "--disable-gpu",
                f"http://127.0.0.1:{server_port}/",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        ws_url = None
        for _ in range(40):
            try:
                targets = httpx.get(f"http://127.0.0.1:{cdp_port}/json", timeout=0.5).json()
                page_targets = [t for t in targets if t.get("type") == "page"]
                if page_targets:
                    ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                await asyncio.sleep(0.15)
        assert ws_url, "CDP page target did not start"

        async with websockets.connect(ws_url, max_size=10_000_000) as cdp:
            # Wait for __WikiRaceDOM to be ready
            for i in range(30):
                ready = await _cdp_eval(cdp, "Boolean(window.__WikiRaceDOM)", msg_id=10 + i)
                if ready:
                    break
                await asyncio.sleep(0.1)

            # 1. Test collapsibles (table, div, collapsed-by-default, autocollapse, nested)
            #    and TOC generation (h2/h3 hierarchy, duplicate IDs, ignored headings)
            res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const frame = document.getElementById('article-frame');
                  document.getElementById('view-landing').classList.remove('active');
                  document.getElementById('view-game').classList.add('active');
                  const html = `
                    <div class="infobox"><h2>Ignored Infobox Heading</h2></div>
                    <table><tr><td><h3>Ignored Table Heading</h3></td></tr></table>
                    <div class="navbox">
                      <style data-mw-deduplicate="TemplateStyles:dom">
                        .navbox-title { background-color: rgb(204, 204, 255); }
                      </style>
                      <table class="mw-collapsible autocollapse navbox-inner">
                        <tr><th class="navbox-title">Nav1 <h2>Ignored Navbox Heading</h2></th></tr>
                        <tr><td>Row1
                          <table class="mw-collapsible mw-collapsed navbox-subgroup">
                            <tr><th class="navbox-title">InnerNav</th></tr>
                            <tr><td>InnerRow <a href="#wiki-Nested" class="wiki-link" data-wiki-title="Nested">Nested</a></td></tr>
                          </table>
                        </td></tr>
                      </table>
                    </div>
                    <div class="navbox">
                      <style data-mw-deduplicate="TemplateStyles:dom">
                        .navbox-title { background-color: rgb(204, 204, 255); }
                      </style>
                      <table class="mw-collapsible autocollapse navbox-inner">
                        <tr><th class="navbox-title">Nav2</th></tr>
                        <tr><td>Row2</td></tr>
                      </table>
                    </div>
                    <div class="collapsible-list mw-collapsible mw-collapsed" id="div-coll">
                      <div>Header</div>
                      <ul class="mw-collapsible-content"><li><a href="#wiki-Inside" class="wiki-link" data-wiki-title="Inside">Inside</a></li></ul>
                    </div>
                    <h2 id="Dup">History</h2>
                    <h3 id="Sub">Early</h3>
                    <h2 id="Dup">History</h2>
                    <h2 id="Empty">   </h2>
                  `;
                  const cspViolations = [];
                  document.addEventListener('securitypolicyviolation', (e) => {
                    cspViolations.push(`${e.violatedDirective}:${e.blockedURI}`);
                  });
                  const srcdoc = window.__WikiRaceDOM.buildArticleSrcdoc({
                    title: 'Test',
                    html,
                    stylesheets: [],
                  });
                  return new Promise((resolve) => {
                    frame.onload = () => {
                      const doc = frame.contentDocument;
                      window.__WikiRaceDOM.initCollapsibles(doc, frame);
                      window.__WikiRaceDOM.buildToc(doc);
                      const navTitleBg = frame.contentWindow
                        .getComputedStyle(doc.querySelector('.navbox-title'))
                        .backgroundColor;

                      const nav1 = doc.querySelectorAll('table.navbox-inner')[0];
                      const innerNav = doc.querySelector('table.navbox-subgroup');
                      const divColl = doc.getElementById('div-coll');
                      const nav1CollapsedInit = nav1.classList.contains('mw-collapsed');
                      const innerCollapsedInit = innerNav.classList.contains('mw-collapsed');
                      const divCollapsedInit = divColl.classList.contains('mw-collapsed');

                      // Toggle nav1 open -> innerNav stays collapsed until its own toggle clicked
                      const nav1Toggle = nav1.querySelector('tr:first-child .wiki-collapsible-toggle');
                      nav1Toggle.click();
                      const nav1AfterExpand = nav1.classList.contains('mw-collapsed');
                      const innerAfterOuterExpand = innerNav.classList.contains('mw-collapsed');

                      const innerToggle = innerNav.querySelector('.wiki-collapsible-toggle');
                      innerToggle.click();
                      const innerAfterOwnExpand = innerNav.classList.contains('mw-collapsed');

                      const divToggle = divColl.querySelector('.wiki-collapsible-toggle');
                      divToggle.click();
                      const divAfterExpand = divColl.classList.contains('mw-collapsed');

                      const tocItems = Array.from(document.querySelectorAll('#toc-list .toc-link')).map(el => ({
                        id: el.dataset.tocId,
                        text: el.textContent,
                        isH3: el.classList.contains('toc-h3'),
                      }));
                      const sidebarHiddenWith3 = document.getElementById('race-layout').classList.contains('toc-hidden');

                      // Now test < 3 headings hides TOC sidebar
                      frame.onload = () => {
                        const doc2 = frame.contentDocument;
                        window.__WikiRaceDOM.buildToc(doc2);
                        const sidebarHiddenWith2 = document.getElementById('race-layout').classList.contains('toc-hidden');
                        resolve({
                          nav1CollapsedInit,
                          innerCollapsedInit,
                          divCollapsedInit,
                          nav1AfterExpand,
                          innerAfterOuterExpand,
                          innerAfterOwnExpand,
                          divAfterExpand,
                          tocItems,
                          sidebarHiddenWith3,
                          sidebarHiddenWith2,
                          navTitleBg,
                          cspViolations,
                        });
                      };
                      frame.srcdoc = window.__WikiRaceDOM.buildArticleSrcdoc({
                        title: 'Small',
                        html: '<h2 id="A">One</h2><h2 id="B">Two</h2>',
                        stylesheets: [],
                      });
                    };
                    frame.srcdoc = srcdoc;
                  });
                })()
                """,
                msg_id=100,
            )

            assert res["nav1CollapsedInit"] is True
            assert res["innerCollapsedInit"] is True
            assert res["divCollapsedInit"] is True
            assert res["nav1AfterExpand"] is False
            assert res["innerAfterOuterExpand"] is True
            assert res["innerAfterOwnExpand"] is False
            assert res["divAfterExpand"] is False
            assert res["sidebarHiddenWith3"] is False
            assert res["sidebarHiddenWith2"] is True
            assert res["navTitleBg"] == "rgb(204, 204, 255)"
            assert res["cspViolations"] == []
            assert res["tocItems"] == [
                {"id": "__top__", "text": "(Top)", "isH3": False},
                {"id": "Dup", "text": "History", "isH3": False},
                {"id": "Sub", "text": "Early", "isH3": True},
                {"id": "Dup_2", "text": "History", "isH3": False},
            ]
    finally:
        if browser_proc is not None:
            browser_proc.terminate()
            browser_proc.wait(timeout=5)
        server_proc.terminate()
        server_proc.wait(timeout=5)
        shutil.rmtree(user_data_dir, ignore_errors=True)


@pytest.mark.anyio
async def test_avatar_svg_renderer_and_test_page_in_real_browser() -> None:
    browser_bin = _find_browser()
    if not browser_bin:
        pytest.skip("No headless Chrome/Edge browser installed")

    server_port = _free_port()
    cdp_port = _free_port()
    user_data_dir = tempfile.mkdtemp(prefix="wikirace_avatar_cdp_")

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(server_port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    browser_proc = None
    try:
        for _ in range(40):
            try:
                r = httpx.get(f"http://127.0.0.1:{server_port}/health", timeout=0.5)
                if r.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.15)

        opt_js = httpx.get(
            f"http://127.0.0.1:{server_port}/static/avatar-options.js", timeout=2.0
        )
        assert opt_js.status_code == 200
        assert "window.WikiRaceAvatarOptions=" in opt_js.text
        assert "script-src 'self'" in opt_js.headers.get("Content-Security-Policy", "")

        test_page = httpx.get(
            f"http://127.0.0.1:{server_port}/static/avatar-test.html", timeout=2.0
        )
        assert test_page.status_code == 200
        assert "script-src 'self'" in test_page.headers.get("Content-Security-Policy", "")

        browser_proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={user_data_dir}",
                "--no-sandbox",
                "--disable-gpu",
                f"http://127.0.0.1:{server_port}/static/avatar-test.html",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        ws_url = None
        for _ in range(40):
            try:
                targets = httpx.get(f"http://127.0.0.1:{cdp_port}/json", timeout=0.5).json()
                page_targets = [t for t in targets if t.get("type") == "page"]
                if page_targets:
                    ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                await asyncio.sleep(0.15)
        assert ws_url, "CDP page target did not start"

        async with websockets.connect(ws_url, max_size=10_000_000) as cdp:
            for i in range(40):
                ready = await _cdp_eval(
                    cdp,
                    "document.readyState === 'complete' && Boolean(window.WikiRaceAvatar)",
                    msg_id=10 + i,
                )
                if ready:
                    break
                await asyncio.sleep(0.1)

            res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const scriptSrcs = Array.from(document.querySelectorAll('script[src]')).map((s) =>
                    new URL(s.src).pathname
                  );
                  const idxOpts = scriptSrcs.indexOf('/static/avatar-options.js');
                  const idxAvatar = scriptSrcs.indexOf('/static/avatar.js');
                  const idxTest = scriptSrcs.indexOf('/static/avatar-test.js');
                  const renderedSvgs = document.querySelectorAll('svg.avatar-svg');
                  const summaryText = (document.getElementById('avatar-catalog-summary')?.textContent || '').trim();
                  if (!window.WikiRaceAvatarOptions) {
                    throw new Error('WikiRaceAvatarOptions did not load');
                  }
                  if (!window.WikiRaceAvatar) {
                    throw new Error('WikiRaceAvatar did not initialize');
                  }
                  if (renderedSvgs.length === 0 || !summaryText) {
                    throw new Error(`Avatar test page rendered no avatars (svgs=${renderedSvgs.length})`);
                  }
                  const av = window.WikiRaceAvatar;
                  const cspViolations = [];
                  document.addEventListener('securitypolicyviolation', (e) => {
                    cspViolations.push(`${e.violatedDirective}:${e.blockedURI}`);
                  });

                  const cards = Array.from(document.querySelectorAll('.avatar-test-card'));
                  const svgs32 = Array.from(document.querySelectorAll('.avatar-frame-32 svg'));
                  const svgs128 = Array.from(document.querySelectorAll('.avatar-frame-128 svg'));
                  const widths32 = svgs32.map((el) => Math.round(el.getBoundingClientRect().width));
                  const widths128 = svgs128.map((el) => Math.round(el.getBoundingClientRect().width));
                  const viewBoxes = [...svgs32, ...svgs128].map((el) => el.getAttribute('viewBox'));

                  const darkInk = av.lineInkForFace('#2d1a10');
                  const lightInk = av.lineInkForFace('#f9d5b8');
                  const darkHairStyle = av.hairStyleForFace('#2d1a10');
                  const lightHairStyle = av.hairStyleForFace('#f9d5b8');
                  const capDarkSvg = av.renderAvatarSvg({
                    head: 'oval',
                    eyes: 'dots',
                    eyebrows: 'raised',
                    mouth: 'smile',
                    hair: 'parted',
                    accessory: 'cap',
                    face_color: '#2d1a10',
                    bg_color: '#dbeafe',
                  }, 128);
                  document.body.appendChild(capDarkSvg);
                  const capStrokes = Array.from(
                    capDarkSvg.querySelectorAll('[data-part="cap-crown"], [data-part="cap-brim"]')
                  ).map((el) => el.getAttribute('stroke'));
                  const brimBox = capDarkSvg.querySelector('[data-part="cap-brim"]').getBBox();
                  capDarkSvg.remove();

                  const hbWidths = {};
                  let allHeadbandsClearBrows = true;
                  for (const head of av.HEAD_OPTIONS.map((o) => o.id)) {
                    const hbSvg = av.renderAvatarSvg({
                      head,
                      eyes: 'dots',
                      eyebrows: 'raised',
                      mouth: 'smile',
                      hair: 'none',
                      accessory: 'headband',
                      face_color: '#dfa67b',
                      bg_color: '#dbeafe',
                    }, 128);
                    document.body.appendChild(hbSvg);
                    const box = hbSvg.querySelector('[data-part="headband"]').getBBox();
                    hbWidths[head] = box.width;
                    if (box.y + box.height > 34.5) allHeadbandsClearBrows = false;
                    hbSvg.remove();
                  }

                  let allFittedHairMatchHead = true;
                  for (const head of av.HEAD_OPTIONS.map((o) => o.id)) {
                    const expectedW = av.headHalfWidthAtY(head, 44) * 2;
                    for (const hair of ['short', 'parted']) {
                      const hSvg = av.renderAvatarSvg({
                        head,
                        eyes: 'dots',
                        eyebrows: 'raised',
                        mouth: 'smile',
                        hair,
                        accessory: 'none',
                        face_color: '#dfa67b',
                        bg_color: '#dbeafe',
                      }, 128);
                      document.body.appendChild(hSvg);
                      const hBox = hSvg.querySelector('[data-part="hair-front"]').getBBox();
                      if (hBox.width < expectedW - 1.5 || hBox.width > expectedW + 14) {
                        allFittedHairMatchHead = false;
                      }
                      hSvg.remove();
                    }
                  }
                  const hairHeadsCount = document.querySelectorAll('#avatar-hair-heads-grid .avatar-test-card').length;
                  const accHeadsCount = document.querySelectorAll('#avatar-acc-heads-grid .avatar-test-card').length;
                  const headwearCount = document.querySelectorAll('#avatar-headwear-grid .avatar-test-card').length;
                  const exprCount = document.querySelectorAll('#avatar-expressions-grid .avatar-test-card').length;
                  const colorsCount = document.querySelectorAll('#avatar-colors-grid .avatar-test-card').length;
                  const facialHairGridCount = document.querySelectorAll('#avatar-facial-hair-grid .avatar-test-card').length;
                  const detailsGridCount = document.querySelectorAll('#avatar-details-grid .avatar-test-card').length;
                  const matrixInitCount = document.querySelectorAll('#avatar-matrix-grid .avatar-test-card').length;
                  const noneBrowSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), eyebrows: 'none' }, 128);
                  const unibrowSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), eyebrows: 'unibrow' }, 128);
                  const fangsSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), mouth: 'fangs' }, 128);
                  const coloredSvg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    eyes: 'wide',
                    hair: 'parted',
                    hair_color: '#dc2626',
                    eye_color: '#2563eb',
                  }, 128);
                  const capBobSvg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    hair: 'bob',
                    accessory: 'cap',
                  }, 128);
                  const noneBrowParts = noneBrowSvg.querySelectorAll('[data-part="eyebrow"]').length;
                  const unibrowParts = unibrowSvg.querySelectorAll('[data-part="eyebrow"]').length;
                  const fangsWhitePolys = Array.from(fangsSvg.querySelectorAll('path')).filter(
                    (p) => p.getAttribute('fill') === '#ffffff'
                  ).length;
                  const coloredHairFill = coloredSvg.querySelector('[data-part="hair-front"]')?.getAttribute('fill');
                  const hasEyeBlue = Array.from(coloredSvg.querySelectorAll('circle')).some(
                    (c) => c.getAttribute('fill') === '#2563eb'
                  );
                  const capHasClippedBack = Boolean(capBobSvg.querySelector('[data-part="hair-back-clipped"]'));
                  const capHidesFrontHair = !capBobSvg.querySelector('[data-part="hair-front"]');

                  const twoToneGradSvg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    hair: 'parted',
                    hair_color: 'split_bw',
                    bg_color: 'grad_sunrise',
                  }, 128);
                  const transparentSvg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    bg_color: 'transparent',
                  }, 128);
                  const twoToneHairFill = twoToneGradSvg.querySelector('[data-part="hair-front"]')?.getAttribute('fill') || '';
                  const gradBgFill = twoToneGradSvg.querySelector('[data-part="backdrop"]')?.getAttribute('fill') || '';
                  const hasTransparentBackdrop = Boolean(transparentSvg.querySelector('[data-part="backdrop"]'));
                  const cobaltSkinInk = av.lineInkForFace('#2563eb');
                  const mintSkinInk = av.lineInkForFace('#a7f3d0');

                  // Filter matrix test
                  const catSel = document.getElementById('filter-category');
                  const headSel = document.getElementById('filter-head');
                  catSel.value = 'eye_color';
                  headSel.value = 'oval';
                  catSel.dispatchEvent(new Event('change'));
                  const filteredEyeCount = document.querySelectorAll('#avatar-matrix-grid .avatar-test-card').length;
                  catSel.value = 'bg_color';
                  headSel.value = 'square';
                  catSel.dispatchEvent(new Event('change'));
                  const filteredBgCount = document.querySelectorAll('#avatar-matrix-grid .avatar-test-card').length;
                  catSel.value = 'all';
                  headSel.value = 'all';
                  catSel.dispatchEvent(new Event('change'));

                  const noseClownSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), nose: 'clown' }, 128);
                  const nosePartsCount = noseClownSvg.querySelectorAll('[data-part="nose"]').length;
                  const noneNoseSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), nose: 'none' }, 128);
                  const noneNosePartsCount = noneNoseSvg.querySelectorAll('[data-part="nose"]').length;

                  let allBeardsFitHead = true;
                  for (const head of av.HEAD_OPTIONS.map((o) => o.id)) {
                    const bSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), head, facial_hair: 'full_beard' }, 128);
                    document.body.appendChild(bSvg);
                    const beardEl = bSvg.querySelector('[data-part="facial-hair"]');
                    const bBox = beardEl ? beardEl.getBBox() : { width: 0 };
                    let maxLowerW = 0;
                    for (let yy = 52; yy <= 84; yy += 2) {
                      maxLowerW = Math.max(maxLowerW, av.headHalfWidthAtY(head, yy) * 2);
                    }
                    if (bBox.width < maxLowerW - 1.5) allBeardsFitHead = false;
                    bSvg.remove();
                  }

                  let allFacialHairMouthCombosValid = true;
                  for (const fh of av.FACIAL_HAIR_OPTIONS) {
                    for (const mouth of av.MOUTH_OPTIONS) {
                      const comboSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), facial_hair: fh.id, mouth: mouth.id }, 32);
                      if (fh.id !== 'none' && !comboSvg.querySelector('[data-part="facial-hair"]')) {
                        allFacialHairMouthCombosValid = false;
                      }
                    }
                  }
                  let allFacialHairHeadCombosValid = true;
                  for (const fh of av.FACIAL_HAIR_OPTIONS) {
                    for (const head of av.HEAD_OPTIONS.map((o) => o.id)) {
                      const hCombo = av.renderAvatarSvg({ ...av.defaultAvatar(), head, facial_hair: fh.id }, 32);
                      if (fh.id !== 'none' && !hCombo.querySelector('[data-part="facial-hair"]')) {
                        allFacialHairHeadCombosValid = false;
                      }
                    }
                  }
                  const longCapSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), hair: 'long_straight', accessory: 'cap' }, 128);
                  const longCapClippedBack = Boolean(longCapSvg.querySelector('[data-part="hair-back-clipped"]'));

                  const comboB5Svg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    hair: 'long_wavy',
                    eyewear: 'aviators',
                    headwear: 'crown',
                    earrings: 'stars',
                    face_details: 'scar_eye',
                  }, 128);
                  const hijabSvg = av.renderAvatarSvg({
                    ...av.defaultAvatar(),
                    hair: 'afro',
                    headwear: 'hijab',
                  }, 128);
                  const legacyMigrated = av.normalizeAvatar({
                    head: 'oval',
                    accessory: 'cap',
                  });
                  const b5EyewearCount = comboB5Svg.querySelectorAll('[data-part="eyewear"]').length;
                  const b5HeadwearCount = comboB5Svg.querySelectorAll('[data-part="headwear"]').length;
                  const b5EarringsCount = comboB5Svg.querySelectorAll('[data-part="earrings"]').length;
                  const b5DetailCount = comboB5Svg.querySelectorAll('[data-part="face-detail"]').length;
                  const hijabHidesFrontHair = !hijabSvg.querySelector('[data-part="hair-front"]');

                  const stylesGridCount = document.querySelectorAll('#avatar-styles-grid .avatar-test-card').length;
                  const markerSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), line_style: 'marker' }, 128);
                  const sketchySvg = av.renderAvatarSvg({ ...av.defaultAvatar(), line_style: 'sketchy' }, 128);
                  const dottedSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), line_style: 'dotted' }, 128);
                  const invertedSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), outline_color: 'inverted', face_color: '#f9d5b8' }, 128);
                  const blueInkSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), outline_color: '#2563eb' }, 128);
                  const doodleStarsSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), bg_color: 'doodle_stars' }, 128);
                  const doodleSpeedSvg = av.renderAvatarSvg({ ...av.defaultAvatar(), bg_color: 'doodle_speed' }, 128);
                  const sketchyLinesCount = sketchySvg.querySelectorAll('[data-part="sketch-line"]').length;
                  const dottedHasDash = Array.from(dottedSvg.querySelectorAll('[stroke-dasharray]')).length >= 2;
                  const markerHeadWidth = parseFloat(markerSvg.querySelector('circle[stroke-width]')?.getAttribute('stroke-width') || '0');
                  const invertedInkLight = invertedSvg.querySelector('circle[stroke="#f4efe6"]') !== null;
                  const blueInkApplied = blueInkSvg.querySelector('circle[stroke="#2563eb"]') !== null;
                  const doodleStarsParts = doodleStarsSvg.querySelectorAll('[data-part="backdrop-doodle"]').length;
                  const doodleSpeedParts = doodleSpeedSvg.querySelectorAll('[data-part="backdrop-doodle"]').length;

                  const fallbackBad = av.normalizeAvatar({ head: 'bad_id', hair: 'x', unknown_key: 123 });
                  const fallbackPartial = av.normalizeAvatar({ head: 'oval' });
                  const fallbackNull = av.normalizeAvatar(null);

                  document.getElementById('btn-randomize-grid').click();
                  const cardsAfter = document.querySelectorAll('.avatar-test-card').length;

                  return {
                    counts: {
                      head: av.HEAD_OPTIONS.length,
                      eyes: av.EYE_OPTIONS.length,
                      eyebrows: av.EYEBROW_OPTIONS.length,
                      nose: av.NOSE_OPTIONS.length,
                      mouth: av.MOUTH_OPTIONS.length,
                      hair: av.HAIR_OPTIONS.length,
                      hair_color: av.HAIR_COLOR_OPTIONS.length,
                      eye_color: av.EYE_COLOR_OPTIONS.length,
                      facial_hair: av.FACIAL_HAIR_OPTIONS.length,
                      face_details: av.FACE_DETAILS_OPTIONS.length,
                      eyewear: av.EYEWEAR_OPTIONS.length,
                      headwear: av.HEADWEAR_OPTIONS.length,
                      earrings: av.EARRINGS_OPTIONS.length,
                      line_style: av.LINE_STYLE_OPTIONS.length,
                      outline_color: av.OUTLINE_COLOR_OPTIONS.length,
                      face_color: av.FACE_COLOR_OPTIONS.length,
                      bg_color: av.BG_COLOR_OPTIONS.length,
                    },
                    stylesGridCount,
                    sketchyLinesCount,
                    dottedHasDash,
                    markerHeadWidth,
                    invertedInkLight,
                    blueInkApplied,
                    doodleStarsParts,
                    doodleSpeedParts,
                    hasNoneBrows: av.EYEBROW_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneNose: av.NOSE_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneHair: av.HAIR_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneFacialHair: av.FACIAL_HAIR_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneFaceDetails: av.FACE_DETAILS_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneEyewear: av.EYEWEAR_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneHeadwear: av.HEADWEAR_OPTIONS.some((o) => o.id === 'none'),
                    hasNoneEarrings: av.EARRINGS_OPTIONS.some((o) => o.id === 'none'),
                    legacyCapMigrated: legacyMigrated.headwear,
                    b5EyewearCount,
                    b5HeadwearCount,
                    b5EarringsCount,
                    b5DetailCount,
                    hijabHidesFrontHair,
                    noneBrowParts,
                    unibrowParts,
                    nosePartsCount,
                    noneNosePartsCount,
                    fangsWhitePolys,
                    coloredHairFill,
                    hasEyeBlue,
                    capHasClippedBack,
                    capHidesFrontHair,
                    twoToneHairFill,
                    gradBgFill,
                    hasTransparentBackdrop,
                    cobaltSkinInk,
                    mintSkinInk,
                    hatRuleMode: av.LAYER_RULES?.headwearRules?.cap?.hairClip,
                    matrixInitCount,
                    filteredEyeCount,
                    filteredBgCount,
                    allBeardsFitHead,
                    allFacialHairMouthCombosValid,
                    allFacialHairHeadCombosValid,
                    longCapClippedBack,
                    cardsLen: cards.length,
                    cardsAfter,
                    renderedSvgCount: renderedSvgs.length,
                    summaryText,
                    scriptOrderValid: idxOpts !== -1 && idxOpts < idxAvatar && idxAvatar < idxTest,
                    hairHeadsCount,
                    accHeadsCount,
                    headwearCount,
                    exprCount,
                    colorsCount,
                    facialHairGridCount,
                    detailsGridCount,
                    widths32All32: widths32.length === cards.length && widths32.every((w) => w === 32),
                    widths128All128: widths128.length === cards.length && widths128.every((w) => w === 128),
                    viewBoxesAllValid: viewBoxes.every((vb) => vb === '0 0 100 100'),
                    darkInk,
                    lightInk,
                    darkHairDarkFill: av.hexRelativeLuminance(darkHairStyle.fill) < 0.05,
                    darkHairSubtleRim: darkHairStyle.strokeWidth <= 2.0,
                    lightHairDistinct: lightHairStyle.stroke === '#1f2328',
                    capHasNoCreamStroke: capStrokes.length === 2 && capStrokes.every((s) => s === '#172554'),
                    capBrimClearsBrows: brimBox.y + brimBox.height <= 33.5,
                    headbandClearsBrows: allHeadbandsClearBrows,
                    headbandFollowsSquare: hbWidths.square > hbWidths.oval + 8,
                    allFittedHairMatchHead,
                    fallbackBadHead: fallbackBad.head,
                    fallbackBadHair: fallbackBad.hair,
                    fallbackHasExtra: Object.prototype.hasOwnProperty.call(fallbackBad, 'unknown_key'),
                    fallbackPartialHead: fallbackPartial.head,
                    fallbackPartialMouth: fallbackPartial.mouth,
                    fallbackPartialNose: fallbackPartial.nose,
                    fallbackPartialFacialHair: fallbackPartial.facial_hair,
                    fallbackPartialDetails: fallbackPartial.face_details,
                    fallbackNullKeys: Object.keys(fallbackNull).length,
                    categoriesCount: av.CATEGORIES.length,
                    cspViolations,
                  };
                })()
                """,
                msg_id=100,
            )

            assert res["counts"] == {
                "head": 10,
                "eyes": 20,
                "eyebrows": 14,
                "nose": 7,
                "mouth": 24,
                "hair": 30,
                "hair_color": 20,
                "eye_color": 10,
                "facial_hair": 12,
                "face_details": 10,
                "eyewear": 15,
                "headwear": 21,
                "earrings": 7,
                "line_style": 4,
                "outline_color": 10,
                "face_color": 20,
                "bg_color": 30,
            }
            assert res["stylesGridCount"] == 14
            assert res["sketchyLinesCount"] >= 3
            assert res["dottedHasDash"] is True
            assert res["markerHeadWidth"] >= 3.0
            assert res["invertedInkLight"] is True
            assert res["blueInkApplied"] is True
            assert res["doodleStarsParts"] == 6
            assert res["doodleSpeedParts"] == 16
            assert res["hasNoneBrows"] is True
            assert res["hasNoneNose"] is True
            assert res["hasNoneHair"] is True
            assert res["hasNoneFacialHair"] is True
            assert res["hasNoneFaceDetails"] is True
            assert res["hasNoneEyewear"] is True
            assert res["hasNoneHeadwear"] is True
            assert res["hasNoneEarrings"] is True
            assert res["legacyCapMigrated"] == "cap"
            assert res["b5EyewearCount"] >= 1
            assert res["b5HeadwearCount"] == 1
            assert res["b5EarringsCount"] == 2
            assert res["b5DetailCount"] == 1
            assert res["hijabHidesFrontHair"] is True
            assert res["noneBrowParts"] == 0
            assert res["unibrowParts"] == 1
            assert res["nosePartsCount"] == 1
            assert res["noneNosePartsCount"] == 0
            assert res["fangsWhitePolys"] == 2
            assert res["coloredHairFill"] == "#dc2626"
            assert res["hasEyeBlue"] is True
            assert res["capHasClippedBack"] is True
            assert res["longCapClippedBack"] is True
            assert res["capHidesFrontHair"] is True
            assert res["twoToneHairFill"].startswith("url(#wr-av-hgrad-")
            assert res["gradBgFill"].startswith("url(#wr-av-bggrad-")
            assert res["hasTransparentBackdrop"] is False
            assert res["cobaltSkinInk"] == "#f4efe6"
            assert res["mintSkinInk"] == "#1f2328"
            assert res["hatRuleMode"] == "full_cover"
            assert res["allBeardsFitHead"] is True
            assert res["allFacialHairMouthCombosValid"] is True
            assert res["allFacialHairHeadCombosValid"] is True
            assert res["hairHeadsCount"] == 300
            assert res["accHeadsCount"] == 129
            assert res["headwearCount"] == 180
            assert res["exprCount"] == 65
            assert res["colorsCount"] == 30
            assert res["facialHairGridCount"] == 384
            assert res["detailsGridCount"] == 20
            assert res["matrixInitCount"] == 2540
            assert res["filteredEyeCount"] == 10
            assert res["filteredBgCount"] == 30
            assert res["cardsLen"] == 3677
            assert res["cardsAfter"] == 3677
            assert res["renderedSvgCount"] == 7354
            assert "10 heads, 20 eyes" in res["summaryText"]
            assert res["scriptOrderValid"] is True
            assert res["widths32All32"] is True
            assert res["widths128All128"] is True
            assert res["viewBoxesAllValid"] is True
            assert res["darkInk"] == "#f4efe6"
            assert res["lightInk"] == "#1f2328"
            assert res["darkHairDarkFill"] is True
            assert res["darkHairSubtleRim"] is True
            assert res["lightHairDistinct"] is True
            assert res["capHasNoCreamStroke"] is True
            assert res["capBrimClearsBrows"] is True
            assert res["headbandClearsBrows"] is True
            assert res["headbandFollowsSquare"] is True
            assert res["allFittedHairMatchHead"] is True
            assert res["fallbackBadHead"] == "round"
            assert res["fallbackBadHair"] == "parted"
            assert res["fallbackHasExtra"] is False
            assert res["fallbackPartialHead"] == "oval"
            assert res["fallbackPartialMouth"] == "smile"
            assert res["fallbackPartialNose"] == "none"
            assert res["fallbackPartialFacialHair"] == "none"
            assert res["fallbackPartialDetails"] == "none"
            assert res["fallbackNullKeys"] == 17
            assert res["categoriesCount"] == 17
            assert res["cspViolations"] == []
    finally:
        if browser_proc is not None:
            browser_proc.terminate()
            browser_proc.wait(timeout=5)
        server_proc.terminate()
        server_proc.wait(timeout=5)
        shutil.rmtree(user_data_dir, ignore_errors=True)


@pytest.mark.anyio
async def test_join_and_lobby_avatar_editor_in_real_browser() -> None:
    browser_bin = _find_browser()
    if not browser_bin:
        pytest.skip("No headless Chrome/Edge browser installed")

    server_port = _free_port()
    cdp_port = _free_port()
    user_data_dir = tempfile.mkdtemp(prefix="wikirace_avatar_step3_cdp_")

    server_code = (
        "import uvicorn\n"
        "import app.rooms as rooms_mod\n"
        "rooms_mod.COUNTDOWN_SECONDS = 0.6\n"
        "from app.main import create_app\n"
        "from app.rooms import RoomManager\n"
        "from tests.conftest import MockWikiClient\n"
        "wiki = MockWikiClient()\n"
        "wiki.add_article('Alpha', ['Gamma'])\n"
        "wiki.add_article('Gamma', ['Alpha'])\n"
        "wiki.random_queue = ['Alpha', 'Gamma']\n"
        "rm = RoomManager()\n"
        "app = create_app(room_manager=rm, wiki_client=wiki)\n"
        f"uvicorn.run(app, host='127.0.0.1', port={server_port}, log_level='warning')\n"
    )
    server_proc = subprocess.Popen(
        [sys.executable, "-c", server_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    browser_proc = None
    try:
        for _ in range(40):
            try:
                r = httpx.get(f"http://127.0.0.1:{server_port}/health", timeout=0.5)
                if r.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.15)

        idx_resp = httpx.get(f"http://127.0.0.1:{server_port}/", timeout=2.0)
        assert idx_resp.status_code == 200
        assert "avatar-options." in idx_resp.text
        assert "avatar." in idx_resp.text

        browser_proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={user_data_dir}",
                "--no-sandbox",
                "--disable-gpu",
                f"http://127.0.0.1:{server_port}/",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        ws_url = None
        for _ in range(40):
            try:
                targets = httpx.get(f"http://127.0.0.1:{cdp_port}/json", timeout=0.5).json()
                page_targets = [t for t in targets if t.get("type") == "page"]
                if page_targets:
                    ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                await asyncio.sleep(0.15)
        assert ws_url, "Chrome CDP page target did not open"

        async with websockets.connect(ws_url, max_size=4 * 1024 * 1024) as cdp:
            async def _wait_ready(base_id: int) -> None:
                for i in range(40):
                    if await _cdp_eval(
                        cdp,
                        "document.readyState === 'complete' && Boolean(window.WikiRaceAvatar)",
                        msg_id=base_id + i,
                    ):
                        return
                    await asyncio.sleep(0.1)

            async def _reload(base_id: int) -> None:
                await _cdp_eval(cdp, "location.reload()", msg_id=base_id)
                await asyncio.sleep(0.25)
                await _wait_ready(base_id + 100)

            await _wait_ready(1)

            # 1. Verify random default rendered on landing + fallback behavior on localStorage
            init_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const previewSvg = document.querySelector('#landing-avatar-preview-btn svg.avatar-svg');
                  const saved = JSON.parse(localStorage.getItem('wikirace_avatar') || 'null');
                  return {
                    hasPreview: Boolean(previewSvg),
                    savedKeys: saved ? Object.keys(saved).length : 0,
                    initialEyes: saved ? saved.eyes : null,
                  };
                })()
                """,
                msg_id=3,
            )
            assert init_res["hasPreview"] is True
            assert init_res["savedKeys"] == 17

            # Corrupt storage -> reload falls back to random valid 17-key avatar
            await _cdp_eval(
                cdp,
                "(() => { localStorage.setItem('wikirace_avatar', '{not-json'); return true; })()",
                msg_id=4,
            )
            await _reload(5)
            corrupt_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const saved = JSON.parse(localStorage.getItem('wikirace_avatar') || 'null');
                  return {
                    validLen: saved ? Object.keys(saved).length : 0,
                    hasSvg: Boolean(document.querySelector('#landing-avatar-preview-btn svg.avatar-svg')),
                  };
                })()
                """,
                msg_id=6,
            )
            assert corrupt_res["validLen"] == 17
            assert corrupt_res["hasSvg"] is True

            # Partial / unknown fields -> normalize falls back missing/bad fields to DEFAULTS
            await _cdp_eval(
                cdp,
                """
                (() => {
                  localStorage.setItem('wikirace_avatar', JSON.stringify({ head: 'oval', hair: 'invalid_hair', bogus: 123 }));
                  return true;
                })()
                """,
                msg_id=7,
            )
            await _reload(8)
            partial_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const av = window.WikiRaceAvatar;
                  const orig = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  // Trigger an update using the editor (open modal via click)
                  document.getElementById('btn-landing-avatar-edit').click();
                  const undoInitDisabled = document.getElementById('btn-editor-undo').disabled;
                  const tabs = document.querySelectorAll('#avatar-editor-tabs .avatar-tab');
                  // Switch to Eyes tab via keyboard ArrowRight
                  tabs[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
                  const activeTabText = document.querySelector('#avatar-editor-tabs .avatar-tab[aria-selected="true"]').textContent;
                  // Pick 2nd eye option ('wide') via click -> undo enabled
                  const eyeBtns = document.querySelectorAll('#avatar-editor-options .avatar-option-btn');
                  eyeBtns[1].click();
                  const undoAfterEditDisabled = document.getElementById('btn-editor-undo').disabled;
                  // Test Randomize -> Undo -> Reset inside editor
                  document.getElementById('btn-editor-shuffle').click();
                  document.getElementById('btn-editor-undo').click();
                  const savedAfterUndo = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  document.getElementById('btn-editor-reset').click();
                  const savedAfterReset = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  document.getElementById('btn-editor-undo').click();
                  // Press Escape to close editor & verify focus returned
                  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
                  const closed = document.getElementById('avatar-editor-overlay').classList.contains('hidden');
                  const focusedId = document.activeElement ? document.activeElement.id : '';
                  const savedAfter = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  return {
                    origHead: orig.head,
                    undoInitDisabled,
                    undoAfterEditDisabled,
                    savedAfterUndoEyes: savedAfterUndo.eyes,
                    savedAfterResetHead: savedAfterReset.head,
                    savedAfterResetEyes: savedAfterReset.eyes,
                    activeTabText,
                    closed,
                    focusedId,
                    savedHead: savedAfter.head,
                    savedHair: savedAfter.hair,
                    savedEyes: savedAfter.eyes,
                    hasBogus: Object.prototype.hasOwnProperty.call(savedAfter, 'bogus'),
                    defaultHair: av.DEFAULTS.hair,
                  };
                })()
                """,
                msg_id=9,
            )
            assert partial_res["origHead"] == "oval"
            assert partial_res["undoInitDisabled"] is True
            assert partial_res["undoAfterEditDisabled"] is False
            assert partial_res["savedAfterUndoEyes"] == "wide"
            assert partial_res["savedAfterResetHead"] == "round"
            assert partial_res["savedAfterResetEyes"] == "dots"
            assert partial_res["activeTabText"] == "Brows" or partial_res["activeTabText"] == "Eyes"
            assert partial_res["activeTabText"] == "Eyes"
            assert partial_res["closed"] is True
            assert partial_res["focusedId"] == "btn-landing-avatar-edit"
            assert partial_res["savedHead"] == "oval"
            assert partial_res["savedHair"] == partial_res["defaultHair"]
            assert partial_res["savedEyes"] == "wide"
            assert partial_res["hasBogus"] is False

            # Hook WebSocket constructor to verify NO avatar in URL & first message is set_avatar
            await _cdp_eval(
                cdp,
                """
                (() => {
                  window.__wsLog = [];
                  window.__cspViolations = [];
                  document.addEventListener('securitypolicyviolation', (e) => {
                    window.__cspViolations.push(e.violatedDirective);
                  });
                  const OrigWS = window.WebSocket;
                  window.WebSocket = function(url, protocols) {
                    const ws = protocols !== undefined ? new OrigWS(url, protocols) : new OrigWS(url);
                    const entry = { url, sent: [] };
                    window.__wsLog.push(entry);
                    const origSend = ws.send.bind(ws);
                    ws.send = function(data) {
                      entry.sent.push(JSON.parse(data));
                      return origSend(data);
                    };
                    return ws;
                  };
                  window.WebSocket.prototype = OrigWS.prototype;
                  window.WebSocket.OPEN = OrigWS.OPEN;
                  window.WebSocket.CLOSED = OrigWS.CLOSED;
                  window.WebSocket.CONNECTING = OrigWS.CONNECTING;
                  window.WebSocket.CLOSING = OrigWS.CLOSING;

                  document.getElementById('input-username').value = 'Alice';
                  document.getElementById('btn-create-room').click();
                  return true;
                })()
                """,
                msg_id=10,
            )
            await asyncio.sleep(0.6)

            lobby_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const roomCode = document.getElementById('lobby-room-code').textContent.trim();
                  const wsEntry = window.__wsLog[0] || { url: '', sent: [] };
                  const lobbyAvatars = document.querySelectorAll('#lobby-players-list svg.avatar-svg');
                  const shuffleBtn = document.getElementById('btn-lobby-shuffle');
                  const editBtn = document.getElementById('btn-lobby-avatar-edit');
                  return {
                    roomCode,
                    wsUrl: wsEntry.url,
                    firstMsg: wsEntry.sent[0] || null,
                    lobbyAvatarCount: lobbyAvatars.length,
                    shuffleDisabled: shuffleBtn.disabled,
                    editDisabled: editBtn.disabled,
                  };
                })()
                """,
                msg_id=11,
            )
            code = lobby_res["roomCode"]
            assert len(code) == 6
            assert "avatar" not in lobby_res["wsUrl"].lower()
            assert lobby_res["firstMsg"]["type"] == "set_avatar"
            assert lobby_res["firstMsg"]["avatar"]["head"] == "oval"
            assert lobby_res["firstMsg"]["avatar"]["eyes"] == "wide"
            assert lobby_res["lobbyAvatarCount"] == 1
            assert lobby_res["shuffleDisabled"] is False
            assert lobby_res["editDisabled"] is False

            # Connect a 2nd WS client (Bob) and watch Alice edit avatar in Lobby -> Bob receives avatar_updated
            bob_ws_url = f"ws://127.0.0.1:{server_port}/ws/{code}?username=Bob"
            async with websockets.connect(bob_ws_url) as bob_ws:
                bob_join_msg = json.loads(await bob_ws.recv())
                assert bob_join_msg["type"] == "room_state"
                await bob_ws.send(json.dumps({
                    "type": "set_avatar",
                    "avatar": {
                        "head": "square",
                        "eyes": "happy",
                        "eyebrows": "arched",
                        "mouth": "grin",
                        "hair": "curly",
                        "accessory": "round_glasses",
                        "face_color": "#f1c29b",
                        "bg_color": "#dcfce7",
                    },
                }))
                while True:
                    m = json.loads(await asyncio.wait_for(bob_ws.recv(), timeout=5.0))
                    if m.get("type") == "error":
                        raise AssertionError(f"Bob set_avatar failed: {m}")
                    if m.get("type") == "avatar_updated" and m.get("username") == "Bob":
                        break

                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.getElementById('btn-lobby-avatar-edit').click();
                      // Open modal stays open; shuffle once inside modal
                      document.getElementById('btn-editor-shuffle').click();
                      return true;
                    })()
                    """,
                    msg_id=12,
                )
                alice_updated = None
                for _ in range(10):
                    m = json.loads(await asyncio.wait_for(bob_ws.recv(), timeout=2.0))
                    if m.get("type") == "avatar_updated" and m.get("username") == "Alice":
                        alice_updated = m["avatar"]
                        break
                assert alice_updated is not None

                # Configure Alpha -> Gamma and start countdown via Bob? Only host (Alice) can update_config / start_game.
                # Send update_config + start_game directly through Alice's hooked UI controls:
                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      // Directly use search / WS via UI: fill manual inputs and trigger Alice's active WS
                      return document.querySelectorAll('#lobby-players-list svg.avatar-svg').length;
                    })()
                    """,
                    msg_id=13,
                )
                # Verify Alice sees 2 avatars in #lobby-players-list
                assert await _cdp_eval(
                    cdp,
                    "document.querySelectorAll('#lobby-players-list svg.avatar-svg').length",
                    msg_id=14,
                ) == 2

                # Start race via UI (Alpha -> Gamma), verify editor closes and controls lock during countdown -> running -> play_again
                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.querySelector('.seg-btn[data-slot="start"][data-mode="random"]').click();
                      document.querySelector('.seg-btn[data-slot="end"][data-mode="random"]').click();
                      return true;
                    })()
                    """,
                    msg_id=15,
                )
                await asyncio.sleep(0.35)
                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.getElementById('btn-start-game').click();
                      return true;
                    })()
                    """,
                    msg_id=16,
                )
                await asyncio.sleep(0.15)
                countdown_lock = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      shuffleDisabled: document.getElementById('btn-lobby-shuffle').disabled,
                      editDisabled: document.getElementById('btn-lobby-avatar-edit').disabled,
                      editorHidden: document.getElementById('avatar-editor-overlay').classList.contains('hidden'),
                    }))()
                    """,
                    msg_id=17,
                )
                assert countdown_lock == {"shuffleDisabled": True, "editDisabled": True, "editorHidden": True}

                while True:
                    m = json.loads(await asyncio.wait_for(bob_ws.recv(), timeout=3.0))
                    if m.get("type") == "game_started":
                        break
                await asyncio.sleep(0.15)
                race_avatars = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      count: document.querySelectorAll('#race-players-list svg.avatar-svg').length,
                      widths: Array.from(document.querySelectorAll('#race-players-list svg.avatar-svg')).map(
                        (el) => Number(el.getAttribute('width'))
                      ),
                    }))()
                    """,
                    msg_id=171,
                )
                assert race_avatars == {"count": 2, "widths": [24, 24]}

                await bob_ws.send(json.dumps({"type": "move", "title": "Gamma"}))
                while True:
                    m = json.loads(await asyncio.wait_for(bob_ws.recv(), timeout=3.0))
                    if m.get("type") == "game_over":
                        break
                await asyncio.sleep(0.25)
                results_avatars = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      count: document.querySelectorAll('#results-paths-grid svg.avatar-svg').length,
                      widths: Array.from(document.querySelectorAll('#results-paths-grid svg.avatar-svg')).map(
                        (el) => Number(el.getAttribute('width'))
                      ),
                      names: Array.from(document.querySelectorAll('#results-paths-grid .result-card-head .player-name')).map(
                        (el) => el.textContent
                      ),
                    }))()
                    """,
                    msg_id=172,
                )
                assert results_avatars["count"] == 2
                assert results_avatars["widths"] == [32, 32]
                assert set(results_avatars["names"]) == {"Alice", "Bob"}

                await _cdp_eval(
                    cdp,
                    "(() => { document.getElementById('btn-play-again').click(); return true; })()",
                    msg_id=18,
                )
                await asyncio.sleep(0.35)
                unlocked_after_play_again = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      shuffleDisabled: document.getElementById('btn-lobby-shuffle').disabled,
                      editDisabled: document.getElementById('btn-lobby-avatar-edit').disabled,
                    }))()
                    """,
                    msg_id=19,
                )
                assert unlocked_after_play_again == {"shuffleDisabled": False, "editDisabled": False}

            # Verify zero CSP violations during lobby/editor/countdown/race/play_again
            assert await _cdp_eval(cdp, "window.__cspViolations || []", msg_id=20) == []

            # Reload page & verify reconnect keeps Alice's server-side avatar
            await _cdp_eval(
                cdp,
                """
                (() => {
                  // Clear localStorage avatar before reload to verify server reconnect restores Alice's avatar!
                  localStorage.removeItem('wikirace_avatar');
                  return true;
                })()
                """,
                msg_id=21,
            )
            await _reload(22)
            await _cdp_eval(
                cdp,
                f"""
                (() => {{
                  window.__cspViolations = [];
                  document.addEventListener('securitypolicyviolation', (e) => {{
                    window.__cspViolations.push(e.violatedDirective);
                  }});
                  document.getElementById('input-username').value = 'Alice';
                  document.getElementById('input-room-code').value = '{code}';
                  document.getElementById('btn-join-room').click();
                  return true;
                }})()
                """,
                msg_id=23,
            )
            await asyncio.sleep(0.6)
            reconn_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const savedAfterReconnect = JSON.parse(localStorage.getItem('wikirace_avatar') || 'null');
                  const lobbySvgs = document.querySelectorAll('#lobby-players-list svg.avatar-svg').length;
                  return {
                    savedAfterReconnect,
                    lobbySvgs,
                    cspViolations: window.__cspViolations || [],
                  };
                })()
                """,
                msg_id=24,
            )
            assert reconn_res["savedAfterReconnect"] == alice_updated
            assert reconn_res["lobbySvgs"] == 2
            assert reconn_res["cspViolations"] == []
    finally:
        if browser_proc is not None:
            browser_proc.terminate()
            browser_proc.wait(timeout=5)
        server_proc.terminate()
        server_proc.wait(timeout=5)
        shutil.rmtree(user_data_dir, ignore_errors=True)
