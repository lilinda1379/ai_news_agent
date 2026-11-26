from app.tools.news import NewsSearchTool

import httpx


RSS_XML = b"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0">
  <channel>
    <title>AI News</title>
    <item>
      <title>New Agent Framework - Example AI</title>
      <link>https://example.com/agent</link>
      <description>Framework details</description>
      <pubDate>Mon, 26 Oct 2026 08:00:00 GMT</pubDate>
      <source>Example AI</source>
    </item>
    <item>
      <title>Duplicate</title>
      <link>https://example.com/agent</link>
      <description>Same URL</description>
      <pubDate>Mon, 26 Oct 2026 09:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Multimodal Update</title>
      <link>https://example.com/multimodal</link>
      <description>Agent model update</description>
      <pubDate>Mon, 26 Oct 2026 10:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>"""

# 4 条里 3 条命中 agent，用来验证关键词过滤不会退化成「全部返回」
FILTERED_XML = b"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0">
  <channel>
    <title>Mixed</title>
    <item>
      <title>Agent Runtime 1.0</title>
      <link>https://example.com/a1</link>
      <description>agent tooling</description>
      <pubDate>Mon, 26 Oct 2026 08:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Agent Benchmark</title>
      <link>https://example.com/a2</link>
      <description>agent results</description>
      <pubDate>Mon, 26 Oct 2026 09:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Agent SDK</title>
      <link>https://example.com/a3</link>
      <description>agent release</description>
      <pubDate>Mon, 26 Oct 2026 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>GPU Price Drop</title>
      <link>https://example.com/b1</link>
      <description>hardware news</description>
      <pubDate>Mon, 26 Oct 2026 11:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>"""


def test_search_news_merges_feeds_and_deduplicates_links():
    requested_urls = []

    def fetch(url: str) -> bytes:
        requested_urls.append(url)
        return RSS_XML

    tool = NewsSearchTool(fetch=fetch)

    result = tool.search_news("AI Agent", limit=10)

    assert result["ok"] is True
    items = result["data"]["items"]
    # 四个源都会被抓，同一链接只保留一条
    assert len(requested_urls) == 4
    assert len(items) == 2
    by_url = {item["url"]: item for item in items}
    assert by_url["https://example.com/agent"] == {
        "title": "New Agent Framework - Example AI",
        "url": "https://example.com/agent",
        "summary": "Framework details",
        "source": "Example AI",
        "published_at": "Mon, 26 Oct 2026 08:00:00 GMT",
    }
    # 按发布时间倒序
    assert items[0]["url"] == "https://example.com/multimodal"


def test_search_news_filters_items_by_query():
    result = NewsSearchTool(fetch=lambda _: FILTERED_XML).search_news("agent", limit=10)

    assert result["ok"] is True
    urls = [item["url"] for item in result["data"]["items"]]
    assert sorted(urls) == ["https://example.com/a1", "https://example.com/a2", "https://example.com/a3"]


def test_search_news_falls_back_to_google_when_all_feeds_fail(monkeypatch):
    monkeypatch.setattr("app.tools.news.time.sleep", lambda _seconds: None)
    requested_urls = []

    def fetch(url: str) -> bytes:
        requested_urls.append(url)
        if "news.google.com" in url:
            return RSS_XML
        raise httpx.ConnectError("feed blocked")

    result = NewsSearchTool(fetch=fetch).search_news("AI Agent", limit=5)

    assert result["ok"] is True
    assert len(result["data"]["items"]) == 2
    assert any("news.google.com" in url for url in requested_urls)


def test_search_news_rejects_empty_query():
    tool = NewsSearchTool(fetch=lambda _: RSS_XML)

    result = tool.search_news("   ")

    assert result == {"ok": False, "data": None, "error": "query is required"}


def test_search_news_retries_once_on_transport_error(monkeypatch):
    monkeypatch.setattr("app.tools.news.time.sleep", lambda _seconds: None)
    calls = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError("temporary failure")
        return RSS_XML

    result = NewsSearchTool(fetch=fetch).search_news("AI", limit=5)

    assert result["ok"] is True
    # 第一次失败后同一个地址会重试一次
    assert calls[0] == calls[1]


def test_search_news_keeps_working_when_one_feed_breaks(monkeypatch):
    monkeypatch.setattr("app.tools.news.time.sleep", lambda _seconds: None)

    def fetch(url: str) -> bytes:
        if "qbitai.com" in url:
            raise httpx.ConnectError("one feed down")
        return RSS_XML

    result = NewsSearchTool(fetch=fetch).search_news("AI Agent", limit=5)

    assert result["ok"] is True
    assert len(result["data"]["items"]) == 2


def test_search_news_reports_error_after_all_sources_fail(monkeypatch):
    monkeypatch.setattr("app.tools.news.time.sleep", lambda _seconds: None)

    def fetch(_url: str) -> bytes:
        raise httpx.ConnectError("still down")

    result = NewsSearchTool(fetch=fetch).search_news("AI", limit=5)

    assert result["ok"] is False
    assert "news search failed" in result["error"]
