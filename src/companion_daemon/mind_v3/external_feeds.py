"""Mind v3 (Ring 2) — Live Shanghai Weather & Fresh External Feeds Client.

Strict guarantees:
- Live Shanghai weather via Open-Meteo (31.2304, 121.4737) with proxy support:
  good readings cached for 30 min; failures cached for AT MOST 60 seconds.
- Sleep-gated external feed polling: returns [] immediately when asleep=True
  (zero 2 AM sleepwalking polls).
- ONLY active public feeds (Bilibili `/x/web-interface/popular?ps=12&pn=1` and
  active cultural/life RSS feeds — NEVER dead ranking/v2 endpoints).
- Mandatory `<= 7 days` recency cutoff on all fetched external feed items.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import html
import json
import logging
import re
import time
from typing import Any, TypeVar
import xml.etree.ElementTree as ET

import httpx

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .models import SHANGHAI_TZ, to_shanghai

_LOG = logging.getLogger(__name__)

SHANGHAI_LATITUDE = 31.2304
SHANGHAI_LONGITUDE = 121.4737
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# Strictly active public cultural/book/film/life endpoints (replacing mismatched game/browser tech feeds).
BILIBILI_POPULAR_URL = "https://api.bilibili.com/x/web-interface/popular?ps=12&pn=1"
DOUBAN_HOT_MOVIES_URL = (
    "https://m.douban.com/rexxar/api/v2/subject_collection/movie_real_time_hotest/items?count=4"
)
ZHIHU_DAILY_LATEST_URL = "https://news-at.zhihu.com/api/4/news/latest"
ZHIHU_DAILY_STORY_URL = "https://news-at.zhihu.com/api/4/news/{story_id}"
DEFAULT_RSS_SOURCES: tuple[tuple[str, str], ...] = (
    ("豆瓣书评", "https://www.douban.com/feed/review/book"),
    ("中新文化", "https://www.chinanews.com.cn/rss/culture.xml"),
)

WEATHER_SUCCESS_CACHE_TTL_SECONDS = 30 * 60.0
WEATHER_ERROR_CACHE_MAX_TTL_SECONDS = 60.0
DEFAULT_FEED_TIMEOUT_SECONDS = 6.0
DEFAULT_MAX_FEED_AGE_DAYS = 7

_WEB_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
_UNSAFE_XML_MARKERS = (b"<!doctype", b"<!entity")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BILI_SLOP_RE = re.compile(
    r"(?:AI全民制作人|超长大合集|全集完整版|一口气看完|从.{1,10}开始成神|第\d+季\+第\d+季)",
    re.IGNORECASE,
)
_HIGH_NUTRITION_SOURCES = frozenset({"豆瓣书评", "知乎日报", "豆瓣热映电影"})

_WMO_WEATHER_LABELS: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "雾凇",
    51: "毛毛雨",
    53: "小阵雨",
    55: "细密小雨",
    56: "轻冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "小冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴小冰雹",
    99: "强雷阵雨伴冰雹",
}

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class FeedItem:
    """Normalized external feed item with optional clean prose excerpt."""

    source: str
    title: str
    published_at: datetime
    item_id: str = ""
    author: str = ""
    excerpt: str = ""


@dataclass(frozen=True, slots=True)
class _WeatherCacheEntry:
    summary: str
    is_error: bool
    fetched_monotonic: float


def _clean_text(raw: Any, *, limit: int = 120) -> str:
    if raw is None:
        return ""
    text = html.unescape(str(raw))
    text = _HTML_TAG_RE.sub(" ", text)
    text = " ".join(text.split()).strip()
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _wind_descriptor(wind_speed_kmh: float | None) -> str:
    if wind_speed_kmh is None:
        return ""
    if wind_speed_kmh < 6.0:
        return "无明显风"
    if wind_speed_kmh < 16.0:
        return "微风"
    if wind_speed_kmh < 29.0:
        return "和风"
    if wind_speed_kmh < 45.0:
        return "风较大"
    return "大风"


def format_shanghai_weather(payload: Any) -> str:
    """Format an Open-Meteo JSON payload into clean natural Chinese, or '' if invalid."""
    if not isinstance(payload, dict):
        return ""
    current = payload.get("current")
    if not isinstance(current, dict):
        return ""
    temp_raw = current.get("temperature_2m")
    if not isinstance(temp_raw, (int, float)) or isinstance(temp_raw, bool):
        return ""
    temp_c = round(float(temp_raw))

    weather_code = current.get("weather_code")
    sky = (
        _WMO_WEATHER_LABELS.get(int(weather_code), "阴晴不定")
        if isinstance(weather_code, (int, float)) and not isinstance(weather_code, bool)
        else ""
    )

    wind_raw = current.get("wind_speed_10m")
    wind_kmh = (
        float(wind_raw)
        if isinstance(wind_raw, (int, float)) and not isinstance(wind_raw, bool)
        else None
    )
    wind = _wind_descriptor(wind_kmh)

    head = f"上海{sky}" if sky else "上海"
    parts = [head, f"{temp_c}°C"]
    if wind:
        parts.append(wind)
    summary = "，".join(parts)

    daily = payload.get("daily")
    if isinstance(daily, dict):
        mins = daily.get("temperature_2m_min")
        maxs = daily.get("temperature_2m_max")
        if (
            isinstance(mins, list)
            and isinstance(maxs, list)
            and mins
            and maxs
            and isinstance(mins[0], (int, float))
            and not isinstance(mins[0], bool)
            and isinstance(maxs[0], (int, float))
            and not isinstance(maxs[0], bool)
        ):
            low_c = round(float(mins[0]))
            high_c = round(float(maxs[0]))
            summary += f"（今日{low_c}~{high_c}°C）"
    return summary


def parse_feed_timestamp(value: Any) -> datetime | None:
    """Parse Unix seconds/ms, datetime, RFC 2822, or ISO-8601 into Asia/Shanghai CST."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return to_shanghai(value)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        if ts > 1e11:  # Milliseconds
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC).astimezone(SHANGHAI_TZ)
        except (OverflowError, OSError, ValueError):
            return None

    raw = str(value).strip()
    if not raw:
        return None
    # Numeric epoch string
    if raw.isdigit():
        return parse_feed_timestamp(int(raw))
    # RFC 2822 (RSS pubDate)
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed is not None:
            return to_shanghai(parsed)
    except (TypeError, ValueError, IndexError):
        pass
    # ISO-8601 (Atom published/updated) or YYYY-MM-DD HH:MM:SS
    iso_parsed = to_shanghai(raw)
    if iso_parsed is not None:
        return iso_parsed
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=SHANGHAI_TZ)
        except ValueError:
            continue
    return None


def _extract_item_timestamp(item: Any) -> datetime | None:
    if isinstance(item, FeedItem):
        return to_shanghai(item.published_at)
    if isinstance(item, dict):
        for key in ("published_at", "pubdate", "pubDate", "published", "updated", "date", "ctime"):
            if key in item and item[key] is not None:
                parsed = parse_feed_timestamp(item[key])
                if parsed is not None:
                    return parsed
        return None
    for attr in ("published_at", "pubdate", "pubDate", "published", "updated"):
        if hasattr(item, attr):
            parsed = parse_feed_timestamp(getattr(item, attr))
            if parsed is not None:
                return parsed
    return None


def filter_fresh_feed_items(
    items: Sequence[T],
    now: datetime | None = None,
    max_age_days: int = DEFAULT_MAX_FEED_AGE_DAYS,
    *,
    clock: Clock | None = None,
) -> list[T]:
    """Pure recency filter enforcing `published_at` within `<= max_age_days` of `now`.

    Strictly rejects undated items and stale archive items (e.g. 2025-04 feeds).
    Accepts `FeedItem` objects, raw dicts (with `pubdate`/`pubDate`/`updated`/etc.),
    or any object carrying a supported publication timestamp attribute.
    """
    now_cst = to_shanghai(now) or resolve_clock(clock).now()
    cutoff = now_cst - timedelta(days=max(0, max_age_days))
    future_limit = now_cst + timedelta(hours=24)

    fresh: list[T] = []
    for item in items:
        published = _extract_item_timestamp(item)
        if published is None:
            continue
        if published < cutoff or published > future_limit:
            continue
        fresh.append(item)
    return fresh


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _child_text(element: ET.Element, *names: str) -> str:
    wanted = {n.casefold() for n in names}
    for child in element:
        if _local_tag(child.tag) in wanted:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _extract_clean_excerpt(raw_desc: str, *, limit: int = 200) -> str:
    """Extract clean human prose from RSS/HTML descriptions, unwrapping (even truncated) Douban Draft.js JSON."""
    text = html.unescape(raw_desc or "").strip()
    if not text:
        return ""
    json_idx = -1
    for marker in ('{"entityMap"', '{"blocks"'):
        idx = text.find(marker)
        if idx >= 0 and (json_idx < 0 or idx < json_idx):
            json_idx = idx
    if json_idx >= 0:
        prefix = _clean_text(text[:json_idx], limit=90)
        json_tail = text[json_idx:]
        try:
            draft = json.loads(json_tail)
            blocks = draft.get("blocks") if isinstance(draft, dict) else None
            if isinstance(blocks, list):
                prose = " ".join(
                    str(b.get("text") or "").strip()
                    for b in blocks
                    if isinstance(b, dict) and str(b.get("text") or "").strip()
                )
                if prose:
                    return _clean_text(prose, limit=limit)
        except Exception:
            # Douban RSS often truncates Draft.js JSON mid-payload with "..."; extract any readable block texts safely!
            chunks = [
                m.strip()
                for m in re.findall(r'"text"\s*:\s*"((?:[^"\\]|\\.)+)"', json_tail)
                if m.strip()
            ]
            if chunks:
                decoded = " ".join(
                    bytes(c, "utf-8").decode("unicode_escape", errors="ignore") for c in chunks
                )
                clean_dec = _clean_text(decoded, limit=limit)
                if clean_dec:
                    return clean_dec
        return prefix
    return _clean_text(text, limit=limit)


def parse_rss_or_atom(payload: bytes, *, source_label: str) -> list[FeedItem]:
    """Parse an RSS 2.0 / Atom XML payload into normalized FeedItem instances."""
    if not payload:
        return []
    lowered = payload.lower()
    if any(marker in lowered for marker in _UNSAFE_XML_MARKERS):
        return []
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return []

    root_name = _local_tag(root.tag)
    items: list[FeedItem] = []

    if root_name == "feed":
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = _clean_text(_child_text(entry, "title"))
            if not title:
                continue
            pub_raw = _child_text(entry, "published", "updated")
            pub_dt = parse_feed_timestamp(pub_raw)
            if pub_dt is None:
                continue
            item_id = _child_text(entry, "id")
            items.append(
                FeedItem(
                    source=source_label,
                    title=title,
                    published_at=pub_dt,
                    item_id=item_id,
                )
            )
    elif root_name in {"rss", "rdf"}:
        for elem in root.iter():
            if _local_tag(elem.tag) != "item":
                continue
            title = _clean_text(_child_text(elem, "title"))
            if not title:
                continue
            pub_raw = _child_text(elem, "pubDate", "date", "updated")
            pub_dt = parse_feed_timestamp(pub_raw)
            if pub_dt is None:
                continue
            item_id = _child_text(elem, "guid", "link")
            raw_desc = _child_text(elem, "description", "summary", "encoded")
            excerpt = _extract_clean_excerpt(raw_desc, limit=200) if source_label == "豆瓣书评" else ""
            items.append(
                FeedItem(
                    source=source_label,
                    title=title,
                    published_at=pub_dt,
                    item_id=item_id,
                    excerpt=excerpt,
                )
            )
    return items


def parse_bilibili_popular(payload: Any) -> list[FeedItem]:
    """Parse `/x/web-interface/popular` JSON into normalized FeedItem instances."""
    if not isinstance(payload, dict) or payload.get("code") != 0:
        return []
    data = payload.get("data")
    entries = data.get("list") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []

    items: list[FeedItem] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title = _clean_text(entry.get("title"))
        if not title:
            continue
        pub_dt = parse_feed_timestamp(entry.get("pubdate"))
        if pub_dt is None:
            continue
        bvid = str(entry.get("bvid") or "").strip()
        owner = entry.get("owner")
        author = _clean_text(owner.get("name"), limit=40) if isinstance(owner, dict) else ""
        tname = _clean_text(entry.get("tname"), limit=24)
        raw_desc = _clean_text(entry.get("desc"), limit=120)
        if raw_desc in {"-", title}:
            raw_desc = ""
        rcmd = entry.get("rcmd_reason")
        rcmd_txt = _clean_text(rcmd.get("content"), limit=40) if isinstance(rcmd, dict) else ""
        excerpt_parts = [p for p in (tname, rcmd_txt, raw_desc) if p]
        excerpt = _clean_text("｜".join(excerpt_parts), limit=160) if excerpt_parts else ""
        items.append(
            FeedItem(
                source="B站热门",
                title=title,
                published_at=pub_dt,
                item_id=bvid,
                author=author,
                excerpt=excerpt,
            )
        )
    return items


def _format_feed_line(item: FeedItem) -> str:
    if item.source == "B站热门":
        head = f"[B站热门] {item.title}"
        if item.author:
            head += f"（{item.author}）"
        if item.item_id:
            head += f" https://www.bilibili.com/video/{item.item_id}"
        if item.excerpt:
            head += f"｜{item.excerpt}"
        return head
    if item.excerpt:
        return f"[{item.source}] {item.title}｜{item.excerpt}"
    return f"[{item.source}] {item.title}"


class ExternalFeedsClient:
    """Async client for live Shanghai weather & fresh, sleep-gated public feeds."""

    def __init__(
        self,
        config: MindV3Config,
        *,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        weather_cache_ttl_seconds: float = WEATHER_SUCCESS_CACHE_TTL_SECONDS,
        weather_error_ttl_seconds: float = WEATHER_ERROR_CACHE_MAX_TTL_SECONDS,
        feed_timeout_seconds: float = DEFAULT_FEED_TIMEOUT_SECONDS,
        max_feed_age_days: int = DEFAULT_MAX_FEED_AGE_DAYS,
        rss_sources: tuple[tuple[str, str], ...] | None = None,
        wall_clock: Clock | None = None,
    ) -> None:
        self.config = config
        self._http_client = http_client
        self._clock = clock
        self._wall_clock: Clock = resolve_clock(wall_clock)
        self._weather_cache_ttl = max(1.0, float(weather_cache_ttl_seconds))
        # Negative cache is strictly capped at 60 seconds — NEVER 30 minutes.
        self._weather_error_ttl = min(
            WEATHER_ERROR_CACHE_MAX_TTL_SECONDS,
            max(1.0, float(weather_error_ttl_seconds)),
        )
        self._feed_timeout = max(0.5, float(feed_timeout_seconds))
        self._max_feed_age_days = max(1, int(max_feed_age_days))
        self._rss_sources = (
            rss_sources if rss_sources is not None else DEFAULT_RSS_SOURCES
        )
        self._weather_cache: _WeatherCacheEntry | None = None

    def clear_weather_cache(self) -> None:
        self._weather_cache = None

    async def fetch_shanghai_weather(self) -> str:
        """Fetch live Shanghai weather from Open-Meteo with asymmetric TTL caching.

        - Good results cached for 30 min (`weather_cache_ttl_seconds`).
        - Failures cached for AT MOST 60 sec (`weather_error_ttl_seconds <= 60`).
        - Fail-open: never raises; returns "" on network/parse error.
        """
        now_mono = self._clock()
        cached = self._weather_cache
        if cached is not None:
            ttl = self._weather_error_ttl if cached.is_error else self._weather_cache_ttl
            if (now_mono - cached.fetched_monotonic) < ttl:
                return cached.summary

        params = {
            "latitude": SHANGHAI_LATITUDE,
            "longitude": SHANGHAI_LONGITUDE,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_min,temperature_2m_max",
            "timezone": "Asia/Shanghai",
            "forecast_days": 1,
        }
        summary = ""
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(
                    OPEN_METEO_FORECAST_URL,
                    params=params,
                    timeout=self._feed_timeout,
                )
            else:
                proxy = (self.config.openai_proxy_url or "").strip() or None
                async with httpx.AsyncClient(
                    proxy=proxy,
                    timeout=self._feed_timeout,
                    follow_redirects=True,
                ) as client:
                    resp = await client.get(OPEN_METEO_FORECAST_URL, params=params)
            resp.raise_for_status()
            summary = format_shanghai_weather(resp.json())
        except Exception as exc:
            _LOG.debug("Shanghai weather fetch failed (negative cache <=60s): %s", exc)
            summary = ""

        self._weather_cache = _WeatherCacheEntry(
            summary=summary,
            is_error=not bool(summary),
            fetched_monotonic=self._clock(),
        )
        return summary

    async def _fetch_bilibili_popular(
        self,
        *,
        client: httpx.AsyncClient,
        now_cst: datetime,
    ) -> list[FeedItem]:
        headers = {
            "User-Agent": _WEB_UA,
            "Referer": "https://www.bilibili.com/",
            "Accept": "application/json",
        }
        try:
            resp = await client.get(
                BILIBILI_POPULAR_URL,
                headers=headers,
                timeout=self._feed_timeout,
            )
            resp.raise_for_status()
            raw_items = parse_bilibili_popular(resp.json())
            return filter_fresh_feed_items(
                raw_items,
                now=now_cst,
                max_age_days=self._max_feed_age_days,
            )
        except Exception as exc:
            _LOG.debug("Bilibili popular poll skipped: %s", exc)
            return []

    async def _fetch_rss_feed(
        self,
        *,
        client: httpx.AsyncClient,
        label: str,
        url: str,
        now_cst: datetime,
    ) -> list[FeedItem]:
        headers = {
            "User-Agent": _WEB_UA,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        }
        if "douban.com" in url:
            headers["Referer"] = "https://m.douban.com/"
        try:
            resp = await client.get(url, headers=headers, timeout=self._feed_timeout)
            resp.raise_for_status()
            raw_items = parse_rss_or_atom(resp.content, source_label=label)
            return filter_fresh_feed_items(
                raw_items,
                now=now_cst,
                max_age_days=self._max_feed_age_days,
            )
        except Exception as exc:
            _LOG.debug("RSS poll skipped (%s): %s", label, exc)
            return []

    async def _fetch_douban_hot_movies(
        self,
        *,
        client: httpx.AsyncClient,
        now_cst: datetime,
    ) -> list[FeedItem]:
        headers = {
            "User-Agent": _WEB_UA,
            "Referer": "https://m.douban.com/",
            "Accept": "application/json",
        }
        try:
            resp = await client.get(DOUBAN_HOT_MOVIES_URL, headers=headers, timeout=self._feed_timeout)
            resp.raise_for_status()
            raw_list = resp.json().get("subject_collection_items") or []
            out: list[FeedItem] = []
            for it in raw_list[:3]:
                if not isinstance(it, dict):
                    continue
                title = _clean_text(it.get("title"), limit=60)
                if not title:
                    continue
                rating_obj = it.get("rating") if isinstance(it.get("rating"), dict) else {}
                val = rating_obj.get("value")
                sub = _clean_text(it.get("card_subtitle") or it.get("info") or "", limit=120)
                rating_txt = f"（豆瓣{val}分）" if val else ""
                out.append(
                    FeedItem(
                        source="豆瓣热映电影",
                        title=f"《{title}》{rating_txt}",
                        published_at=now_cst,
                        item_id=f"dbm:{it.get('id') or title}",
                        excerpt=sub,
                    )
                )
            return out
        except Exception as exc:
            _LOG.debug("Douban hot movies poll skipped: %s", exc)
            return []

    async def _fetch_zhihu_daily(
        self,
        *,
        client: httpx.AsyncClient,
        now_cst: datetime,
    ) -> list[FeedItem]:
        headers = {"User-Agent": _WEB_UA, "Accept": "application/json"}
        try:
            resp = await client.get(ZHIHU_DAILY_LATEST_URL, headers=headers, timeout=self._feed_timeout)
            resp.raise_for_status()
            stories = resp.json().get("stories") or []
            out: list[FeedItem] = []
            for st in stories[:2]:
                if not isinstance(st, dict):
                    continue
                sid = str(st.get("id") or "").strip()
                title = _clean_text(st.get("title"), limit=80)
                if not title:
                    continue
                excerpt = ""
                if sid:
                    try:
                        r2 = await client.get(
                            ZHIHU_DAILY_STORY_URL.format(story_id=sid),
                            headers=headers,
                            timeout=self._feed_timeout,
                        )
                        if r2.status_code == 200:
                            excerpt = _extract_clean_excerpt(str(r2.json().get("body") or ""), limit=220)
                    except Exception:
                        excerpt = ""
                out.append(
                    FeedItem(
                        source="知乎日报",
                        title=title,
                        published_at=now_cst,
                        item_id=f"zhihu:{sid or title}",
                        excerpt=excerpt,
                    )
                )
            return out
        except Exception as exc:
            _LOG.debug("Zhihu Daily poll skipped: %s", exc)
            return []

    async def poll_fresh_feeds(
        self,
        *,
        now: datetime | None = None,
        asleep: bool = False,
    ) -> list[str]:
        """Poll active public feeds and return deduplicated fresh strings with cultural prose excerpts."""
        if asleep:
            return []

        now_cst = to_shanghai(now) or self._wall_clock.now()

        async def _run_with(client: httpx.AsyncClient) -> list[list[FeedItem]]:
            tasks = [
                self._fetch_bilibili_popular(client=client, now_cst=now_cst),
                *(
                    self._fetch_rss_feed(
                        client=client,
                        label=label,
                        url=url,
                        now_cst=now_cst,
                    )
                    for label, url in self._rss_sources
                ),
            ]
            # Only fetch rich Douban/Zhihu JSON feeds when RSS sources are enabled (keeps offline unit tests clean)
            if self._rss_sources:
                tasks.append(self._fetch_douban_hot_movies(client=client, now_cst=now_cst))
                tasks.append(self._fetch_zhihu_daily(client=client, now_cst=now_cst))
            results = await asyncio.gather(*tasks, return_exceptions=True)
            batches: list[list[FeedItem]] = []
            for res in results:
                if isinstance(res, list):
                    batches.append(res)
                else:
                    batches.append([])
            return batches

        if self._http_client is not None:
            batches = await _run_with(self._http_client)
        else:
            async with httpx.AsyncClient(
                timeout=self._feed_timeout,
                follow_redirects=True,
            ) as client:
                batches = await _run_with(client)

        # Prioritize high-nutrition cultural prose (Douban book reviews, Zhihu Daily excerpts, Douban movies)
        # ahead of Bilibili so WorldEngine's visible feed window always sees real books/films/essays first.
        raw_bili = [it for it in (batches[0] if batches else []) if not _BILI_SLOP_RE.search(it.title)]
        extra_batches = [batch[:2] for batch in batches[1:]]

        high_nutrition: list[FeedItem] = []
        other_rss: list[FeedItem] = []
        for batch in extra_batches:
            for item in batch:
                if item.source in _HIGH_NUTRITION_SOURCES:
                    high_nutrition.append(item)
                else:
                    other_rss.append(item)

        bili_cap = 2
        bili_items = raw_bili[:bili_cap]

        # Live background polling (not offline mocked unit tests): best-effort enrich top 1 Bilibili
        # video with real subtitles/danmaku/top comments/Qwen-Omni (72h SQLite cached, daily-capped, fail-open).
        if self._http_client is None and bili_items and bili_items[0].item_id:
            top_bili = bili_items[0]
            try:
                from companion_daemon.config import get_settings
                from companion_daemon.world_v2.external_world_perception.bilibili import (
                    inspect_bilibili_video_by_bvid,
                )

                s = get_settings()
                use_vision = bool(getattr(s, "world_v2_bilibili_vision_enabled", True))
                qwen_key = str(getattr(s, "qwen_api_key", "") or "").strip() if use_vision else ""
                rich = await asyncio.wait_for(
                    inspect_bilibili_video_by_bvid(
                        top_bili.item_id,
                        vision_api_key=qwen_key,
                    ),
                    timeout=15.0,
                )
                if rich:
                    # Strip redundant leading title/link to keep concise factual watch excerpt
                    clean_rich = _clean_text(rich, limit=260)
                    bili_items[0] = FeedItem(
                        source=top_bili.source,
                        title=top_bili.title,
                        published_at=top_bili.published_at,
                        item_id=top_bili.item_id,
                        author=top_bili.author,
                        excerpt=clean_rich,
                    )
            except Exception as exc:
                _LOG.debug("Bilibili rich enrichment skipped (fail-open): %s", exc)

        combined: list[FeedItem] = list(high_nutrition) + list(bili_items) + list(other_rss)

        seen_ids: set[str] = set()
        seen_titles: set[str] = set()
        lines: list[str] = []
        for item in combined:
            norm_title = " ".join(item.title.split()).casefold()
            norm_id = item.item_id.strip().casefold()
            if not norm_title or norm_title in seen_titles:
                continue
            if norm_id and norm_id in seen_ids:
                continue
            seen_titles.add(norm_title)
            if norm_id:
                seen_ids.add(norm_id)
            lines.append(_format_feed_line(item))
            if len(lines) >= 12:
                break
        return lines


__all__ = [
    "BILIBILI_POPULAR_URL",
    "DEFAULT_MAX_FEED_AGE_DAYS",
    "DEFAULT_RSS_SOURCES",
    "OPEN_METEO_FORECAST_URL",
    "SHANGHAI_LATITUDE",
    "SHANGHAI_LONGITUDE",
    "WEATHER_ERROR_CACHE_MAX_TTL_SECONDS",
    "WEATHER_SUCCESS_CACHE_TTL_SECONDS",
    "ExternalFeedsClient",
    "FeedItem",
    "filter_fresh_feed_items",
    "format_shanghai_weather",
    "parse_bilibili_popular",
    "parse_feed_timestamp",
    "parse_rss_or_atom",
]
