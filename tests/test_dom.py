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
        "from app.wiki import TargetSummary\n"
        "from tests.conftest import MockWikiClient\n"
        "wiki = MockWikiClient()\n"
        "wiki.add_article('Alpha', ['Gamma'])\n"
        "wiki.add_article('Gamma', ['Alpha'])\n"
        "wiki.summaries['Gamma'] = TargetSummary(\n"
        "    title='Gamma',\n"
        "    description='Third letter of the Greek alphabet',\n"
        "    extract='Gamma is the third letter of the Greek alphabet. In the system of Greek numerals it has a value of 3. Across mathematics, physics, astronomy, and engineering, gamma serves as a standard symbol representing curves, decay rates, photon radiation, and relativistic Lorentz factors in countless classic derivations.',\n"
        "    thumbnail_url=None,\n"
        ")\n"
        "wiki.random_queue = ['Alpha', 'Gamma']\n"
        "wiki.search_map['Alp'] = ['Alpha']\n"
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

            # Verify randomAvatar() and Shuffle avoid low contrast while manual combinations remain unrestricted
            contrast_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const av = window.WikiRaceAvatar;
                  let allHighContrast = true;
                  for (let i = 0; i < 120; i += 1) {
                    const r = av.randomAvatar();
                    if (!av.isHighContrastAvatar(r)) {
                      allHighContrast = false;
                      break;
                    }
                  }
                  let shuffleOk = true;
                  for (let i = 0; i < 15; i += 1) {
                    document.getElementById('btn-landing-shuffle').click();
                    const cur = JSON.parse(localStorage.getItem('wikirace_avatar'));
                    if (!av.isHighContrastAvatar(cur)) {
                      shuffleOk = false;
                      break;
                    }
                  }
                  const manualDarkCombo = av.normalizeAvatar({
                    face_color: '#2d1a10',
                    bg_color: '#0f172a',
                    outline_color: 'inverted',
                  });
                  return {
                    allHighContrast,
                    shuffleOk,
                    manualFace: manualDarkCombo.face_color,
                    manualBg: manualDarkCombo.bg_color,
                    manualOutline: manualDarkCombo.outline_color,
                  };
                })()
                """,
                msg_id=65,
            )
            assert contrast_res["allHighContrast"] is True
            assert contrast_res["shuffleOk"] is True
            assert contrast_res["manualFace"] == "#2d1a10"
            assert contrast_res["manualBg"] == "#0f172a"
            assert contrast_res["manualOutline"] == "inverted"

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
                  // Open modal via click -> draft initialized, undo disabled
                  document.getElementById('btn-landing-avatar-edit').click();
                  const undoInitDisabled = document.getElementById('btn-editor-undo').disabled;
                  const tabs = document.querySelectorAll('#avatar-editor-tabs .avatar-tab');
                  // Switch to Eyes tab via keyboard ArrowRight
                  tabs[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
                  const activeTabText = document.querySelector('#avatar-editor-tabs .avatar-tab[aria-selected="true"]').textContent;
                  // Pick 2nd eye option ('wide') via click -> updates preview & enables Undo, NOT saved to localStorage yet
                  const eyeBtns = document.querySelectorAll('#avatar-editor-options .avatar-option-btn');
                  const previewBefore = document.getElementById('avatar-editor-preview').innerHTML;
                  eyeBtns[1].click();
                  const previewAfterEye = document.getElementById('avatar-editor-preview').innerHTML;
                  const undoAfterEditDisabled = document.getElementById('btn-editor-undo').disabled;
                  const storageWhileDrafting = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  // Swatches exist on every category and update draft preview without saving
                  const swatchCount = document.querySelectorAll('#avatar-editor-swatches .avatar-swatch-btn').length;
                  document.querySelectorAll('#avatar-editor-swatches .avatar-swatch-btn')[2].click();
                  // Test Shuffle -> Undo -> Reset -> Undo inside editor (still draft only)
                  document.getElementById('btn-editor-shuffle').click();
                  document.getElementById('btn-editor-undo').click();
                  document.getElementById('btn-editor-reset').click();
                  const previewAtReset = document.getElementById('avatar-editor-preview').innerHTML;
                  document.getElementById('btn-editor-undo').click();
                  // Press Escape to discard draft & close editor, verifying focus returned
                  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
                  const closedOnEscape = document.getElementById('avatar-editor-overlay').classList.contains('hidden');
                  const focusedAfterEscape = document.activeElement ? document.activeElement.id : '';
                  const storageAfterDiscard = JSON.parse(localStorage.getItem('wikirace_avatar'));

                  // Re-open, select wide eyes again, and click Save avatar -> persists
                  document.getElementById('btn-landing-avatar-edit').click();
                  document.querySelectorAll('#avatar-editor-tabs .avatar-tab')[1].click();
                  document.querySelectorAll('#avatar-editor-options .avatar-option-btn')[1].click();
                  document.getElementById('btn-editor-save').click();
                  const closedOnSave = document.getElementById('avatar-editor-overlay').classList.contains('hidden');
                  const savedAfter = JSON.parse(localStorage.getItem('wikirace_avatar'));
                  return {
                    origHead: orig.head,
                    origEyes: orig.eyes,
                    undoInitDisabled,
                    undoAfterEditDisabled,
                    previewChanged: previewBefore !== previewAfterEye,
                    previewAtResetChanged: previewAtReset !== previewAfterEye,
                    storageWhileDraftingEyes: storageWhileDrafting.eyes,
                    storageAfterDiscardEyes: storageAfterDiscard.eyes,
                    swatchCount,
                    activeTabText,
                    closedOnEscape,
                    focusedAfterEscape,
                    closedOnSave,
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
            assert partial_res["previewChanged"] is True
            assert partial_res["previewAtResetChanged"] is True
            assert partial_res["storageWhileDraftingEyes"] == partial_res["origEyes"]
            assert partial_res["storageAfterDiscardEyes"] == partial_res["origEyes"]
            assert partial_res["swatchCount"] >= 8
            assert partial_res["activeTabText"] == "Eyes"
            assert partial_res["closedOnEscape"] is True
            assert partial_res["focusedAfterEscape"] == "btn-landing-avatar-edit"
            assert partial_res["closedOnSave"] is True
            assert partial_res["savedHead"] == "oval"
            assert partial_res["savedHair"] == partial_res["defaultHair"]
            assert partial_res["savedEyes"] == "wide"
            assert partial_res["hasBogus"] is False

            # Responsive layout, single scroll container, >= 44px touch targets & short-screen checks
            async def _set_metrics(width: int, height: int, mobile: bool, req_id: int) -> None:
                await cdp.send(
                    json.dumps(
                        {
                            "id": req_id,
                            "method": "Emulation.setDeviceMetricsOverride",
                            "params": {
                                "width": width,
                                "height": height,
                                "deviceScaleFactor": 2 if mobile else 1,
                                "mobile": mobile,
                            },
                        }
                    )
                )
                while True:
                    raw = await asyncio.wait_for(cdp.recv(), timeout=5.0)
                    msg = json.loads(raw)
                    if msg.get("id") == req_id:
                        assert "error" not in msg, f"CDP metrics error: {msg}"
                        break

            async def _clear_metrics(req_id: int) -> None:
                await cdp.send(json.dumps({"id": req_id, "method": "Emulation.clearDeviceMetricsOverride"}))
                while True:
                    raw = await asyncio.wait_for(cdp.recv(), timeout=5.0)
                    msg = json.loads(raw)
                    if msg.get("id") == req_id:
                        break

            layout_probe_js = """
                (() => {
                  const boxEl = document.querySelector('.avatar-editor-box');
                  const leftEl = document.querySelector('.ae-left');
                  const rightEl = document.querySelector('.ae-right');
                  const box = boxEl.getBoundingClientRect();
                  const boxStyle = getComputedStyle(boxEl);
                  const leftStyle = getComputedStyle(leftEl);
                  const rightStyle = getComputedStyle(rightEl);
                  const closeRect = document.getElementById('btn-close-avatar-editor').getBoundingClientRect();
                  const titleRect = document.getElementById('avatar-editor-title').getBoundingClientRect();
                  const resetRect = document.getElementById('btn-editor-reset').getBoundingClientRect();
                  const previewEl = document.getElementById('avatar-editor-preview');
                  const previewRect = previewEl.getBoundingClientRect();
                  const previewStyle = getComputedStyle(previewEl);
                  const undoRect = document.getElementById('btn-editor-undo').getBoundingClientRect();
                  const shuffleRect = document.getElementById('btn-editor-shuffle').getBoundingClientRect();
                  const saveRect = document.getElementById('btn-editor-save').getBoundingClientRect();
                  const tabsEl = document.getElementById('avatar-editor-tabs');
                  const tabsRect = tabsEl.getBoundingClientRect();
                  const tabsStyle = getComputedStyle(tabsEl);
                  const swatchesEl = document.getElementById('avatar-editor-swatches');
                  const swatchesRect = swatchesEl.getBoundingClientRect();
                  const swatchesStyle = getComputedStyle(swatchesEl);
                  const optsEl = document.getElementById('avatar-editor-options');
                  const optsRect = optsEl.getBoundingClientRect();
                  const optsStyle = getComputedStyle(optsEl);
                  const tileBtns = Array.from(optsEl.querySelectorAll('.avatar-option-btn'));
                  const selectedTile = optsEl.querySelector('.avatar-option-btn[aria-selected="true"]');
                  const unselectedTile = optsEl.querySelector('.avatar-option-btn[aria-selected="false"]');
                  const selectedTileStyle = selectedTile ? getComputedStyle(selectedTile) : null;
                  const unselectedTileStyle = unselectedTile ? getComputedStyle(unselectedTile) : null;
                  const tabBtns = Array.from(tabsEl.querySelectorAll('.avatar-tab'));
                  const swatchBtns = Array.from(swatchesEl.querySelectorAll('.avatar-swatch-btn'));
                  const actionBtns = [
                    document.getElementById('btn-close-avatar-editor'),
                    document.getElementById('btn-editor-reset'),
                    document.getElementById('btn-editor-undo'),
                    document.getElementById('btn-editor-shuffle'),
                    document.getElementById('btn-editor-save'),
                  ];
                  const minTouchHeight = Math.min(
                    ...tileBtns.map((b) => b.getBoundingClientRect().height),
                    ...tabBtns.map((b) => b.getBoundingClientRect().height),
                    ...swatchBtns.map((b) => b.getBoundingClientRect().height),
                    ...actionBtns.map((b) => b.getBoundingClientRect().height),
                  );
                  const minTouchWidth = Math.min(
                    ...tileBtns.map((b) => b.getBoundingClientRect().width),
                    ...tabBtns.map((b) => b.getBoundingClientRect().width),
                    ...swatchBtns.map((b) => b.getBoundingClientRect().width),
                    ...actionBtns.map((b) => b.getBoundingClientRect().width),
                  );
                  const firstRowY = tileBtns[0] ? Math.round(tileBtns[0].getBoundingClientRect().top) : -1;
                  const firstRowCols = tileBtns.filter((b) => Math.abs(Math.round(b.getBoundingClientRect().top) - firstRowY) <= 2).length;
                  const allTilesHaveSvgAndLabel = tileBtns.every((b) => b.querySelector('svg.avatar-svg') && b.querySelector('span') && b.querySelector('span').textContent.trim().length > 0);
                  const tileSvgWidths = tileBtns.map((b) => b.querySelector('svg.avatar-svg').getBoundingClientRect().width);
                  const minTileSvgWidth = Math.min(...tileSvgWidths);
                  return {
                    vw: window.innerWidth,
                    vh: window.innerHeight,
                    boxWidth: box.width,
                    boxHeight: box.height,
                    boxBg: boxStyle.backgroundColor,
                    boxRadius: parseFloat(boxStyle.borderTopLeftRadius) || 0,
                    boxScrollHeight: boxEl.scrollHeight,
                    boxClientHeight: boxEl.clientHeight,
                    leftBg: leftStyle.backgroundColor,
                    leftWidth: leftEl.getBoundingClientRect().width,
                    leftBorderRightWidth: parseFloat(leftStyle.borderRightWidth) || 0,
                    rightBg: rightStyle.backgroundColor,
                    previewWrapperBg: previewStyle.backgroundColor,
                    previewCheckerCount: previewEl.querySelectorAll('[data-part="backdrop-checker"]').length,
                    selectedTileBg: selectedTileStyle ? selectedTileStyle.backgroundColor : '',
                    selectedTileBorderColor: selectedTileStyle ? selectedTileStyle.borderTopColor : '',
                    unselectedTileBg: unselectedTileStyle ? unselectedTileStyle.backgroundColor : '',
                    closeTop: closeRect.top,
                    closeLeft: closeRect.left,
                    titleTop: titleRect.top,
                    resetTop: resetRect.top,
                    previewTop: previewRect.top,
                    previewLeft: previewRect.left,
                    previewWidth: previewRect.width,
                    undoLeft: undoRect.left,
                    undoTop: undoRect.top,
                    shuffleLeft: shuffleRect.left,
                    saveTop: saveRect.top,
                    saveBottom: saveRect.bottom,
                    saveLeft: saveRect.left,
                    tabsScrollWidth: tabsEl.scrollWidth,
                    tabsClientWidth: tabsEl.clientWidth,
                    tabsScrollbarWidth: tabsStyle.scrollbarWidth,
                    tabsHeight: tabsRect.height,
                    tabsTop: tabsRect.top,
                    swatchesScrollWidth: swatchesEl.scrollWidth,
                    swatchesClientWidth: swatchesEl.clientWidth,
                    swatchesScrollbarWidth: swatchesStyle.scrollbarWidth,
                    swatchesHeight: swatchesRect.height,
                    swatchesTop: swatchesRect.top,
                    optsTop: optsRect.top,
                    optsLeft: optsRect.left,
                    optsScrollHeight: optsEl.scrollHeight,
                    optsClientHeight: optsEl.clientHeight,
                    optsScrollbarWidth: optsStyle.scrollbarWidth,
                    minTouchHeight,
                    minTouchWidth,
                    firstRowCols,
                    allTilesHaveSvgAndLabel,
                    minTileSvgWidth,
                  };
                })()
            """

            await _set_metrics(1280, 800, False, 50)
            await _cdp_eval(
                cdp,
                """
                (() => {
                  document.getElementById('btn-landing-avatar-edit').click();
                  // Select Backdrop tab and pick 'transparent' first to verify panel stays opaque & checkerboard is circle-only
                  const bgTab = Array.from(document.querySelectorAll('#avatar-editor-tabs .avatar-tab'))
                    .find((t) => t.dataset.categoryKey === 'bg_color');
                  bgTab.click();
                  const transparentTile = document.querySelector('#avatar-editor-options .avatar-option-btn[data-option-id="transparent"]');
                  transparentTile.click();
                  return true;
                })()
                """,
                msg_id=51,
            )
            backdrop_transparent_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const bgTiles = Array.from(document.querySelectorAll('#avatar-editor-options .avatar-option-btn'));
                  const transTile = document.querySelector('#avatar-editor-options .avatar-option-btn[data-option-id="transparent"]');
                  const starsTile = document.querySelector('#avatar-editor-options .avatar-option-btn[data-option-id="doodle_stars"]');
                  const directOutsideSvg = window.WikiRaceAvatar.renderAvatarSvg({ bg_color: 'transparent' }, 64);
                  return {
                    transTileCheckers: transTile.querySelectorAll('[data-part="backdrop-checker"]').length,
                    starsTileDoodles: starsTile.querySelectorAll('[data-part="backdrop-doodle"]').length,
                    previewCheckers: document.querySelectorAll('#avatar-editor-preview [data-part="backdrop-checker"]').length,
                    outsideSvgCheckers: directOutsideSvg.querySelectorAll('[data-part="backdrop-checker"]').length,
                  };
                })()
                """,
                msg_id=510,
            )
            assert backdrop_transparent_res["transTileCheckers"] == 100
            assert backdrop_transparent_res["starsTileDoodles"] > 0
            assert backdrop_transparent_res["previewCheckers"] == 100
            assert backdrop_transparent_res["outsideSvgCheckers"] == 0

            # Switch to Hair tab while draft.bg_color is STILL 'transparent':
            # panel/left/tiles must stay opaque, and Hair tiles must use neutral '#e2e8f0' circle fill (NOT transparent!)
            await _cdp_eval(
                cdp,
                """
                (() => {
                  const hairTab = Array.from(document.querySelectorAll('#avatar-editor-tabs .avatar-tab'))
                    .find((t) => t.dataset.categoryKey === 'hair');
                  hairTab.click();
                  return true;
                })()
                """,
                msg_id=511,
            )
            hair_tile_backdrops = await _cdp_eval(
                cdp,
                """
                Array.from(document.querySelectorAll('#avatar-editor-options .avatar-option-btn svg.avatar-svg')).map((svg) => {
                  const bd = svg.querySelector('[data-part="backdrop"]');
                  return bd ? bd.getAttribute('fill') : null;
                })
                """,
                msg_id=512,
            )
            assert len(hair_tile_backdrops) >= 30
            assert all(fill == "#e2e8f0" for fill in hair_tile_backdrops)

            desktop_layout = await _cdp_eval(cdp, layout_probe_js, msg_id=52)
            assert desktop_layout["boxBg"] == "rgb(244, 246, 250)"
            assert desktop_layout["leftBg"] == "rgb(255, 255, 255)"
            assert desktop_layout["rightBg"] == "rgb(244, 246, 250)"
            assert desktop_layout["previewWrapperBg"] == "rgb(248, 250, 252)"
            assert desktop_layout["previewCheckerCount"] == 100
            assert desktop_layout["selectedTileBg"] == "rgb(255, 255, 255)"
            assert desktop_layout["selectedTileBorderColor"] == "rgb(37, 99, 235)"
            assert desktop_layout["unselectedTileBg"] == "rgb(238, 242, 246)"
            assert desktop_layout["boxRadius"] >= 14
            assert desktop_layout["leftWidth"] == 360
            assert desktop_layout["leftBorderRightWidth"] >= 1
            assert desktop_layout["boxWidth"] == 1100
            assert desktop_layout["boxHeight"] == 720
            assert desktop_layout["tabsScrollWidth"] <= desktop_layout["tabsClientWidth"]
            assert desktop_layout["tabsHeight"] > 50
            assert desktop_layout["swatchesScrollWidth"] <= desktop_layout["swatchesClientWidth"]
            assert desktop_layout["closeLeft"] > desktop_layout["tabsTop"] * 0 + desktop_layout["leftWidth"]
            assert abs(desktop_layout["closeTop"] - desktop_layout["tabsTop"]) <= 4
            assert desktop_layout["saveLeft"] < desktop_layout["optsLeft"]
            assert desktop_layout["closeLeft"] >= desktop_layout["optsLeft"]
            assert desktop_layout["optsScrollHeight"] > desktop_layout["optsClientHeight"]
            assert desktop_layout["optsScrollbarWidth"] == "thin"
            assert desktop_layout["boxScrollHeight"] <= desktop_layout["boxClientHeight"]
            assert desktop_layout["saveBottom"] <= desktop_layout["vh"]
            assert desktop_layout["minTileSvgWidth"] >= 76
            assert desktop_layout["minTouchHeight"] >= 43.5
            assert desktop_layout["minTouchWidth"] >= 43.5
            assert desktop_layout["allTilesHaveSvgAndLabel"] is True

            await _set_metrics(390, 844, True, 53)
            phone_layout = await _cdp_eval(cdp, layout_probe_js, msg_id=54)
            assert phone_layout["boxWidth"] >= 388
            assert phone_layout["boxHeight"] >= 840
            assert phone_layout["boxBg"] == "rgb(244, 246, 250)"
            assert abs(phone_layout["closeTop"] - phone_layout["resetTop"]) <= 12
            assert phone_layout["undoLeft"] > phone_layout["previewLeft"]
            assert phone_layout["tabsScrollWidth"] > phone_layout["tabsClientWidth"]
            assert phone_layout["swatchesScrollWidth"] > phone_layout["swatchesClientWidth"]
            assert phone_layout["tabsScrollbarWidth"] == "none"
            assert phone_layout["swatchesScrollbarWidth"] == "none"
            assert phone_layout["firstRowCols"] == 3
            assert phone_layout["optsScrollHeight"] > phone_layout["optsClientHeight"]
            assert phone_layout["saveBottom"] <= phone_layout["vh"]
            assert phone_layout["minTileSvgWidth"] >= 72
            assert phone_layout["minTouchHeight"] >= 43.5
            assert phone_layout["minTouchWidth"] >= 43.5
            assert phone_layout["allTilesHaveSvgAndLabel"] is True

            await _set_metrics(390, 620, True, 55)
            short_phone_layout = await _cdp_eval(cdp, layout_probe_js, msg_id=56)
            assert short_phone_layout["saveBottom"] <= short_phone_layout["vh"]
            assert short_phone_layout["optsScrollHeight"] > short_phone_layout["optsClientHeight"]

            await _cdp_eval(
                cdp,
                "(() => { document.getElementById('btn-close-avatar-editor').click(); return true; })()",
                msg_id=57,
            )
            await _clear_metrics(58)

            # Landing page: desktop two-halves layout, phone stacked layout + invite link, and random/Shuffle contrast rules
            landing_probe_js = """
                (() => {
                  const landingEl = document.getElementById('view-landing');
                  const heroEl = document.querySelector('.landing-hero');
                  const cardEl = document.querySelector('.landing-card');
                  const heroRect = heroEl.getBoundingClientRect();
                  const cardRect = cardEl.getBoundingClientRect();
                  const avatarBtn = document.getElementById('landing-avatar-preview-btn');
                  const avatarSvg = avatarBtn.querySelector('svg.avatar-svg');
                  const avatarRect = avatarSvg.getBoundingClientRect();
                  const shuffleBtn = document.getElementById('btn-landing-shuffle');
                  const editBtn = document.getElementById('btn-landing-avatar-edit');
                  const userInput = document.getElementById('input-username');
                  const createBtn = document.getElementById('btn-create-room');
                  const codeInput = document.getElementById('input-room-code');
                  const joinBtn = document.getElementById('btn-join-room');
                  const controls = [avatarBtn, shuffleBtn, editBtn, userInput, createBtn, codeInput, joinBtn];
                  const minTouchHeight = Math.min(...controls.map((el) => el.getBoundingClientRect().height));
                  const minTouchWidth = Math.min(...controls.map((el) => el.getBoundingClientRect().width));
                  return {
                    vw: window.innerWidth,
                    vh: window.innerHeight,
                    scrollWidth: document.documentElement.scrollWidth,
                    landingBg: getComputedStyle(landingEl).backgroundColor,
                    cardBg: getComputedStyle(cardEl).backgroundColor,
                    heroText: heroEl.innerText,
                    heroTop: heroRect.top,
                    heroBottom: heroRect.bottom,
                    heroLeft: heroRect.left,
                    heroRight: heroRect.right,
                    heroHeight: heroRect.height,
                    cardTop: cardRect.top,
                    cardBottom: cardRect.bottom,
                    cardLeft: cardRect.left,
                    cardRight: cardRect.right,
                    avatarWidth: avatarRect.width,
                    avatarHeight: avatarRect.height,
                    shuffleText: shuffleBtn.textContent.trim(),
                    editText: editBtn.textContent.trim(),
                    joinBottom: joinBtn.getBoundingClientRect().bottom,
                    hasUserLabel: Boolean(document.querySelector('label[for="input-username"]')),
                    hasCodeLabel: Boolean(document.querySelector('label[for="input-room-code"]')),
                    minTouchHeight,
                    minTouchWidth,
                    prefilledCode: codeInput.value,
                  };
                })()
            """

            await _set_metrics(1280, 800, False, 59)
            landing_desktop = await _cdp_eval(cdp, landing_probe_js, msg_id=60)
            assert landing_desktop["landingBg"] == "rgb(238, 242, 250)"
            assert landing_desktop["cardBg"] == "rgb(255, 255, 255)"
            assert landing_desktop["heroRight"] <= landing_desktop["cardLeft"]
            assert "WikiRace" in landing_desktop["heroText"]
            assert "Banana" in landing_desktop["heroText"] and "Moon" in landing_desktop["heroText"]
            assert "Up to 8 players · No account needed" in landing_desktop["heroText"]
            assert 128 <= landing_desktop["avatarWidth"] <= 136
            assert landing_desktop["shuffleText"] == "Shuffle"
            assert landing_desktop["editText"] == "Customize"
            assert landing_desktop["hasUserLabel"] is True
            assert landing_desktop["hasCodeLabel"] is True
            assert landing_desktop["minTouchHeight"] >= 43.5
            assert landing_desktop["minTouchWidth"] >= 43.5
            assert landing_desktop["scrollWidth"] <= landing_desktop["vw"]

            # Mockup home metrics: 64px heading, 24px desktop card radius, #2454D6 primary CTA & Moon pill
            home_mockup_desktop = await _cdp_eval(
                cdp,
                """
                (() => {
                  const h1 = document.querySelector('.landing-hero-title');
                  const card = document.querySelector('.landing-card');
                  const endPill = document.querySelector('.landing-example-end');
                  const createBtn = document.getElementById('btn-create-room');
                  return {
                    h1FontSize: parseFloat(getComputedStyle(h1).fontSize),
                    cardRadius: parseFloat(getComputedStyle(card).borderTopLeftRadius),
                    endPillBg: getComputedStyle(endPill).backgroundColor,
                    createBg: getComputedStyle(createBtn).backgroundColor,
                    createHeight: createBtn.getBoundingClientRect().height,
                  };
                })()
                """,
                msg_id=600,
            )
            assert home_mockup_desktop["h1FontSize"] == 64
            assert home_mockup_desktop["cardRadius"] == 24
            assert home_mockup_desktop["endPillBg"] == "rgb(36, 84, 214)"
            assert home_mockup_desktop["createBg"] == "rgb(36, 84, 214)"
            assert home_mockup_desktop["createHeight"] >= 52

            # Verify dark / white theme toggle on landing + persistence
            theme_landing_res = await _cdp_eval(
                cdp,
                """
                (() => {
                  const toggleBtn = document.getElementById('btn-theme-toggle');
                  const initTheme = document.documentElement.dataset.theme;
                  toggleBtn.click();
                  const darkTheme = document.documentElement.dataset.theme;
                  const darkLandingBg = getComputedStyle(document.getElementById('view-landing')).backgroundColor;
                  const darkCardBg = getComputedStyle(document.querySelector('.landing-card')).backgroundColor;
                  const darkStored = localStorage.getItem('wikirace_theme');
                  const darkBtnText = toggleBtn.textContent.trim();
                  const darkPressed = toggleBtn.getAttribute('aria-pressed');
                  const btnRect = toggleBtn.getBoundingClientRect();
                  return {
                    initTheme,
                    darkTheme,
                    darkLandingBg,
                    darkCardBg,
                    darkStored,
                    darkBtnText,
                    darkPressed,
                    btnHeight: btnRect.height,
                    btnWidth: btnRect.width,
                  };
                })()
                """,
                msg_id=601,
            )
            assert theme_landing_res["initTheme"] == "light"
            assert theme_landing_res["darkTheme"] == "dark"
            assert theme_landing_res["darkLandingBg"] == "rgb(11, 17, 32)"
            assert theme_landing_res["darkCardBg"] == "rgb(30, 41, 59)"
            assert theme_landing_res["darkStored"] == "dark"
            assert theme_landing_res["darkBtnText"] == "White theme"
            assert theme_landing_res["darkPressed"] == "true"
            assert theme_landing_res["btnHeight"] >= 43.5
            assert theme_landing_res["btnWidth"] >= 43.5

            # Navigate to invite link on phone viewport (390x844) -> keeps dark theme across reload, toggle back to white
            await _set_metrics(390, 844, True, 61)
            await cdp.send(
                json.dumps(
                    {
                        "id": 62,
                        "method": "Page.navigate",
                        "params": {"url": f"http://127.0.0.1:{server_port}/?room=INV123"},
                    }
                )
            )
            while True:
                raw = await asyncio.wait_for(cdp.recv(), timeout=5.0)
                msg = json.loads(raw)
                if msg.get("id") == 62:
                    break
            await _wait_ready(63)
            dark_persist_after_nav = await _cdp_eval(
                cdp,
                """
                (() => {
                  const persisted = document.documentElement.dataset.theme;
                  document.getElementById('btn-theme-toggle').click();
                  const reverted = document.documentElement.dataset.theme;
                  const stored = localStorage.getItem('wikirace_theme');
                  return { persisted, reverted, stored };
                })()
                """,
                msg_id=639,
            )
            assert dark_persist_after_nav == {"persisted": "dark", "reverted": "light", "stored": "light"}
            landing_phone = await _cdp_eval(cdp, landing_probe_js, msg_id=64)
            assert landing_phone["scrollWidth"] <= landing_phone["vw"]
            assert landing_phone["heroBottom"] <= landing_phone["cardTop"]
            assert landing_phone["heroHeight"] <= 180
            assert landing_phone["prefilledCode"] == "INV123"
            assert landing_phone["joinBottom"] <= landing_phone["vh"]
            assert landing_phone["minTouchHeight"] >= 43.5
            assert landing_phone["minTouchWidth"] >= 43.5
            assert 118 <= landing_phone["avatarWidth"] <= 122

            home_mockup_phone = await _cdp_eval(
                cdp,
                """
                (() => {
                  const h1 = document.querySelector('.landing-hero-title');
                  const card = document.querySelector('.landing-card');
                  const sh = document.getElementById('btn-landing-shuffle').getBoundingClientRect().width;
                  const cu = document.getElementById('btn-landing-avatar-edit').getBoundingClientRect().width;
                  return {
                    h1FontSize: parseFloat(getComputedStyle(h1).fontSize),
                    cardRadius: parseFloat(getComputedStyle(card).borderTopLeftRadius),
                    btnWidthDiff: Math.abs(sh - cu),
                  };
                })()
                """,
                msg_id=641,
            )
            assert home_mockup_phone["h1FontSize"] == 34
            assert home_mockup_phone["cardRadius"] == 16
            assert home_mockup_phone["btnWidthDiff"] <= 2

            # Verify 320px narrow mobile renders with zero sideways overflow
            await _set_metrics(320, 568, True, 642)
            narrow_overflow = await _cdp_eval(
                cdp,
                "(() => ({ sw: document.documentElement.scrollWidth, vw: window.innerWidth }))()",
                msg_id=643,
            )
            assert narrow_overflow["sw"] <= narrow_overflow["vw"]

            await _clear_metrics(66)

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
                  const lobbyAvatars = Array.from(document.querySelectorAll('#lobby-players-list svg.avatar-svg'));
                  const editBtn = document.getElementById('btn-lobby-avatar-edit');
                  const aliceRow = editBtn ? editBtn.closest('.player-item') : null;
                  const placeholders = document.querySelectorAll('#lobby-players-list .player-placeholder').length;
                  return {
                    roomCode,
                    wsUrl: wsEntry.url,
                    firstMsg: wsEntry.sent[0] || null,
                    lobbyAvatarCount: lobbyAvatars.length,
                    lobbyAvatarWidths: lobbyAvatars.map((s) => Number(s.getAttribute('width'))),
                    removedLobbyPreview: document.getElementById('lobby-self-avatar-preview') === null,
                    removedLobbyShuffle: document.getElementById('btn-lobby-shuffle') === null,
                    editInOwnRow: Boolean(aliceRow && aliceRow.querySelector('.player-name')?.textContent === 'Alice'),
                    placeholders,
                    copyBtnText: document.getElementById('btn-copy-invite').textContent.trim(),
                    leaveBtnText: document.getElementById('btn-leave-room').textContent.trim(),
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
            assert lobby_res["lobbyAvatarWidths"] == [56]
            assert lobby_res["removedLobbyPreview"] is True
            assert lobby_res["removedLobbyShuffle"] is True
            assert lobby_res["editInOwnRow"] is True
            assert lobby_res["placeholders"] == 2
            assert lobby_res["copyBtnText"] == "Copy invite link"
            assert lobby_res["leaveBtnText"] == "Leave"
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
                      // Draft shuffle inside modal must NOT send avatar_updated until Save
                      document.getElementById('btn-editor-shuffle').click();
                      return true;
                    })()
                    """,
                    msg_id=12,
                )
                premature_update = None
                try:
                    raw_early = await asyncio.wait_for(bob_ws.recv(), timeout=0.25)
                    msg_early = json.loads(raw_early)
                    if msg_early.get("type") == "avatar_updated":
                        premature_update = msg_early
                except asyncio.TimeoutError:
                    pass
                assert premature_update is None

                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.getElementById('btn-editor-save').click();
                      return true;
                    })()
                    """,
                    msg_id=120,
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

                # Polish checks before articles are chosen:
                # - "Switch to Random" styled as btn-secondary
                # - No "Manual" badge, "Not selected" hidden for host in manual mode
                # - Disabled Start race hint shows missing start/target, missing target, and same-article reasons
                polish_init_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const swStart = document.querySelector('.seg-btn[data-slot="start"][data-mode="random"]');
                      const swEnd = document.querySelector('.seg-btn[data-slot="end"][data-mode="random"]');
                      const swStyle = getComputedStyle(swStart);
                      return {
                        switchStartSecondary: swStart.classList.contains('btn-secondary'),
                        switchEndSecondary: swEnd.classList.contains('btn-secondary'),
                        switchStartBg: swStyle.backgroundColor,
                        switchStartBorderWidth: parseFloat(swStyle.borderTopWidth) || 0,
                        startBadgeHidden: document.getElementById('badge-start-mode').classList.contains('hidden'),
                        endBadgeHidden: document.getElementById('badge-end-mode').classList.contains('hidden'),
                        startSelectedHidden: document.getElementById('selected-start-title').classList.contains('hidden'),
                        endSelectedHidden: document.getElementById('selected-end-title').classList.contains('hidden'),
                        startDisabled: document.getElementById('btn-start-game').disabled,
                        startHint: document.getElementById('start-game-hint').textContent,
                      };
                    })()
                    """,
                    msg_id=141,
                )
                assert polish_init_res["switchStartSecondary"] is True
                assert polish_init_res["switchEndSecondary"] is True
                assert polish_init_res["switchStartBg"] == "rgb(255, 255, 255)"
                assert polish_init_res["switchStartBorderWidth"] >= 1
                assert polish_init_res["startBadgeHidden"] is True
                assert polish_init_res["endBadgeHidden"] is True
                assert polish_init_res["startSelectedHidden"] is True
                assert polish_init_res["endSelectedHidden"] is True
                assert polish_init_res["startDisabled"] is True
                assert "start" in polish_init_res["startHint"].lower()
                assert "target" in polish_init_res["startHint"].lower()

                # Pick Random Start ('Alpha') -> missing target hint; then Manual Target 'Alpha' -> same-article hint; then Random Target ('Gamma') -> enabled & hint hidden
                await _set_metrics(1280, 800, False, 70)
                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.querySelector('.seg-btn[data-slot="start"][data-mode="random"]').click();
                      return true;
                    })()
                    """,
                    msg_id=15,
                )
                await asyncio.sleep(0.25)
                missing_target_res = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      startBadgeHidden: document.getElementById('badge-start-mode').classList.contains('hidden'),
                      startBadgeText: document.getElementById('badge-start-mode').textContent,
                      startDisabled: document.getElementById('btn-start-game').disabled,
                      startHint: document.getElementById('start-game-hint').textContent,
                      searchInput: (() => {
                        const inp = document.getElementById('search-end');
                        inp.value = 'Alp';
                        inp.dispatchEvent(new Event('input', { bubbles: true }));
                        return true;
                      })(),
                    }))()
                    """,
                    msg_id=151,
                )
                assert missing_target_res["startBadgeHidden"] is False
                assert missing_target_res["startBadgeText"] == "Random"
                assert missing_target_res["startDisabled"] is True
                assert "target" in missing_target_res["startHint"].lower()

                await asyncio.sleep(0.45)
                same_article_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const firstOpt = document.querySelector('#suggestions-end .suggestion-opt-btn');
                      firstOpt.click();
                      return true;
                    })()
                    """,
                    msg_id=152,
                )
                assert same_article_res is True
                await asyncio.sleep(0.25)
                same_hint_res = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      startDisabled: document.getElementById('btn-start-game').disabled,
                      startHint: document.getElementById('start-game-hint').textContent,
                    }))()
                    """,
                    msg_id=153,
                )
                assert same_hint_res["startDisabled"] is True
                assert "different" in same_hint_res["startHint"].lower()

                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.querySelector('.seg-btn[data-slot="end"][data-mode="random"]').click();
                      return true;
                    })()
                    """,
                    msg_id=154,
                )
                await asyncio.sleep(0.35)
                ready_hint_res = await _cdp_eval(
                    cdp,
                    """
                    (() => ({
                      startDisabled: document.getElementById('btn-start-game').disabled,
                      startHintHidden: document.getElementById('start-game-hint').classList.contains('hidden'),
                    }))()
                    """,
                    msg_id=155,
                )
                assert ready_hint_res == {"startDisabled": False, "startHintHidden": True}
                host_layout_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const startCard = document.querySelector('.article-card[data-slot="start"]');
                      const endCard = document.querySelector('.article-card[data-slot="end"]');
                      const startRect = startCard.getBoundingClientRect();
                      const endRect = endCard.getBoundingClientRect();
                      const summaryCard = document.getElementById('lobby-target-summary');
                      const extractEl = document.getElementById('lobby-target-extract');
                      const expandBtn = document.getElementById('btn-lobby-target-expand');
                      const thumbEl = document.getElementById('lobby-target-thumb');
                      const collapsedHeight = extractEl.getBoundingClientRect().height;
                      expandBtn.click();
                      const expandedHeight = extractEl.getBoundingClientRect().height;
                      const expandedState = expandBtn.getAttribute('aria-expanded');
                      expandBtn.click();
                      const btns = [
                        document.getElementById('btn-copy-invite'),
                        document.getElementById('btn-leave-room'),
                        document.getElementById('btn-lobby-avatar-edit'),
                        document.getElementById('btn-reroll-start'),
                        document.getElementById('btn-reroll-end'),
                        document.getElementById('btn-start-game'),
                        expandBtn,
                      ];
                      return {
                        sideBySide: startRect.right <= endRect.left,
                        summaryInsideEndCard: endCard.contains(summaryCard),
                        thumbHiddenWhenMissing: thumbEl.classList.contains('hidden'),
                        collapsedHeight,
                        expandedHeight,
                        expandedState,
                        rerollStartVisible: !document.getElementById('random-picker-start').classList.contains('hidden'),
                        scrollWidth: document.documentElement.scrollWidth,
                        vw: window.innerWidth,
                        minTouchH: Math.min(...btns.map((b) => b.getBoundingClientRect().height)),
                      };
                    })()
                    """,
                    msg_id=71,
                )
                assert host_layout_res["sideBySide"] is True
                assert host_layout_res["summaryInsideEndCard"] is True
                assert host_layout_res["thumbHiddenWhenMissing"] is True
                assert host_layout_res["expandedHeight"] > host_layout_res["collapsedHeight"]
                assert host_layout_res["expandedState"] == "true"
                assert host_layout_res["rerollStartVisible"] is True
                assert host_layout_res["scrollWidth"] <= host_layout_res["vw"]
                assert host_layout_res["minTouchH"] >= 43.5

                # Verify mockup lobby styling on 1280px desktop: #EEF2FA background, 300px players card, blue Copy invite link CTA & Start race CTA
                lobby_mockup_desktop = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const lobbyBg = getComputedStyle(document.getElementById('view-lobby')).backgroundColor;
                      const playersRect = document.querySelector('.lobby-players-card').getBoundingClientRect();
                      const inviteBg = getComputedStyle(document.getElementById('btn-copy-invite')).backgroundColor;
                      const startBg = getComputedStyle(document.getElementById('btn-start-game')).backgroundColor;
                      const startH = document.getElementById('btn-start-game').getBoundingClientRect().height;
                      return { lobbyBg, playersWidth: playersRect.width, inviteBg, startBg, startH };
                    })()
                    """,
                    msg_id=715,
                )
                assert lobby_mockup_desktop["lobbyBg"] == "rgb(238, 242, 250)"
                assert 295 <= lobby_mockup_desktop["playersWidth"] <= 305
                assert lobby_mockup_desktop["inviteBg"] == "rgb(36, 84, 214)"
                assert lobby_mockup_desktop["startBg"] == "rgb(36, 84, 214)"
                assert lobby_mockup_desktop["startH"] >= 56

                await _set_metrics(390, 844, True, 72)
                host_phone_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const playersCard = document.querySelector('.lobby-players-card').getBoundingClientRect();
                      const setupCard = document.querySelector('.lobby-setup-card').getBoundingClientRect();
                      const startRect = document.querySelector('.article-card[data-slot="start"]').getBoundingClientRect();
                      const endRect = document.querySelector('.article-card[data-slot="end"]').getBoundingClientRect();
                      return {
                        scrollWidth: document.documentElement.scrollWidth,
                        vw: window.innerWidth,
                        cardsStacked: playersCard.bottom <= setupCard.top,
                        slotsStacked: startRect.bottom <= endRect.top,
                      };
                    })()
                    """,
                    msg_id=73,
                )
                assert host_phone_res["scrollWidth"] <= host_phone_res["vw"]
                assert host_phone_res["cardsStacked"] is True
                assert host_phone_res["slotsStacked"] is True

                await _set_metrics(320, 568, True, 731)
                lobby_narrow_res = await _cdp_eval(
                    cdp,
                    "(() => ({ sw: document.documentElement.scrollWidth, vw: window.innerWidth }))()",
                    msg_id=732,
                )
                assert lobby_narrow_res["sw"] <= lobby_narrow_res["vw"]
                await _clear_metrics(74)

                await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      document.getElementById('btn-lobby-avatar-edit').click();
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
                      editDisabled: document.getElementById('btn-lobby-avatar-edit').disabled,
                      editorHidden: document.getElementById('avatar-editor-overlay').classList.contains('hidden'),
                    }))()
                    """,
                    msg_id=17,
                )
                assert countdown_lock == {"editDisabled": True, "editorHidden": True}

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
                      selfText: document.querySelector('#race-players-list .is-self .player-name')?.textContent || '',
                    }))()
                    """,
                    msg_id=171,
                )
                assert race_avatars == {"count": 2, "widths": [40, 40], "selfText": "Alice (you)"}

                # Verify desktop (1280px) Race 3-area layout and phone (390px / 320px) drawers + zero overflow
                async def _race_set_metrics(width: int, height: int, mobile: bool, req_id: int) -> None:
                    await cdp.send(
                        json.dumps(
                            {
                                "id": req_id,
                                "method": "Emulation.setDeviceMetricsOverride",
                                "params": {
                                    "width": width,
                                    "height": height,
                                    "deviceScaleFactor": 2 if mobile else 1,
                                    "mobile": mobile,
                                },
                            }
                        )
                    )
                    while True:
                        raw = await asyncio.wait_for(cdp.recv(), timeout=5.0)
                        msg = json.loads(raw)
                        if msg.get("id") == req_id:
                            assert "error" not in msg, f"CDP metrics error: {msg}"
                            break

                async def _race_clear_metrics(req_id: int) -> None:
                    await cdp.send(
                        json.dumps({"id": req_id, "method": "Emulation.clearDeviceMetricsOverride"})
                    )
                    while True:
                        raw = await asyncio.wait_for(cdp.recv(), timeout=5.0)
                        msg = json.loads(raw)
                        if msg.get("id") == req_id:
                            break

                await _race_set_metrics(1280, 800, False, 1711)
                race_desktop = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const header = document.getElementById('race-header');
                      const article = document.getElementById('article-pane');
                      const sidebar = document.getElementById('race-sidebar');
                      const mobileBar = document.getElementById('race-mobile-bar');
                      const aRect = article.getBoundingClientRect();
                      const sRect = sidebar.getBoundingClientRect();
                      return {
                        noHorizOverflow: document.documentElement.scrollWidth <= window.innerWidth,
                        headerBg: getComputedStyle(header).backgroundColor,
                        sidebarVisible: getComputedStyle(sidebar).display !== 'none',
                        sidebarRightOfArticle: sRect.left >= aRect.right - 1,
                        mobileBarHidden: getComputedStyle(mobileBar).display === 'none',
                        leaveVisible: getComputedStyle(document.getElementById('btn-leave-game')).display !== 'none',
                        pathInsideSidebar: sidebar.contains(document.getElementById('race-path-trail')),
                        playersInsideSidebar: sidebar.contains(document.getElementById('race-players-list')),
                      };
                    })()
                    """,
                    msg_id=1712,
                )
                assert race_desktop["noHorizOverflow"] is True
                assert race_desktop["sidebarVisible"] is True
                assert race_desktop["sidebarRightOfArticle"] is True
                assert race_desktop["mobileBarHidden"] is True
                assert race_desktop["leaveVisible"] is True
                assert race_desktop["pathInsideSidebar"] is True
                assert race_desktop["playersInsideSidebar"] is True

                await _race_set_metrics(390, 844, True, 1713)
                race_phone = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const mobileBar = document.getElementById('race-mobile-bar');
                      const racersBtn = document.getElementById('btn-racers-drawer');
                      const backMob = document.getElementById('btn-back-article-mobile');
                      const sidebar = document.getElementById('race-sidebar');
                      const closedDisplay = getComputedStyle(sidebar).display;
                      racersBtn.click();
                      const opened = sidebar.classList.contains('drawer-open');
                      const openDisplay = getComputedStyle(sidebar).display;
                      const leaveMob = document.getElementById('btn-leave-game-mobile');
                      const leaveMobHeight = leaveMob.getBoundingClientRect().height;
                      const pathVisibleInDrawer = sidebar.contains(document.getElementById('race-path-trail')) && getComputedStyle(document.getElementById('race-path-trail')).display !== 'none';
                      document.getElementById('btn-close-racers-drawer').click();
                      const closedAfterClick = !sidebar.classList.contains('drawer-open');
                      return {
                        noHorizOverflow: document.documentElement.scrollWidth <= window.innerWidth,
                        mobileBarVisible: getComputedStyle(mobileBar).display === 'flex',
                        backMobHeight: backMob.getBoundingClientRect().height,
                        racersBtnText: racersBtn.textContent.replace(/\\s+/g, ' ').trim(),
                        closedDisplay,
                        opened,
                        openDisplay,
                        leaveMobHeight,
                        pathVisibleInDrawer,
                        closedAfterClick,
                      };
                    })()
                    """,
                    msg_id=1714,
                )
                assert race_phone["noHorizOverflow"] is True
                assert race_phone["mobileBarVisible"] is True
                assert race_phone["backMobHeight"] >= 44
                assert race_phone["racersBtnText"] == "Racers 2"
                assert race_phone["closedDisplay"] == "none"
                assert race_phone["opened"] is True
                assert race_phone["openDisplay"] == "flex"
                assert race_phone["leaveMobHeight"] >= 44
                assert race_phone["pathVisibleInDrawer"] is True
                assert race_phone["closedAfterClick"] is True

                await _race_set_metrics(320, 568, True, 1716)
                race_320 = await _cdp_eval(
                    cdp,
                    "(() => ({ noHorizOverflow: document.documentElement.scrollWidth <= window.innerWidth }))()",
                    msg_id=1717,
                )
                assert race_320["noHorizOverflow"] is True
                await _race_clear_metrics(1718)

                # Verify mid-race dark theme toggle updates both outer shell and #article-frame contentDocument
                race_theme_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const raceToggle = document.querySelector('#view-game .theme-toggle-btn');
                      const frame = document.getElementById('article-frame');
                      raceToggle.click();
                      const doc = frame.contentDocument;
                      const iframeDarkTheme = doc.documentElement.dataset.theme;
                      const iframeDarkBg = getComputedStyle(doc.body).backgroundColor;
                      const paneDarkBg = getComputedStyle(document.getElementById('article-pane')).backgroundColor;
                      raceToggle.click();
                      const iframeLightTheme = doc.documentElement.dataset.theme;
                      return { iframeDarkTheme, iframeDarkBg, paneDarkBg, iframeLightTheme };
                    })()
                    """,
                    msg_id=1715,
                )
                assert race_theme_res == {
                    "iframeDarkTheme": "dark",
                    "iframeDarkBg": "rgb(22, 32, 50)",
                    "paneDarkBg": "rgb(30, 41, 59)",
                    "iframeLightTheme": "light",
                }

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
                      editDisabled: document.getElementById('btn-lobby-avatar-edit').disabled,
                    }))()
                    """,
                    msg_id=19,
                )
                assert unlocked_after_play_again == {"editDisabled": False}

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

            # Verify Non-Host Lobby view + full room (8 players -> 0 Waiting placeholders)
            await _cdp_eval(
                cdp,
                "(() => { document.getElementById('btn-leave-room').click(); return true; })()",
                msg_id=75,
            )
            await asyncio.sleep(0.2)
            created_room = httpx.post(f"http://127.0.0.1:{server_port}/api/rooms", timeout=2.0).json()["code"]
            host_bob_url = f"ws://127.0.0.1:{server_port}/ws/{created_room}?username=BobHost"
            async with websockets.connect(host_bob_url) as host_ws:
                await host_ws.recv()
                await host_ws.send(json.dumps({"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"}))
                await host_ws.send(json.dumps({"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"}))
                await host_ws.send(json.dumps({"type": "set_tab_rule", "enabled": True}))
                while True:
                    m = json.loads(await asyncio.wait_for(host_ws.recv(), timeout=3.0))
                    if m.get("type") == "config_updated" and m.get("disqualify_on_tab_switch") and m.get("end"):
                        break

                await _cdp_eval(
                    cdp,
                    f"""
                    (() => {{
                      document.getElementById('input-username').value = 'AliceGuest';
                      document.getElementById('input-room-code').value = '{created_room}';
                      document.getElementById('btn-join-room').click();
                      return true;
                    }})()
                    """,
                    msg_id=76,
                )
                await asyncio.sleep(0.5)
                nonhost_res = await _cdp_eval(
                    cdp,
                    """
                    (() => {
                      const endCard = document.querySelector('.article-card[data-slot="end"]');
                      const summaryCard = document.getElementById('lobby-target-summary');
                      const roConfig = document.getElementById('lobby-readonly-config');
                      const hostConfig = document.getElementById('lobby-host-config');
                      const hostCtrlStart = document.getElementById('host-controls-start');
                      const hostCtrlEnd = document.getElementById('host-controls-end');
                      const editBtn = document.getElementById('btn-lobby-avatar-edit');
                      const ownRow = editBtn ? editBtn.closest('.player-item') : null;
                      return {
                        roStart: document.getElementById('ro-start-title').textContent,
                        roEnd: document.getElementById('ro-end-title').textContent,
                        roTab: document.getElementById('ro-tab-rule').textContent,
                        waitingVisible: roConfig.textContent.includes('Waiting for the host to start'),
                        summaryVisible: !summaryCard.classList.contains('hidden') && endCard.contains(summaryCard),
                        expandReachable: !document.getElementById('btn-lobby-target-expand').classList.contains('hidden'),
                        hostControlsHidden: (
                          hostConfig.classList.contains('hidden') &&
                          hostCtrlStart.classList.contains('hidden') &&
                          hostCtrlEnd.classList.contains('hidden')
                        ),
                        editInOwnRow: Boolean(ownRow && ownRow.querySelector('.player-name')?.textContent === 'AliceGuest'),
                        placeholdersWith2Players: document.querySelectorAll('#lobby-players-list .player-placeholder').length,
                      };
                    })()
                    """,
                    msg_id=77,
                )
                assert nonhost_res["roStart"] == "Alpha"
                assert nonhost_res["roEnd"] == "Gamma"
                assert "No tab switching" in nonhost_res["roTab"]
                assert nonhost_res["waitingVisible"] is True
                assert nonhost_res["summaryVisible"] is True
                assert nonhost_res["expandReachable"] is True
                assert nonhost_res["hostControlsHidden"] is True
                assert nonhost_res["editInOwnRow"] is True
                assert nonhost_res["placeholdersWith2Players"] == 2

                # Fill room to 8 players -> verify 0 "Waiting for a friend" placeholders remain
                extra_sockets = []
                try:
                    for n in range(1, 7):
                        ws = await websockets.connect(f"ws://127.0.0.1:{server_port}/ws/{created_room}?username=Guest{n}")
                        extra_sockets.append(ws)
                        await ws.recv()
                    await asyncio.sleep(0.3)
                    full_room_res = await _cdp_eval(
                        cdp,
                        """
                        (() => ({
                          count: document.getElementById('lobby-player-count').textContent,
                          placeholders: document.querySelectorAll('#lobby-players-list .player-placeholder').length,
                        }))()
                        """,
                        msg_id=78,
                    )
                    assert full_room_res == {"count": "8", "placeholders": 0}
                finally:
                    for ws in extra_sockets:
                        await ws.close()
    finally:
        if browser_proc is not None:
            browser_proc.terminate()
            browser_proc.wait(timeout=5)
        server_proc.terminate()
        server_proc.wait(timeout=5)
        shutil.rmtree(user_data_dir, ignore_errors=True)
