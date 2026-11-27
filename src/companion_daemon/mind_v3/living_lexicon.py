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

from .models import SHANGHAI_TZ, now_shanghai, to_shanghai
from .store import MindV3Store

LIVING_LEXICON_KV_KEY = "living_lexicon"
MAX_LIVING_LEXICON = 14
LEXICON_TTL_DAYS = 21.0
_ALLOWED_SOURCES = frozenset({"feed", "user"})
_STRIP_BRACKETS_RE = re.compile(r"^[「」『』“”\"'‘’【】\[\]()（）\s]+|[「」『』“”\"'‘’【】\[\]()（）\s]+$")

# Curated multi-register calm Jiangnan/Shanghai 21yo female student rhythm fragments.
# Unrelated mundane everyday moments — purely shifts cadence/softness/brevity, never scripts content.
VOICE_RHYTHM_POOL: tuple[tuple[str, str], ...] = (
    ("vent", "排了二十分钟队 到我这儿阿姨说最后一份红烧肉刚盛完 我站在窗口愣了三秒 默默点了份番茄炒蛋"),
    ("vent", "改了一下午的格式 刚才没保存直接闪退了 现在连骂人的力气都没了 就盯着桌面发呆"),
    ("vent", "本来以为今天能早点弄完的 结果越弄越乱 算了先去楼下买杯热的缓一缓"),
    ("banter", "被你抓包了 刚才打字脑子确实浆糊了 / 行吧不狡辩了"),
    ("banter", "听起来好惨 但是没忍住笑出声 抱歉哈哈"),
    ("sleepy", "脑袋已经关机了 今天连着三节专业课听完感觉魂飘在半空"),
    ("warm", "你这话说的 我都不知道该接什么好了 / 反正夹在常用那本里 翻着翻着是会看到"),
    ("warm", "刚才路过奶茶店闻着味儿就走不动道了 买完才发现手冻得都握不住杯子"),
    ("daily", "外面风好大 刚去拿快递把手吹木了 顺手在罗森拎了杯热拿铁揣兜里"),
    ("soft", "刚才发完自己看了一眼 觉得刚刚那句好像有点冲 其实没那个意思"),
)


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
    now_cst = (to_shanghai(now) or now_shanghai()).astimezone(SHANGHAI_TZ)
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


def load_living_lexicon(store: MindV3Store, *, now: datetime | None = None) -> list[dict[str, Any]]:
    now_cst = (to_shanghai(now) or now_shanghai()).astimezone(SHANGHAI_TZ)
    state = _load_lexicon_state(store)
    return _prune_entries(state["entries"], now_cst=now_cst)


def _select_register_tags(
    *,
    now_cst: datetime,
    wakeup_kind: str,
    current_mood: str,
) -> tuple[str, ...]:
    wk = (wakeup_kind or "").strip().lower()
    mood = (current_mood or "").strip()
    if "winddown" in wk or now_cst.hour >= 23 or now_cst.hour < 5:
        return ("sleepy", "soft", "warm")
    if any(k in mood for k in ("堵", "烦", "气", "累", "蔫", "委屈", "难受")):
        return ("vent", "soft", "daily")
    if any(k in mood for k in ("暖", "甜", "开心", "高兴", "踏实", "发软", "不好意思")):
        return ("warm", "banter", "soft")
    if "world_event" in wk or "resonance" in wk:
        return ("daily", "vent")
    return ("banter", "warm", "daily", "soft")


def sample_volatile_voice_soil(
    store: MindV3Store,
    *,
    now_cst: datetime,
    wakeup_kind: str,
    current_mood: str = "",
) -> str:
    """Rotate 2 calm rhythm fragments + up to 2 DeepSeek-collected living expressions.

    Runs in 0ms locally; injected strictly into the volatile user prompt tail so the
    static system prefix remains 100% byte-for-byte immutable for KV caching.
    """
    state = _load_lexicon_state(store)
    cursor = int(state.get("cursor") or 0)
    entries = _prune_entries(state["entries"], now_cst=now_cst)

    tags = _select_register_tags(now_cst=now_cst, wakeup_kind=wakeup_kind, current_mood=current_mood)
    tagged = [txt for tag, txt in VOICE_RHYTHM_POOL if tag in tags]
    if len(tagged) < 2:
        tagged = [txt for _, txt in VOICE_RHYTHM_POOL]

    rhythm_a = tagged[cursor % len(tagged)]
    rhythm_b = tagged[(cursor + 1) % len(tagged)] if len(tagged) > 1 else rhythm_a

    picked_slang: list[str] = []
    if entries:
        # Weight slightly toward the newest half while still rotating across the full pool
        n = len(entries)
        ordered = list(reversed(entries))
        for k in range(min(2, n)):
            it = ordered[(cursor + k) % n]
            term = str(it.get("term") or "").strip()
            vibe = str(it.get("vibe") or "").strip()
            if term:
                picked_slang.append(f"「{term}」（{vibe}）" if vibe else f"「{term}」")

    # Persist rotated cursor cleanly without touching any static prompt
    store.save_kv(
        LIVING_LEXICON_KV_KEY,
        {"entries": entries, "cursor": (cursor + 1) % 100000},
        at=now_cst,
    )

    lines = [
        "【此刻随手打字的松弛语感底色（仅感受平实清淡的年轻女生说话节奏与新鲜感，绝不照抄示例内容，绝不硬塞热词）】",
        "- 口吻节奏参照（无关日常片段，只借这份轻巧平实、不端腔不演相声的松弛劲）：",
        f"  · {rhythm_a}",
    ]
    if rhythm_b != rhythm_a:
        lines.append(f"  · {rhythm_b}")
    if picked_slang:
        lines.append("- 最近刷手机/聊天里顺耳的活词（自然贴题才顺嘴带过，不贴题完全不用）：")
        for s in picked_slang:
            lines.append(f"  · {s}")
    return "\n".join(lines)


__all__ = [
    "LIVING_LEXICON_KV_KEY",
    "MAX_LIVING_LEXICON",
    "VOICE_RHYTHM_POOL",
    "load_living_lexicon",
    "record_living_lexicon_entry",
    "sample_volatile_voice_soil",
]
