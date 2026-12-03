"""Thu thập tiêu đề tin tức kinh tế / chính trị / crypto từ RSS."""
import asyncio
import calendar
import logging
import time
from urllib.parse import urlparse

import feedparser
import httpx

from ..config import settings

log = logging.getLogger("news")
UA = {"User-Agent": "Mozilla/5.0 (compatible; btc-futures-ai/1.0; +rss-reader)"}


async def _fetch(client: httpx.AsyncClient, url: str) -> list[dict]:
    try:
        r = await client.get(url)
        r.raise_for_status()
    except Exception as e:
        log.warning("Không tải được RSS %s: %s", url, e)
        return []
    feed = feedparser.parse(r.content)
    host = urlparse(url).netloc.replace("www.", "")
    out = []
    for e in feed.entries[:40]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        ts = calendar.timegm(t) if t else None
        src = host
        if "news.google.com" in host:
            src = (e.get("source") or {}).get("title") or "Google News"
        title = (e.get("title") or "").strip()
        if title:
            out.append({"title": title, "source": src, "ts": ts, "link": e.get("link", "")})
    return out


async def fetch_headlines(max_items: int = 40, max_age_h: int = 48) -> list[dict]:
    async with httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True) as client:
        results = await asyncio.gather(*[_fetch(client, u) for u in settings.RSS_FEEDS])
    now = time.time()
    seen, items = set(), []
    for lst in results:
        for it in lst:
            key = it["title"].lower()[:80]
            if key in seen:
                continue
            if it["ts"] and now - it["ts"] > max_age_h * 3600:
                continue
            seen.add(key)
            items.append(it)
    items.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return items[:max_items]
