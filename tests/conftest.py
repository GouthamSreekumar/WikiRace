"""Shared pytest helpers and mocked Wikipedia client fixtures."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from app.metrics import ArticleTiming
from app.wiki import (
    CachedArticle,
    TargetSummary,
    WikiClient,
    WikiError,
    WikiInvalidNamespaceError,
    has_disallowed_namespace,
    normalize_title,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class FakeClock:
    """Deterministic controllable clock for room lifecycle tests."""

    now: float = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class MockWikiClient(WikiClient):
    """In-memory mock WikiClient with configurable articles, redirects, and delays."""

    def __init__(self, move_delay: float = 0.0) -> None:
        super().__init__()
        self.move_delay = move_delay
        self.articles: dict[str, CachedArticle] = {}
        self.redirects: dict[str, str] = {}
        self.backlinks: dict[str, int] = {}
        self.random_queue: list[str] = []
        self.search_map: dict[str, list[str]] = {}
        self.summaries: dict[str, TargetSummary] = {}

    def add_article(
        self,
        title: str,
        links: list[str],
        html: str | None = None,
        backlinks: int = 10,
    ) -> CachedArticle:
        canonical = normalize_title(title)
        normalized_links = frozenset(normalize_title(link) for link in links)
        rendered_html = html or (
            "<p>"
            + " ".join(
                f'<a href="#" class="wiki-link" data-wiki-title="{lnk}">{lnk}</a>'
                for lnk in sorted(normalized_links)
            )
            + "</p>"
        )
        article = CachedArticle(
            canonical_title=canonical,
            html=rendered_html,
            links=normalized_links,
            stylesheets=("https://en.wikipedia.org/w/load.php?modules=site.styles&skin=vector",),
        )
        self.articles[canonical] = article
        self.redirects[canonical] = canonical
        self.backlinks[canonical] = backlinks
        return article

    def add_redirect(self, alias: str, target: str) -> None:
        self.redirects[normalize_title(alias)] = normalize_title(target)

    async def search_articles(self, query: str, limit: int = 8) -> list[str]:
        return self.search_map.get(query, [])[:limit]

    async def resolve_title(self, title: str) -> str:
        normalized = normalize_title(title)
        if has_disallowed_namespace(normalized):
            raise WikiInvalidNamespaceError(f"Disallowed namespace: {normalized}")
        canonical = self.redirects.get(normalized, normalized)
        if canonical not in self.articles:
            raise WikiError(f"Missing article: {normalized}")
        return canonical

    async def count_incoming_links(self, title: str, min_links: int = 5) -> int:
        canonical = normalize_title(title)
        return self.backlinks.get(canonical, 0)

    async def get_article_links(self, title: str) -> frozenset[str]:
        article = await self.get_article(title)
        return article.links

    async def get_article_with_timing(
        self, title: str, priority: bool = True
    ) -> tuple[CachedArticle, ArticleTiming]:
        article = await self.get_article(title, priority=priority)
        return article, ArticleTiming(cache_hit=True)

    async def get_article(self, title: str, priority: bool = True) -> CachedArticle:
        if self.move_delay > 0:
            await asyncio.sleep(self.move_delay)
        normalized = normalize_title(title)
        if has_disallowed_namespace(normalized):
            raise WikiInvalidNamespaceError(f"Disallowed namespace: {normalized}")
        canonical = self.redirects.get(normalized, normalized)
        if canonical not in self.articles:
            raise WikiError(f"Article not found: {normalized}")
        return self.articles[canonical]

    async def get_article_summary(
        self, title: str, priority: bool = False
    ) -> TargetSummary | None:
        normalized = normalize_title(title)
        canonical = self.redirects.get(normalized, normalized)
        if canonical in self.summaries:
            return self.summaries[canonical]
        if canonical in self.articles:
            return TargetSummary(
                title=canonical,
                description=f"Wikipedia article about {canonical}",
                extract=f"{canonical} is a Wikipedia article used in tests.",
            )
        return None

    async def get_random_article(self, is_end: bool = False) -> str:
        if not self.random_queue:
            raise WikiError("No mock random articles configured.")
        return normalize_title(self.random_queue.pop(0))
