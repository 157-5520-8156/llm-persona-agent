"""Mind v3 — Single-Direction Living Lexicon & Volatile-Tail Rotating Voice Soil.

Inspired by MaiBot's expression-learner anti-self-echo invariant and fast-mode weighted sampling,
adapted cleanly to Mind v3's Brain-in-a-Vat architecture:
- ZERO new SQLite tables (stored inside existing `kv_state` under key `"living_lexicon"`).
- ZERO static-prefix mutation (injected strictly in the volatile tail -> preserves 90%+ KV cache).
- ZERO agency override & ZERO hardcoded ban-words / scenario scripts.
- STRICT anti-self-echo invariant: ONLY accepts terms from external feeds (`source="feed"`) or
  the counterpart's real messages (`source="user"`), NEVER from the character's own output!
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

from .clock import Clock, resolve_clock
from .models import SHANGHAI_TZ, to_shanghai
from .store import MindV3Store

LIVING_LEXICON_KV_KEY = "living_lexicon"
MAX_LIVING_LEXICON = 14
LEXICON_TTL_DAYS = 21.0
_ALLOWED_SOURCES = frozenset({"feed", "user"})
_STRIP_BRACKETS_RE = re.compile(r"^[「」『』“”\"'‘’【】\[\]()（）\s]+|[「」『』“”\"'‘’【】\[\]()（）\s]+$")


def _clean_term(raw: Any) -> str:
    s = _STRIP_BRACKETS_RE.sub("", str(raw or "").strip())
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _load_lexicon_state(store: MindV3Store) -> dict[str, Any]:
    raw = store.load_kv(LIVING_LEXICON_KV_KEY)
    if isinstance(raw, dict):
        entries = raw.get("entries")
        cursor = int(raw.get("cursor") or 0)
        return {
            "entries": list(entries) if isinstance(entries, list) else [],
            "cursor": cursor,
        }
    return {"entries": [], "cursor": 0}


def _prune_entries(entries: list[Any], *, now_cst: datetime) -> list[dict[str, Any]]:
    cutoff = now_cst - timedelta(days=LEXICON_TTL_DAYS)
    cleaned: list[dict[str, Any]] = []
    seen_terms: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        term = _clean_term(item.get("term"))
        source = str(item.get("source") or "").strip().lower()
        if not term or len(term) < 2 or len(term) > 14 or source not in _ALLOWED_SOURCES:
            continue
        added = to_shanghai(item.get("added_at")) or now_cst
        if added < cutoff:
            continue
        key = term.lower()
        if key in seen_terms:
            continue
        seen_terms.add(key)
        cleaned.append(
            {
                "term": term,
                "vibe": str(item.get("vibe") or "").strip()[:24],
                "source": source,
                "added_at": added.isoformat(),
            }
        )
    return cleaned[-MAX_LIVING_LEXICON:]


def record_living_lexicon_entry(
    store: MindV3Store,
    *,
    term: str,
    vibe: str = "",
    source: str = "feed",
    now: datetime | None = None,
    clock: Clock | None = None,
) -> bool:
    """Persist one persona-filtered expression from external feed or counterpart speech.

    Strictly rejects `source="self"` (anti-self-echo invariant).
    """
    src = (source or "").strip().lower()
    if src not in _ALLOWED_SOURCES:
        return False
    clean = _clean_term(term)
    if len(clean) < 2 or len(clean) > 14:
        return False
    now_cst = (to_shanghai(now) or resolve_clock(clock).now()).astimezone(SHANGHAI_TZ)
    state = _load_lexicon_state(store)
    entries = _prune_entries(state["entries"], now_cst=now_cst)
    # Refresh in-place if term already exists; otherwise append
    entries = [e for e in entries if e["term"].lower() != clean.lower()]
    entries.append(
        {
            "term": clean,
            "vibe": str(vibe or "").strip()[:24],
            "source": src,
            "added_at": now_cst.isoformat(),
        }
    )
    entries = entries[-MAX_LIVING_LEXICON:]
    store.save_kv(
        LIVING_LEXICON_KV_KEY,
        {"entries": entries, "cursor": int(state.get("cursor") or 0)},
        at=now_cst,
    )
    return True


def load_living_lexicon(
    store: MindV3Store,
    *,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> list[dict[str, Any]]:
    now_cst = (to_shanghai(now) or resolve_clock(clock).now()).astimezone(SHANGHAI_TZ)
    state = _load_lexicon_state(store)
    return _prune_entries(state["entries"], now_cst=now_cst)


def sample_volatile_voice_soil(
    store: MindV3Store,
    *,
    now_cst: datetime,
    wakeup_kind: str,
    current_mood: str = "",
) -> str:
    """Rotate up to 1 real externally/user-collected living expression into the volatile tail.

    Deliberately omits static canned sentence templates (which small/mid models tend to copy
    verbatim out of context) so ONLY genuinely encountered living slang enters the tail, and
    returns `""` when the lexicon is empty (maximizing KV cache cleanliness).
    """
    _ = (wakeup_kind, current_mood)
    state = _load_lexicon_state(store)
    cursor = int(state.get("cursor") or 0)
    entries = _prune_entries(state["entries"], now_cst=now_cst)
    if not entries:
        return ""

    ordered = list(reversed(entries))
    it = ordered[cursor % len(ordered)]
    term = str(it.get("term") or "").strip()
    vibe = str(it.get("vibe") or "").strip()
    store.save_kv(
        LIVING_LEXICON_KV_KEY,
        {"entries": entries, "cursor": (cursor + 1) % 100000},
        at=now_cst,
    )
    if not term:
        return ""
    item_str = f"「{term}」（{vibe}）" if vibe else f"「{term}」"
    return f"【最近顺耳的活词（贴题才顺嘴用，不硬塞）】\n- {item_str}"


__all__ = [
    "LIVING_LEXICON_KV_KEY",
    "MAX_LIVING_LEXICON",
    "load_living_lexicon",
    "record_living_lexicon_entry",
    "sample_volatile_voice_soil",
]
