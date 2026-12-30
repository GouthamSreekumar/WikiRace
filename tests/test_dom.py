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
        raw = await ws.recv()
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
