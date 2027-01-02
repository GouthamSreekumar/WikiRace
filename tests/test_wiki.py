"""Tests for Wikipedia normalization, link filtering, allowlist sanitization, and random validation."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from fastapi.testclient import TestClient

from app.main import create_app
from app.wiki import (
    ByteTTLLRUCache,
    CachedArticle,
    WikiClient,
    WikiError,
    extract_article_title_from_href,
    has_disallowed_namespace,
    normalize_title,
    normalize_wiki_map_url,
    sanitize_and_extract_html,
    sanitize_article_document,
)


def test_normalize_title_handles_fragments_underscores_encoding_and_case() -> None:
    assert normalize_title("albert_einstein") == "Albert einstein"
    assert normalize_title("Albert_Einstein#Early_life") == "Albert Einstein"
    assert normalize_title("Quantum%20mechanics#History") == "Quantum mechanics"
    assert normalize_title("  foo___bar__baz  ") == "Foo bar baz"
    assert normalize_title("") == ""
    assert normalize_title("#only_fragment") == ""


def test_link_validity_filtering_and_namespaces() -> None:
    # Valid main-namespace links (including legitimate colons in article titles)
    assert extract_article_title_from_href("./Physics") == ("Physics", None)
    assert extract_article_title_from_href("/wiki/Albert_Einstein#Awards") == ("Albert Einstein", None)
    assert extract_article_title_from_href("./2001:_A_Space_Odyssey") == ("2001: A Space Odyssey", None)
    assert extract_article_title_from_href("https://en.wikipedia.org/wiki/Moon") == ("Moon", None)

    # Disallowed namespaces
    for bad_href in (
        "./File:Example.jpg",
        "/wiki/Category:Physics",
        "./Special:Random",
        "./Help:Contents",
        "./Wikipedia:Manual_of_Style",
        "./Template:Infobox",
        "./Portal:Science",
        "./Talk:Physics",
        "./User_talk:Someone",
    ):
        title, reason = extract_article_title_from_href(bad_href)
        assert title is None
        assert reason == "invalid_namespace"

    assert has_disallowed_namespace("File:Foo.png") is True
    assert has_disallowed_namespace("Category:Cats") is True
    assert has_disallowed_namespace("2001: A Space Odyssey") is False

    # External, anchors, edit links, redlinks, and scripts
    assert extract_article_title_from_href("#section")[0] is None
    assert extract_article_title_from_href("https://example.com/wiki/Foo")[0] is None
    assert extract_article_title_from_href("javascript:alert(1)")[0] is None
    assert extract_article_title_from_href("./Foo?action=edit&redlink=1")[0] is None


def test_sanitize_allowlist_and_link_set_parity() -> None:
    raw_html = """
    <html>
      <head>
        <link rel="dc:isVersionOf" href="//en.wikipedia.org/wiki/Banana">
        <link rel="stylesheet" href="/w/load.php?lang=en&modules=mediawiki.skinning.content.parsoid&skin=vector">
        <link rel="stylesheet" href="https://evil.example/bad.css">
      </head>
      <body>
        <script>alert('xss')</script>
        <iframe src="https://evil.example"></iframe>
        <section>
          <p onclick="evil()" style="color:red; background: url(javascript:alert(1))">
            A <a href="./Fruit#Botany">fruit</a> and
            <a href="./Missing_Page" class="new">missing</a> and
            <a href="./File:Banana.jpg">image link</a> and
            <a href="https://example.com">external</a> and
            <a href="#cite_note-1">[1]</a>.
            <span class="mw-editsection"><a href="./Banana?action=edit">edit</a></span>
          </p>
          <img src="//upload.wikimedia.org/banana.jpg" srcset="//upload.wikimedia.org/banana2x.jpg 2x" onerror="evil()" alt="Banana" />
        </section>
        <section>
          <h2 id="References">References</h2>
          <ol class="references">
            <li id="cite_note-1"><a href="./Reference_Article">RefLink</a></li>
          </ol>
        </section>
      </body>
    </html>
    """
    canonical, sanitized, links, stylesheets = sanitize_article_document(
        raw_html, fallback_title="Banana"
    )

    assert canonical == "Banana"
    assert stylesheets == (
        "https://en.wikipedia.org/w/load.php?lang=en&modules=mediawiki.skinning.content.parsoid&skin=vector",
    )
    assert "<script" not in sanitized
    assert "<iframe" not in sanitized
    assert "onclick" not in sanitized
    assert "onerror" not in sanitized
    assert "javascript:" not in sanitized
    assert "mw-editsection" not in sanitized
    assert "ol class=\"references\"" in sanitized
    assert 'href="#cite_note-1"' in sanitized
    assert "wiki-anchor-link" in sanitized
    assert "wiki-external-link" in sanitized
    assert 'src="https://upload.wikimedia.org/banana.jpg"' in sanitized
    assert 'srcset="https://upload.wikimedia.org/banana2x.jpg 2x"' in sanitized
    assert "wiki-disabled-link new" in sanitized

    # Allowed-link set strictly matches main-namespace wiki links in sanitized HTML
    assert links == frozenset({"Fruit", "Reference Article"})
    assert "Missing Page" not in links
    assert "File:Banana.jpg" not in links

    # 3-tuple wrapper remains consistent
    c2, s2, l2 = sanitize_and_extract_html(raw_html, fallback_title="Banana")
    assert (c2, s2, l2) == (canonical, sanitized, links)


def test_navbox_preservation_and_templatestyles_deduplication() -> None:
    raw_html = """
    <html>
      <body>
        <section>
          <h2 id="External_links">External links</h2>
          <div class="navbox" role="navigation" style="padding:3px">
            <style data-mw-deduplicate="TemplateStyles:r1385">
              @import url("https://evil.example/a.css");
              .mw-parser-output .navbox { border: 1px solid #a2a9b1; background: expression(alert(1)); }
            </style>
            <table class="nowraplinks hlist mw-collapsible autocollapse navbox-inner">
              <tbody>
                <tr>
                  <th class="navbox-title" colspan="2">
                    <div class="navbar plainlinks hlist navbar-mini">
                      <ul>
                        <li class="nv-view"><a href="./Template:Demo"><abbr title="View">v</abbr></a></li>
                        <li class="nv-edit"><a href="./Special:EditPage/Template:Demo"><abbr title="Edit">e</abbr></a></li>
                      </ul>
                    </div>
                    <span>Topics</span>
                  </th>
                </tr>
                <tr class="navbox-odd">
                  <th class="navbox-group">Group 1</th>
                  <td class="navbox-list"><a href="./Navbox_Target">Navbox Target</a></td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="navbox" role="navigation">
            <link rel="mw-deduplicated-inline-style" href="mw-data:TemplateStyles:r1385" />
            <table class="navbox-inner mw-collapsible autocollapse">
              <tbody>
                <tr><th class="navbox-title">Second Navbox</th></tr>
                <tr><td class="navbox-list"><a href="./Second_Target">Second Target</a></td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </body>
    </html>
    """
    _, sanitized, links, _ = sanitize_article_document(raw_html, fallback_title="Demo")

    assert 'class="navbox"' in sanitized
    assert 'role="navigation"' in sanitized
    assert 'class="navbox-title"' in sanitized
    assert 'class="navbox-group"' in sanitized
    assert 'class="navbox-list"' in sanitized
    assert 'style="padding:3px"' in sanitized
    assert "@import" not in sanitized
    assert "expression(" not in sanitized
    assert "<link" not in sanitized
    # Both the original <style> and the cloned <style> replacing the dedup <link> exist
    assert sanitized.count('data-mw-deduplicate="TemplateStyles:r1385"') == 2
    assert "Navbox Target" in links
    assert "Second Target" in links
    assert "Template:Demo" not in links


@pytest.mark.anyio
async def test_random_article_rejects_disambiguation_redirects_lists_and_low_links() -> None:
    good_links_html = "".join(f'<a href="./Target_{i}">T{i}</a>' for i in range(16))
    good_doc = f"<html><body><section><p>{good_links_html}</p></section></body></html>"
    sparse_doc = "<html><body><section><p><a href='./Only_One'>One</a></p></section></body></html>"

    candidates = [
        "List of cheeses",          # rejected: obvious list page
        "Mercury (disambiguation)", # rejected: disambiguation pageprops
        "USA",                      # rejected: redirect flag
        "Stub_Page",                # rejected: < 15 outgoing links
        "Physics",                  # accepted!
    ]
    random_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal random_idx
        url = str(request.url)
        if "list=random" in url:
            title = candidates[random_idx]
            random_idx += 1
            return httpx.Response(200, json={"query": {"random": [{"title": title}]}})
        if "prop=info" in url:
            title = request.url.params.get("titles", "")
            if "Mercury" in title:
                return httpx.Response(
                    200,
                    json={"query": {"pages": [{"title": title, "pageprops": {"disambiguation": ""}}]}},
                )
            if title == "USA":
                return httpx.Response(
                    200,
                    json={"query": {"pages": [{"title": title, "redirect": True}]}},
                )
            return httpx.Response(200, json={"query": {"pages": [{"title": title}]}})
        if "/api/rest_v1/page/html/Stub_Page" in url:
            return httpx.Response(200, text=sparse_doc)
        if "/api/rest_v1/page/html/Physics" in url:
            return httpx.Response(200, text=good_doc)
        if "list=backlinks" in url:
            return httpx.Response(
                200,
                json={"query": {"backlinks": [{"title": f"Src{i}"} for i in range(6)]}},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as http:
        client = WikiClient(http_client=http)
        picked = await client.get_random_article(is_end=True)
        assert picked == "Physics"
        assert random_idx == 5


@pytest.mark.anyio
async def test_random_article_raises_after_five_failed_attempts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "list=random" in str(request.url):
            return httpx.Response(200, json={"query": {"random": [{"title": "List of things"}]}})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        client = WikiClient(http_client=http)
        with pytest.raises(WikiError):
            await client.get_random_article(is_end=False)


@pytest.mark.anyio
async def test_single_flight_deduplicates_concurrent_fetches() -> None:
    fetch_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_calls
        fetch_calls += 1
        await asyncio.sleep(0.03)
        return httpx.Response(
            200,
            text="<html><body><p><a href='./Linked'>Linked</a></p></body></html>",
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as http:
        client = WikiClient(http_client=http)
        results = await asyncio.gather(
            *(client.get_article("Shared_Page") for _ in range(5))
        )

    assert fetch_calls == 1
    assert len({art.canonical_title for art in results}) == 1
    assert results[0].canonical_title == "Shared Page"
    assert results[0].links == frozenset({"Linked"})


def test_byte_capped_lru_cache_eviction_and_compression() -> None:
    a1 = CachedArticle(
        canonical_title="Page1",
        html="<p>" + "".join(chr(65 + (i % 26)) + str(i) for i in range(120)) + "</p>",
        links=frozenset({"X"}),
    )
    a2 = CachedArticle(
        canonical_title="Page2",
        html="<p>" + "".join(chr(97 + (i % 26)) + str(i * 3) for i in range(120)) + "</p>",
        links=frozenset({"Y"}),
    )
    a3 = CachedArticle(
        canonical_title="Page3",
        html="<p>" + "".join(chr(65 + (i % 20)) + str(i * 7) for i in range(120)) + "</p>",
        links=frozenset({"Z"}),
    )

    probe = ByteTTLLRUCache(max_bytes=100_000, ttl_seconds=60.0)
    probe.set("Page1", a1)
    size1 = probe.total_bytes
    probe.set("Page2", a2)
    size2 = probe.total_bytes - size1
    probe.set("Page3", a3)
    size3 = probe.total_bytes - size1 - size2

    cache = ByteTTLLRUCache(max_bytes=max(size1 + size2, size1 + size3), ttl_seconds=60.0)
    cache.set("Page1", a1)
    cache.set("Page2", a2)
    assert cache.total_bytes <= cache.max_bytes
    # Touch Page1 so Page2 becomes least-recently-used
    assert cache.get("Page1") is not None

    cache.set("Page3", a3)
    assert cache.total_bytes <= cache.max_bytes
    assert cache.get("Page1") is not None
    assert cache.get("Page2") is None
    assert cache.get("Page3") is not None
    assert cache.get("Page3").html == a3.html  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_get_article_summary_caches_and_fails_gracefully() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if "/page/summary/Albert_Einstein" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "title": "Albert Einstein",
                    "description": "German-born theoretical physicist",
                    "extract": "Albert Einstein developed the theory of relativity.",
                    "thumbnail": {"source": "//thumb.wikimedia.org/einstein.jpg"},
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        client = WikiClient(http_client=http)
        s1 = await client.get_article_summary("Albert_Einstein")
        s2 = await client.get_article_summary("Albert Einstein")
        assert s1 is not None and s1 == s2
        assert s1.title == "Albert Einstein"
        assert s1.description == "German-born theoretical physicist"
        assert s1.extract == "Albert Einstein developed the theory of relativity."
        assert s1.thumbnail_url == "https://thumb.wikimedia.org/einstein.jpg"
        assert calls == 1

        # Missing/error summary returns None instead of raising
        assert await client.get_article_summary("Does_Not_Exist") is None


@pytest.mark.anyio
async def test_user_agent_configurable_and_injected_when_missing(monkeypatch) -> None:
    seen_uas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_uas.append(request.headers.get("user-agent", ""))
        return httpx.Response(200, json=["Alp", ["Alpha"]])

    transport = httpx.MockTransport(handler)

    # 1. Default httpx client gets WikiRace User-Agent with WIKI_CONTACT env var
    monkeypatch.setenv("WIKI_CONTACT", "team@wikirace.test")
    async with httpx.AsyncClient(transport=transport) as http_default:
        wc = WikiClient(http_client=http_default)
        assert "WikiRace/1.0" in http_default.headers["user-agent"]
        assert "team@wikirace.test" in http_default.headers["user-agent"]
        await wc.search_articles("Alp")

    # 2. Explicit empty User-Agent header gets populated with configured contact arg
    async with httpx.AsyncClient(transport=transport, headers={"User-Agent": ""}) as http_empty:
        wc2 = WikiClient(http_client=http_empty, contact="custom@example.org")
        assert "custom@example.org" in http_empty.headers["user-agent"]
        await wc2.search_articles("Alp")

    # 3. Existing non-default User-Agent is preserved
    async with httpx.AsyncClient(transport=transport, headers={"User-Agent": "MyCustomAgent/9.0"}) as http_custom:
        wc3 = WikiClient(http_client=http_custom, contact="ignored@example.org")
        assert http_custom.headers["user-agent"] == "MyCustomAgent/9.0"
        await wc3.search_articles("Alp")

    assert seen_uas == [
        "WikiRace/1.0 (https://github.com/GouthamSreekumar/WikiRace; team@wikirace.test)",
        "WikiRace/1.0 (https://github.com/GouthamSreekumar/WikiRace; custom@example.org)",
        "MyCustomAgent/9.0",
    ]


def test_css_sanitizer_blocks_escaped_urls_and_imports_via_tinycss2() -> None:
    raw_html = r"""
    <html>
      <body>
        <style data-mw-deduplicate="TemplateStyles:r999">
          @\69mport "https://evil.example/escaped.css";
          @IMPORT url(https://evil.example/plain.css);
          .navbox {
            border: 1px solid #a2a9b1;
            background-color: #ccccff;
            background-image: \75rl(https://evil.example/track.png);
            width: u\72 l("javascript:alert(1)");
            color: expres\73ion(alert(1));
            -moz-b\69nding: url(https://evil.example/xbl);
          }
          @media (max-width: 680px) {
            .navbox-inner { width: 100%; background: /*comment*/url(https://evil.example/c.png); }
          }
        </style>
        <div class="navbox" style="padding: 3px; text-align: center; background: \75 rl(https://evil.example/inline.png); behavior: url(evil.htc); color: #202122">
          <table class="wikitable" style="border-collapse: collapse; width: 100%">
            <tr><th><a href="./Valid_Page">Valid Page</a></th></tr>
          </table>
        </div>
      </body>
    </html>
    """
    _, sanitized, links, _ = sanitize_article_document(raw_html, fallback_title="CssTest")

    lowered = sanitized.lower()
    assert "evil.example" not in lowered
    assert "@import" not in lowered
    assert "import" not in lowered
    assert "url(" not in lowered
    assert r"\75" not in lowered
    assert "expression" not in lowered
    assert "behavior" not in lowered
    assert "-moz-binding" not in lowered

    # Legitimate Wikipedia table and navbox styles survive
    assert "border: 1px solid #a2a9b1" in sanitized
    assert "background-color: #ccccff" in sanitized
    assert "@media (max-width: 680px)" in sanitized
    assert "width: 100%" in sanitized
    assert "padding: 3px" in sanitized
    assert "text-align: center" in sanitized
    assert "color: #202122" in sanitized
    assert "border-collapse: collapse" in sanitized
    assert links == frozenset({"Valid Page"})


def test_kartographer_map_srcset_commas_and_proxy_endpoint() -> None:
    map_1x = "https://maps.wikimedia.org/img/osm-intl,a,a,a,250x200.png?lang=en&domain=en.wikipedia.org&title=Mesmay"
    map_2x = "https://maps.wikimedia.org/img/osm-intl,a,a,a,250x200@2x.png?lang=en&domain=en.wikipedia.org&title=Mesmay"
    raw_html = f"""
    <html>
      <body>
        <img src="{map_1x}" srcset="{map_2x} 2x" alt="Map" />
      </body>
    </html>
    """
    _, sanitized, _, _ = sanitize_article_document(raw_html, fallback_title="Mesmay")
    assert 'src="/api/wiki/map?url=https%3A%2F%2Fmaps.wikimedia.org%2Fimg%2Fosm-intl%2Ca%2Ca%2Ca%2C250x200.png' in sanitized
    assert 'srcset="/api/wiki/map?url=https%3A%2F%2Fmaps.wikimedia.org%2Fimg%2Fosm-intl%2Ca%2Ca%2Ca%2C250x200%402x.png' in sanitized
    assert " 2x" in sanitized

    assert normalize_wiki_map_url(map_1x) == map_1x
    assert normalize_wiki_map_url("https://evil.example/img/a.png") is None
    assert normalize_wiki_map_url("https://maps.wikimedia.org/img/../secret.png") is None
    assert normalize_wiki_map_url("https://maps.wikimedia.org@evil.example/img/a.png") is None
    assert normalize_wiki_map_url("http://maps.wikimedia.org/img/a.png") is None

    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n", headers={"Content-Type": "image/png"})

    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport)
    wc = WikiClient(http_client=http_client)
    test_app = create_app(wiki_client=wc)
    with TestClient(test_app) as client:
        bad = client.get("/api/wiki/map", params={"url": "https://evil.example/img/foo.png"})
        assert bad.status_code == 400

        ok = client.get("/api/wiki/map", params={"url": map_1x})
        assert ok.status_code == 200
        assert ok.headers["content-type"].startswith("image/png")
        assert ok.headers.get("x-content-type-options") == "nosniff"
        assert ok.content.startswith(b"\x89PNG")

    assert seen_headers and seen_headers[0].get("referer") == "https://en.wikipedia.org/"
    asyncio.run(http_client.aclose())



