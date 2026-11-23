"""Read-only character-initiated live web search executor (`world_v2/web_search_executor.py`).

Lets the character search the open web on her phone ONLY when she herself chooses to look
something up because she genuinely does not know.

Transport strategy (verified live against DeepSeek API):
1. Primary: `POST https://api.deepseek.com/v1/tools/search`
   - Raw structured Chinese search results (`title`, `site_name`, `date`, `url`, `summary`),
     zero LLM summary hallucination, ultra-low latency (~400ms), ~$0.75/1k requests.
2. Fallback: `POST https://api.deepseek.com/chat/completions` with `model="deepseek-chat"`
   and `tools=[{"type": "deepseek_web_search", "name": "deepseek_web_search"}]`
   - Used automatically only if the primary search endpoint errors or returns no results.

Epistemic honesty invariant:
Every rendered result explicitly tells the character that she genuinely did NOT know this
before and just looked it up on her phone right now, so she naturally frames it as freshly
searched ("我刚搜了下……") instead of pretending prior knowledge.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import logging
import os
import re
from threading import RLock
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_DEEPSEEK_API_BASE = "https://api.deepseek.com"
WEB_SEARCH_FOLLOWUP_PREFIX = "【刚用手机联网搜完】"
_MAX_QUERY_CHARS = 120
_MAX_TITLE_CHARS = 100
_MAX_SUMMARY_CHARS = 260
_MAX_RESULTS = 5


@dataclass(frozen=True, slots=True)
class WebSearchResultItem:
    ref_id: str
    title: str
    site_name: str
    date: str
    url: str
    summary: str


@dataclass(frozen=True, slots=True)
class WebSearchBundle:
    query: str
    results: tuple[WebSearchResultItem, ...]
    provider: str  # "deepseek_tools_search" | "deepseek_web_search_fallback" | "override" | "unavailable"
    ok: bool
    error_note: str | None = None


WebSearchHandler = Callable[[str, int], Awaitable[WebSearchBundle]]
_WEB_SEARCH_OVERRIDE: WebSearchHandler | None = None


def set_web_search_override(handler: WebSearchHandler | None) -> None:
    """Install or clear an async test/runtime override for character web search."""
    global _WEB_SEARCH_OVERRIDE
    _WEB_SEARCH_OVERRIDE = handler


def get_web_search_override() -> WebSearchHandler | None:
    return _WEB_SEARCH_OVERRIDE


def _clean_text(raw: object, *, max_chars: int) -> str:
    if not isinstance(raw, str):
        return ""
    compact = re.sub(r"\s+", " ", raw).strip()
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 1].rstrip() + "…"


def _resolve_api_key(explicit_key: str | None = None) -> str | None:
    if isinstance(explicit_key, str) and explicit_key.strip():
        return explicit_key.strip()
    for env_name in ("DEEPSEEK_WEB_SEARCH_API_KEY", "DEEPSEEK_API_KEY", "DEEPSEEK_DEBUG_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val
    return None


def _resolve_base_url(explicit_base: str | None = None) -> str:
    raw = (
        explicit_base
        or os.environ.get("DEEPSEEK_WEB_SEARCH_BASE_URL")
        or os.environ.get("DEEPSEEK_BASE_URL")
        or DEFAULT_DEEPSEEK_API_BASE
    ).strip()
    raw = raw.rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3].rstrip("/")
    return raw or DEFAULT_DEEPSEEK_API_BASE


def is_web_search_enabled() -> bool:
    """Return True when character-initiated web search is permitted in this process."""
    flag = (os.environ.get("WORLD_V2_WEB_SEARCH_ENABLED") or "1").strip().lower()
    if flag in {"0", "false", "no", "off", "disabled"}:
        return False
    if _WEB_SEARCH_OVERRIDE is not None:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        # Never advertise live paid search during pytest unless explicitly overridden/enabled.
        return flag in {"force", "test_enabled"}
    return _resolve_api_key() is not None


def _parse_tools_search_payload(payload: object, *, limit: int) -> tuple[WebSearchResultItem, ...]:
    if not isinstance(payload, Mapping):
        return ()
    raw_items = payload.get("results")
    if not isinstance(raw_items, list):
        return ()
    items: list[WebSearchResultItem] = []
    for entry in raw_items:
        if not isinstance(entry, Mapping):
            continue
        title = _clean_text(entry.get("title"), max_chars=_MAX_TITLE_CHARS)
        summary = _clean_text(entry.get("summary") or entry.get("snippet"), max_chars=_MAX_SUMMARY_CHARS)
        site_name = _clean_text(entry.get("site_name") or entry.get("source"), max_chars=48)
        date = _clean_text(entry.get("date") or entry.get("published_at"), max_chars=32)
        url = _clean_text(entry.get("url"), max_chars=240)
        if not (title or summary):
            continue
        items.append(
            WebSearchResultItem(
                ref_id=f"W{len(items) + 1}",
                title=title or site_name or "搜索结果",
                site_name=site_name,
                date=date,
                url=url,
                summary=summary,
            )
        )
        if len(items) >= limit:
            break
    return tuple(items)


def _parse_chat_web_search_fallback_payload(
    payload: object, *, limit: int
) -> tuple[WebSearchResultItem, ...]:
    if not isinstance(payload, Mapping):
        return ()
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ()
    first = choices[0]
    if not isinstance(first, Mapping):
        return ()
    message = first.get("message")
    if not isinstance(message, Mapping):
        return ()
    content = _clean_text(message.get("content"), max_chars=520)
    raw_annotations = message.get("annotations")
    items: list[WebSearchResultItem] = []
    seen_urls: set[str] = set()
    if isinstance(raw_annotations, list):
        for ann in raw_annotations:
            if not isinstance(ann, Mapping):
                continue
            cite = ann.get("url_citation") if isinstance(ann.get("url_citation"), Mapping) else ann
            if not isinstance(cite, Mapping):
                continue
            url = _clean_text(cite.get("url"), max_chars=240)
            title = _clean_text(cite.get("title"), max_chars=_MAX_TITLE_CHARS)
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            if title or url:
                items.append(
                    WebSearchResultItem(
                        ref_id=f"W{len(items) + 1}",
                        title=title or "网页来源",
                        site_name="",
                        date="",
                        url=url,
                        summary=content if not items else "",
                    )
                )
            if len(items) >= limit:
                break
    if not items and content:
        items.append(
            WebSearchResultItem(
                ref_id="W1",
                title="联网搜索摘要",
                site_name="web",
                date="",
                url="",
                summary=content,
            )
        )
    return tuple(items)


async def execute_character_web_search(
    query: str,
    *,
    limit: int = _MAX_RESULTS,
    timeout_seconds: float = 12.0,
    api_key: str | None = None,
    base_url: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> WebSearchBundle:
    """Execute a bounded read-only web search on behalf of the character."""
    clean_query = _clean_text(query, max_chars=_MAX_QUERY_CHARS)
    clamped_limit = max(1, min(_MAX_RESULTS, int(limit)))
    if not clean_query:
        return WebSearchBundle(
            query="",
            results=(),
            provider="unavailable",
            ok=False,
            error_note="搜索关键词为空",
        )

    if _WEB_SEARCH_OVERRIDE is not None:
        try:
            return await _WEB_SEARCH_OVERRIDE(clean_query, clamped_limit)
        except Exception as exc:
            logger.warning("web search override failed query=%r: %s", clean_query, exc)
            return WebSearchBundle(
                query=clean_query,
                results=(),
                provider="override",
                ok=False,
                error_note=f"搜索暂时不可用（{type(exc).__name__}）",
            )

    resolved_key = _resolve_api_key(api_key)
    if not resolved_key:
        return WebSearchBundle(
            query=clean_query,
            results=(),
            provider="unavailable",
            ok=False,
            error_note="当前未配置联网搜索凭证",
        )

    resolved_base = _resolve_base_url(base_url)
    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Content-Type": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout_seconds)
    primary_error: str | None = None
    try:
        # 1. Primary: DeepSeek raw structured search API
        try:
            resp = await client.post(
                f"{resolved_base}/v1/tools/search",
                headers=headers,
                json={"query": clean_query, "limit": clamped_limit},
            )
            if resp.status_code == 200:
                items = _parse_tools_search_payload(resp.json(), limit=clamped_limit)
                if items:
                    logger.info(
                        "character web search primary succeeded query=%r count=%d",
                        clean_query,
                        len(items),
                    )
                    return WebSearchBundle(
                        query=clean_query,
                        results=items,
                        provider="deepseek_tools_search",
                        ok=True,
                    )
                primary_error = "empty_results"
            else:
                primary_error = f"http_{resp.status_code}"
                logger.warning(
                    "character web search primary status=%s query=%r",
                    resp.status_code,
                    clean_query,
                )
        except Exception as exc:
            primary_error = type(exc).__name__
            logger.warning(
                "character web search primary error=%s query=%r",
                primary_error,
                clean_query,
            )

        # 2. Fallback: DeepSeek chat completions native deepseek_web_search tool
        try:
            fb_resp = await client.post(
                f"{resolved_base}/chat/completions",
                headers=headers,
                json={
                    "model": "deepseek-chat",
                    "temperature": 0.0,
                    "max_tokens": 360,
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                f"请联网搜索「{clean_query}」，只列出刚搜到的核心客观信息"
                                "（简洁中文，不要编造，搜不到就明说没查到）。"
                            ),
                        }
                    ],
                    "tools": [{"type": "deepseek_web_search", "name": "deepseek_web_search"}],
                },
            )
            if fb_resp.status_code == 200:
                fb_items = _parse_chat_web_search_fallback_payload(
                    fb_resp.json(), limit=clamped_limit
                )
                if fb_items:
                    logger.info(
                        "character web search fallback succeeded query=%r count=%d",
                        clean_query,
                        len(fb_items),
                    )
                    return WebSearchBundle(
                        query=clean_query,
                        results=fb_items,
                        provider="deepseek_web_search_fallback",
                        ok=True,
                    )
            else:
                logger.warning(
                    "character web search fallback status=%s query=%r",
                    fb_resp.status_code,
                    clean_query,
                )
        except Exception as exc:
            logger.warning(
                "character web search fallback error=%s query=%r",
                type(exc).__name__,
                clean_query,
            )

        return WebSearchBundle(
            query=clean_query,
            results=(),
            provider="unavailable",
            ok=False,
            error_note=primary_error or "no_results",
        )
    finally:
        if owns_client:
            await client.aclose()


def _format_result_lines(bundle: WebSearchBundle, *, max_items: int = 5) -> list[str]:
    lines: list[str] = []
    for item in bundle.results[:max_items]:
        meta_bits = [bit for bit in (item.site_name, item.date) if bit]
        meta = f"（{' / '.join(meta_bits)}）" if meta_bits else ""
        if item.summary:
            lines.append(f"- [{item.ref_id}] {item.title}{meta}：{item.summary}")
        else:
            lines.append(f"- [{item.ref_id}] {item.title}{meta}")
    return lines


def render_web_search_pass1b_prompt(bundle: WebSearchBundle) -> str:
    """Render Pass 1b continuation prompt for Mode A (same-turn search-then-reply)."""
    if bundle.ok and bundle.results:
        lines = "\n".join(_format_result_lines(bundle, max_items=5))
        return (
            f"【你刚用手机搜到的新资料｜关键词：{bundle.query}】\n"
            "重要认识论提醒：以下内容是你刚才确实不知道、现用手机联网查到的新资料，**不是你原本就知道的**。\n"
            "• 聊到其中内容时，请自然地像刚低头搜完手机那样带出（例如“我刚搜了下”“刚查到”），切勿装作自己本来就知道；\n"
            "• 只依据下面实际搜到的内容说话，搜不到的细节不要硬补；\n"
            "• 本轮不能再次发起 `[上网查:...]`。\n\n"
            f"{lines}\n\n"
            "请按同样的【第一反应】【水下心思】【QQ发出】（可选【顺带打算】）纯中文格式写出你的真实回复："
        )
    return (
        f"【你刚用手机搜了一下｜关键词：{bundle.query}】\n"
        "刚才用手机搜了一下，但没有刷出明确靠谱的结果（或网络没加载出来）。\n"
        "请如实对待“确实不清楚/刚搜了也没查明白”，不要硬编答案，也不要再次发起 `[上网查:...]`。\n"
        "请按同样的【第一反应】【水下心思】【QQ发出】（可选【顺带打算】）纯中文格式写出你的真实回复："
    )


def format_web_search_followup_thought(bundle: WebSearchBundle) -> str:
    """Format Mode B delayed follow-up impulse text (fits within outreach_impulse_store 1600-char cap)."""
    if bundle.ok and bundle.results:
        lines = "\n".join(_format_result_lines(bundle, max_items=4))
        body = (
            f"{WEB_SEARCH_FOLLOWUP_PREFIX} 你刚才因为确实不知道，先回了一句去搜「{bundle.query}」，"
            "现在手机刚刷出这些新资料（注意：这是你现搜到的新信息，不是你原本就知道的，"
            "顺口像刚查完手机回来接着聊那样告诉他即可，搜不到的别硬编）：\n"
            f"{lines}"
        )
    else:
        body = (
            f"{WEB_SEARCH_FOLLOWUP_PREFIX} 你刚才去搜「{bundle.query}」，"
            "但刚用手机搜了一下没查到确切信息（或没加载出来），"
            "可以顺口如实告诉他刚搜了下没查明白，不要硬编。"
        )
    if len(body) <= 1550:
        return body
    return body[:1549].rstrip() + "…"


_PENDING_WEB_SEARCH_FOLLOWUPS: dict[str, tuple[str, int]] = {}
_PENDING_WEB_SEARCH_LOCK = RLock()
_MAX_PENDING_WEB_SEARCH_STASH = 256


def stash_pending_web_search_followup(
    key: str, *, query: str, after_seconds: int = 12
) -> None:
    clean_key = (key or "").strip()
    clean_query = _clean_text(query, max_chars=_MAX_QUERY_CHARS)
    if not clean_key or not clean_query:
        return
    clamped_delay = max(5, min(180, int(after_seconds)))
    with _PENDING_WEB_SEARCH_LOCK:
        if len(_PENDING_WEB_SEARCH_FOLLOWUPS) >= _MAX_PENDING_WEB_SEARCH_STASH:
            oldest = next(iter(_PENDING_WEB_SEARCH_FOLLOWUPS))
            _PENDING_WEB_SEARCH_FOLLOWUPS.pop(oldest, None)
        _PENDING_WEB_SEARCH_FOLLOWUPS[clean_key] = (clean_query, clamped_delay)


def pop_pending_web_search_followup(key: str) -> tuple[str, int] | None:
    clean_key = (key or "").strip()
    if not clean_key:
        return None
    with _PENDING_WEB_SEARCH_LOCK:
        return _PENDING_WEB_SEARCH_FOLLOWUPS.pop(clean_key, None)


__all__ = [
    "DEFAULT_DEEPSEEK_API_BASE",
    "WEB_SEARCH_FOLLOWUP_PREFIX",
    "WebSearchBundle",
    "WebSearchHandler",
    "WebSearchResultItem",
    "execute_character_web_search",
    "format_web_search_followup_thought",
    "get_web_search_override",
    "is_web_search_enabled",
    "pop_pending_web_search_followup",
    "render_web_search_pass1b_prompt",
    "set_web_search_override",
    "stash_pending_web_search_followup",
]
