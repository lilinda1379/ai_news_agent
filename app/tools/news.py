from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import feedparser
import httpx

from app.tools.filesystem import _error, _ok

# 抓取失败重试一次：国内源偶尔也会有抖动
_FETCH_ATTEMPTS = 2
_FETCH_RETRY_DELAY = 0.8

# 国内可直连的科技 / AI 资讯源。Google News 在境内基本不可达，只作为最后兜底。
_FEEDS: tuple[tuple[str, str], ...] = (
    ("量子位", "https://www.qbitai.com/feed"),
    ("IT之家", "https://www.ithome.com/rss/"),
    ("InfoQ 中文", "https://www.infoq.cn/feed"),
    ("钛媒体", "https://www.tmtpost.com/rss"),
)

_GOOGLE_NEWS = "https://news.google.com/rss/search?"

_MIN_TOKEN_LEN = 2


def _default_fetch(url: str) -> bytes:
    response = httpx.get(
        url,
        headers={"User-Agent": "ai-news-agent/1.0"},
        follow_redirects=True,
        timeout=15,
    )
    response.raise_for_status()
    return response.content


def _fetch_with_retry(fetch: Callable[[str], bytes], url: str) -> bytes:
    """只对网络类异常重试，避免把程序错误也重试一遍。"""
    last_error: Exception | None = None
    for attempt in range(_FETCH_ATTEMPTS):
        try:
            return fetch(url)
        except (httpx.HTTPError, OSError) as exc:
            last_error = exc
            if attempt + 1 < _FETCH_ATTEMPTS:
                time.sleep(_FETCH_RETRY_DELAY)
    raise last_error  # type: ignore[misc]


def _plain_text(value: str) -> str:
    return re.sub(r"<[^>]+>", "", value or "").strip()


def _query_tokens(query: str) -> list[str]:
    return [
        token.lower()
        for token in re.split(r"[\s,，、;；/|]+", query)
        if len(token) >= _MIN_TOKEN_LEN
    ]


def _dedupe(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一篇稿子常被多个源转载，按链接只留一条。"""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for entry in entries:
        url = entry["url"]
        if url in seen:
            continue
        seen.add(url)
        unique.append(entry)
    return unique


def _entry_timestamp(entry: Any) -> float:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return 0.0
    try:
        return float(time.mktime(parsed))
    except (OverflowError, ValueError, TypeError):
        return 0.0


class NewsSearchTool:
    def __init__(self, fetch: Callable[[str], bytes] | None = None) -> None:
        self.fetch = fetch or _default_fetch

    def search_news(self, query: str, limit: int = 10) -> dict[str, Any]:
        query = query.strip()
        if not query:
            return _error("query is required")
        limit = max(1, min(limit, 20))

        collected: list[dict[str, Any]] = []
        for source_name, url in _FEEDS:
            collected.extend(self._entries_from_feed(source_name, url))

        # 所有国内源都不可用时，退回 Google News（多数国内网络会失败，只当兜底）
        if not collected:
            collected.extend(self._entries_from_feed("Google News", self._google_url(query)))

        if not collected:
            return _error("news search failed: all sources unavailable")

        # 同一篇稿子常被多个源转载，按链接去重
        collected = _dedupe(collected)

        matched = self._match(collected, query)
        # 关键词命中就只给相关的；一条都不中才退化为全部，避免工具返回空
        chosen = matched or collected
        chosen = sorted(chosen, key=lambda item: item["_ts"], reverse=True)[:limit]

        items = [{key: value for key, value in item.items() if not key.startswith("_")} for item in chosen]
        return _ok({"query": query, "items": items})

    def _google_url(self, query: str) -> str:
        return _GOOGLE_NEWS + urlencode(
            {"q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
        )

    def _entries_from_feed(self, source_name: str, url: str) -> list[dict[str, Any]]:
        try:
            raw = _fetch_with_retry(self.fetch, url)
        except Exception:
            return []

        try:
            feed = feedparser.parse(raw)
        except Exception:
            return []

        entries: list[dict[str, Any]] = []
        for entry in feed.entries:
            item_url = str(entry.get("link", "")).strip()
            if not item_url:
                continue
            source_value = entry.get("source", {})
            source = source_value.get("title", "") if hasattr(source_value, "get") else ""
            entries.append(
                {
                    "title": _plain_text(str(entry.get("title", ""))),
                    "url": item_url,
                    "summary": _plain_text(
                        str(entry.get("summary", entry.get("description", "")))
                    ),
                    "source": _plain_text(str(source)) or source_name,
                    "published_at": str(entry.get("published", entry.get("updated", ""))),
                    "_ts": _entry_timestamp(entry),
                }
            )
        return entries

    @staticmethod
    def _match(entries: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
        tokens = _query_tokens(query)
        if not tokens:
            return entries
        matched: list[dict[str, Any]] = []
        for entry in entries:
            haystack = f"{entry['title']} {entry['summary']}".lower()
            if any(token in haystack for token in tokens):
                matched.append(entry)
        return matched
