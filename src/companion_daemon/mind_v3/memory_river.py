"""Mind v3 — Ring 1 Memory River (20-Year Autobiographical Atlas, BGE-M3 1024d, Ebbinghaus Fading & ToM).

Key invariants:
- Mounts the 9-arc core autobiographical spine (`autobiographical_traces.format_autobiographical_trace_block(include_standalone=False)`)
  into the static KV-cacheable prefix while keeping all 261+ detailed episodes searchable in `self.prehistory`.
- Reads prehistory documents & 1024-dim BGE-M3 vectors from `config.prehistory_db_path` STRICTLY
  read-only (`?mode=ro`). NEVER writes to `data/companion.epoch2.sqlite`.
- ZERO 8-predicate fact whitelist: every episodic memory / counterpart fact / self detail is stored
  and recalled freely via hybrid 6D CCRT resonance + 1024d BGE-M3 cosine + CJK morphological bigrams.
- Exact hour/minute `prospective_countdown_cues(now)` within [-6h, +48h] so models never confuse
  upcoming events (e.g. 14:10 vs 15:00) with already-occurred events.
- Pure 3-tier Ebbinghaus presentation fading (`<=7d` clear / `8-30d` gist / `>30d` hazy) on read
  without mutating underlying records.
- Pure Theory-of-Mind `detect_prior_knowledge_mismatch()` against memories whose `known_by` lacks `"user"`.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

import httpx

from companion_daemon.world_v2 import autobiographical_traces as at

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .models import SHANGHAI_TZ, EpisodicMemory, to_shanghai
from .store import MindV3Store

# MemR3 low-information filler gate (skips BGE/recall noise on empty acknowledgements)
_LOW_INFO_RE = re.compile(
    r"^[\s嗯哦啊哈呀呢嘛嘿哟行好吧okOK好的收到哈哈嘿嘿笑死无语\.,!！?？~～…]+$"
)
_CJK_PARTICLES_RE = re.compile(r"[的了着过吧呢嘛呀啊哦嗯哈就都也还又在把被让给和与跟]")
_CLAUSE_SPLIT_RE = re.compile(r"[，。！？?!；;\n]+")
_PREHISTORY_SPLIT_RE = re.compile(
    r"[^\u4e00-\u9fffA-Za-z0-9]+|[的了着过吧呢嘛呀啊哦嗯哈就都也还又在把被让给和与跟]+"
)
# Pure universal Chinese function/discourse/deictic/time bigrams (ZERO character/domain words).
# Filtered when computing cross-genre prehistory lexical overlap so filler matches like
# "自己/出来/刚才/觉得/一下/今天" never bypass the BGE-M3 dense floor.
_PREHISTORY_STOP_BIGRAMS: frozenset[str] = frozenset(
    {
        "自己", "我们", "你们", "他们", "她们", "大家", "别人", "人家", "对方",
        "这个", "那个", "这些", "那些", "什么", "怎么", "怎样", "哪里", "哪儿",
        "这样", "那样", "这么", "那么", "一下", "一点", "一些", "一种", "一个",
        "两个", "几个", "很多", "不少", "特别", "非常", "其实", "确实", "真的",
        "真是", "就是", "不是", "也是", "还是", "都是", "只是", "但是", "不过",
        "可是", "因为", "所以", "如果", "虽然", "然后", "接着", "后来", "以后",
        "以前", "之前", "之后", "刚才", "刚刚", "现在", "目前", "已经", "曾经",
        "一直", "总是", "永远", "从来", "本来", "原来", "可能", "可以", "应该",
        "需要", "必须", "觉得", "感觉", "以为", "知道", "记得", "发现", "看见",
        "看到", "看着", "听见", "听到", "出来", "进去", "回来", "回去", "起来",
        "下去", "过来", "过去", "上去", "下来", "直接", "顺便", "顺手", "随便",
        "干脆", "反正", "毕竟", "大概", "也许", "好像", "似乎", "有点", "有些",
        "没有", "没啥", "没事", "不能", "不会", "不想", "不用", "不准", "不要",
        "不错", "很好", "挺好", "还好", "好的", "行吧", "今天", "明天", "昨天",
        "今晚", "昨晚", "明晚", "早上", "上午", "中午", "下午", "晚上", "夜里",
        "半夜", "周末", "上周", "下周", "最近", "前阵", "那阵", "那天", "那会",
        "当时", "时候", "时间", "一看", "一听", "一想", "一说", "说起", "说到",
        "说道", "说是", "说了", "一起", "一边", "一面", "一样", "一般", "突然",
        "忽然", "居然", "竟然", "明明", "偏偏", "干嘛", "为啥", "稍微",
        "倒不", "反而", "而且", "或者", "要是", "就算", "哪怕",
    }
)
_PREHISTORY_STOP_RE = re.compile(
    "|".join(sorted((re.escape(w) for w in _PREHISTORY_STOP_BIGRAMS), key=len, reverse=True))
)
_PRIVATE_PROJECTION_MARKERS = ("私下未提", "私下发生", "私下经历", "对方按理不知情")
_PROMPT_META_TAG_RE = re.compile(
    r"^(?:-\s*)?(?:\[[^\]]{1,36}\]\s*|(?:【[^】]{1,24}】|（[^）]{1,24}）)\s*)+"
)
_PROMPT_TRAILING_META_RE = re.compile(r"(?:\s*（私下[^）]{1,24}）)+$")
_REL_DATE_ANCHOR_RE = re.compile(
    r"("
    r"大后天"
    r"|明早|明晚|明日|今早|今晚|后早|后晚"
    r"|(?<![如古当现])今天(?!气|天气)"
    r"|(?<!清)明天(?!气|天气)"
    r"|(?<![大然以之午雨饭课温学完先后])后天(?![气天黑亮暗晴冷热暖色变性然赋]|努力|培养|养成|形成|习得|(?:都|快|已|已经)[黑亮暗冷热])"
    r")"
    r"(?!\s*[（(]\s*\d{1,2}[-月/]\d{1,2})"
)


def anchor_relative_dates(
    text: str,
    ref_now: datetime | None,
    *,
    clock: Clock | None = None,
) -> str:
    """Attach concrete calendar `(MM-DD)` right after relative day words on write so tomorrow never rots across days."""
    s = (text or "").strip()
    if not s or not _REL_DATE_ANCHOR_RE.search(s):
        return s
    base = (to_shanghai(ref_now) or resolve_clock(clock).now()).date()
    offsets = {
        "今天": 0,
        "今早": 0,
        "今晚": 0,
        "明天": 1,
        "明早": 1,
        "明晚": 1,
        "明日": 1,
        "后天": 2,
        "后早": 2,
        "后晚": 2,
        "大后天": 3,
    }

    def _repl(m: re.Match[str]) -> str:
        tok = m.group(1)
        dt = base + timedelta(days=offsets.get(tok, 0))
        return f"{tok}（{dt.strftime('%m-%d')}）"

    return _REL_DATE_ANCHOR_RE.sub(_repl, s)


_NON_ANCHORED_MEMORY_KINDS = frozenset(
    {"prehistory", "idioculture", "semantic_repertoire", "life_chapter"}
)


def _anchor_if_episodic(
    text: str,
    *,
    kind: str,
    ref_now: datetime | None,
    clock: Clock | None = None,
) -> str:
    """Anchor relative calendar words on event-level writes while leaving evergreen/prehistory schemas intact."""
    s = (text or "").strip()
    if not s or (kind or "").strip() in _NON_ANCHORED_MEMORY_KINDS:
        return s
    return anchor_relative_dates(s, ref_now, clock=clock)

# Legacy v2 tool-call instruction embedded in autobiographical_traces._HEADER (strip in v3)
_LEGACY_V2_ATLAS_SENTENCE = (
    '仅在 my_stance 暗想而未说出口的往事切勿写入 world_claims；'
    '若要讲出未在本轮 citable_memory_shortcuts 出现的往事，先用 result_kind="recall" 检索以获取 [Sxx] 引用：'
)

# Chinese prospective time parsing patterns
_ZH_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "兩": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_PAST_ONLY_RE = re.compile(r"(?:昨天|昨晚|前天|大前天|上周|上礼拜|上个月|去年|那天|刚才|刚刚|之前)")
_EXPLICIT_DATE_RE = re.compile(r"(?:(?P<year>\d{4})年)?(?P<month>\d{1,2})月(?P<day>\d{1,2})[日号]")
_REL_DAY_RE = re.compile(
    r"(?P<day>大后天|后天|后晚|后早|后日|明天|明晚|明早|明日|今天|今晚|今早|今日)"
)
_PERIOD_RE = re.compile(
    r"(?P<period>凌晨|半夜|清晨|早晨|早上|上午|中午|午后|下午|傍晚|晚上|夜里|今晚|明晚|后晚|今早|明早|后早)"
)
_COLON_TIME_RE = re.compile(
    r"(?P<period>凌晨|半夜|清晨|早晨|早上|上午|中午|午后|下午|傍晚|晚上|夜里|今晚|明晚|后晚|今早|明早|后早)?"
    r"\s*(?P<hour>\d{1,2})[:：](?P<minute>\d{2})"
)
_ZH_OR_ARABIC_NUM = r"(?:\d{1,2}|[零〇一二两兩三四五六七八九十]{1,3})"
_DIAN_TIME_RE = re.compile(
    r"(?P<period>凌晨|半夜|清晨|早晨|早上|上午|中午|午后|下午|傍晚|晚上|夜里|今晚|明晚|后晚|今早|明早|后早)?"
    rf"\s*(?P<hour>{_ZH_OR_ARABIC_NUM})点(?:钟)?"
    rf"(?P<min_part>半|一刻|三刻|(?:{_ZH_OR_ARABIC_NUM})分?)?"
)


def _cjk_bigrams(text: str) -> set[str]:
    clean = _CJK_PARTICLES_RE.sub("", re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text.lower()))
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _prehistory_content_bigrams(text: str) -> set[str]:
    """Extract content-bearing bigrams by splitting on punctuation/whitespace/particles and
    universal stop-words (never gluing bridge bigrams across boundaries or adjacent stop-words)."""
    out: set[str] = set()
    for seg in _PREHISTORY_SPLIT_RE.split((text or "").lower()):
        if len(seg) < 2:
            continue
        for sub in _PREHISTORY_STOP_RE.split(seg):
            if len(sub) < 2:
                continue
            for i in range(len(sub) - 1):
                bg = sub[i : i + 2]
                if bg not in _PREHISTORY_STOP_BIGRAMS:
                    out.add(bg)
    return out


def has_private_projection_marker(text: str) -> bool:
    """Return True if a rendered prompt line or text carries explicit non-shared/private markers."""
    s = str(text or "")
    return any(tok in s for tok in _PRIVATE_PROJECTION_MARKERS)


def strip_prompt_line_tags(line: str) -> str:
    """Strip leading timestamp/category brackets and trailing epistemic meta tags from prompt lines."""
    s = _PROMPT_META_TAG_RE.sub("", (line or "").strip()).strip()
    return _PROMPT_TRAILING_META_RE.sub("", s).strip()


_CJK_NOISE_RE = re.compile(r"[的了着过吧呢嘛呀啊哦嗯哈就都也还又在把被让给和与跟\s，。！？?!；;、]")
_GENERIC_TEMPORAL_BIGRAMS = frozenset(
    {
        "今天", "明天", "后天", "昨天", "上午", "下午", "中午", "早上", "晚上",
        "傍晚", "凌晨", "大概", "小时", "一起", "待会", "会儿", "原定", "时间",
        "开始", "还没", "安排", "左右", "时候", "记挂",
    }
)
_TEMPORAL_COMPOUND_BOUNDARY_RE = re.compile(
    r"(今天|明天|昨天|前天|后天)(?=(?:早上|早晨|上午|中午|下午|傍晚|晚上|夜里|凌晨))"
)
_THOUGHT_LEX_MIN = 0.32
_THOUGHT_DUP_LEX_MIN = 0.42
_UNDERCURRENT_LEX_MIN = 0.28
_THOUGHT_BGE_WITH_BIGRAM_MIN = 0.74
_THOUGHT_BGE_STRONG_MIN = 0.80
_UNDERCURRENT_BGE_MIN = 0.72


def thought_bigrams(text: str) -> set[str]:
    clean = _CJK_NOISE_RE.sub("", text or "")
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def bigram_overlap_ratio(ba: set[str], bb: set[str]) -> tuple[int, float]:
    if not ba or not bb:
        return 0, 0.0
    shared = len(ba & bb)
    return shared, shared / max(1, min(len(ba), len(bb)))


def is_near_duplicate_thought(a: str, b: str) -> bool:
    if a == b or a in b or b in a:
        return True
    _, overlap = bigram_overlap_ratio(thought_bigrams(a), thought_bigrams(b))
    return overlap >= _THOUGHT_DUP_LEX_MIN


def resolution_cue_bigrams(text: str) -> set[str]:
    segmented = _TEMPORAL_COMPOUND_BOUNDARY_RE.sub(r"\1 ", text or "")
    out: set[str] = set()
    for part in segmented.split():
        out.update(thought_bigrams(part))
    return out


def matches_resolution_cue(
    target: str,
    cue: str,
    *,
    target_emb: list[float] | None = None,
    cue_emb: list[float] | None = None,
    min_lex: float | None = None,
) -> bool:
    """Match resolved cues via substring, bigram paraphrase overlap, or BGE cosine."""
    tgt = (target or "").strip()
    kw = (cue or "").strip()
    if not tgt or not kw:
        return False
    clean_tgt = strip_prompt_line_tags(tgt) or tgt
    clean_kw = strip_prompt_line_tags(kw) or kw
    if clean_kw in tgt or clean_kw in clean_tgt or (len(clean_tgt) >= 4 and clean_tgt in clean_kw):
        return True
    t_bi = resolution_cue_bigrams(clean_tgt)
    k_bi = resolution_cue_bigrams(clean_kw)
    shared_set = (t_bi & k_bi) if (t_bi and k_bi) else set()
    shared = len(shared_set)
    non_generic_shared = any(bg not in _GENERIC_TEMPORAL_BIGRAMS for bg in shared_set)
    lex_floor = _UNDERCURRENT_LEX_MIN if min_lex is None else min_lex
    if shared >= 2 and non_generic_shared:
        overlap = shared / max(1, min(len(t_bi), len(k_bi)))
        if overlap >= lex_floor:
            return True
    if (
        non_generic_shared
        and target_emb is not None
        and cue_emb is not None
        and len(target_emb) == len(cue_emb)
        and _cosine(target_emb, cue_emb) >= _THOUGHT_BGE_WITH_BIGRAM_MIN
    ):
        return True
    return False


async def filter_unresolved_by_cues(
    items: list[str],
    cues: list[str],
    *,
    embed_fn: Any | None = None,
) -> list[str]:
    """Drop items matched by resolution cues (substring, bigram paraphrase, or lazy BGE)."""
    clean_cues = [str(c or "").strip() for c in (cues or ()) if str(c or "").strip()]
    if not items or not clean_cues:
        return list(items)
    kept_sync = [
        item for item in items if not any(matches_resolution_cue(item, cue) for cue in clean_cues)
    ]
    if not kept_sync or embed_fn is None:
        return kept_sync
    cue_embs: dict[str, list[float] | None] = {}
    for cue in clean_cues:
        if len(cue) < 2:
            cue_embs[cue] = None
            continue
        try:
            cue_embs[cue] = await embed_fn(cue)
        except Exception:
            cue_embs[cue] = None
    if not any(cue_embs.values()):
        return kept_sync
    item_embs: dict[str, list[float] | None] = {}
    kept_final: list[str] = []
    for item in kept_sync:
        if item not in item_embs:
            try:
                item_embs[item] = await embed_fn(strip_prompt_line_tags(item) or item)
            except Exception:
                item_embs[item] = None
        t_emb = item_embs[item]
        if any(
            matches_resolution_cue(item, cue, target_emb=t_emb, cue_emb=cue_embs.get(cue))
            for cue in clean_cues
        ):
            continue
        kept_final.append(item)
    return kept_final


def _prospective_query_bounds(now_cst: datetime) -> tuple[datetime, datetime]:
    return now_cst - timedelta(hours=6), now_cst + timedelta(hours=48)


def asymmetric_content_covered(
    candidate: str,
    ref_bi: set[str],
    ref_clean_texts: list[str] | tuple[str, ...] = (),
    *,
    min_shared: int = 6,
    min_ratio: float = 0.50,
) -> bool:
    """Asymmetric content coverage using ONLY candidate content bigram count as denominator.

    Never uses `min(len(cand_bi), len(ref_bi))`, so a short spoken remark can never mask a
    longer private anchor, memory, or prehistory block. Requires `min_shared` bigrams so
    shared proper nouns alone (e.g. '嘉兴老街书店') never cross-suppress unrelated entries.
    """
    clean = strip_prompt_line_tags(candidate)
    if len(clean) < 4:
        return False
    for ref_txt in ref_clean_texts:
        if not ref_txt:
            continue
        if (
            clean == ref_txt
            or clean in ref_txt
            or (len(ref_txt) >= 8 and len(clean) <= len(ref_txt) * 1.4 and ref_txt in clean)
        ):
            return True
    if not ref_bi:
        return False
    cand_bi = _prehistory_content_bigrams(clean)
    if not cand_bi:
        return False
    shared = len(cand_bi & ref_bi)
    return shared >= min_shared and (shared / len(cand_bi)) >= min_ratio


def semantic_content_covered(
    candidate: str,
    ref_bi: set[str],
    ref_clean_texts: list[str] | tuple[str, ...] = (),
) -> bool:
    """Clause-aware asymmetric coverage check for condensed `semantic_repertoire`/`idioculture` views.

    Uses ONLY candidate/clause bigram counts as denominator (NEVER `min()`), catching 60-110
    char views discussed via paraphrased clauses without letting short remarks mask longer secrets.
    """
    if asymmetric_content_covered(candidate, ref_bi, ref_clean_texts):
        return True
    if not ref_bi:
        return False
    clean = strip_prompt_line_tags(candidate)
    cand_bi = _prehistory_content_bigrams(clean)
    if not cand_bi:
        return False
    shared = len(cand_bi & ref_bi)
    if shared >= 9 and (shared * 4) >= len(cand_bi):
        return True
    for clause in _CLAUSE_SPLIT_RE.split(clean):
        cl_clean = clause.strip()
        if len(cl_clean) < 8:
            continue
        if asymmetric_content_covered(cl_clean, ref_bi, ref_clean_texts):
            return True
    return False


_CAL_DENSE_ONLY_FLOOR = 0.58
_CAL_LOW_BW_DENSE_ONLY_FLOOR = 0.68
_CAL_FUSED_FLOOR = 0.52
_CAL_LOW_BW_FUSED_FLOOR = 0.60
_CAL_LEX_DENSE_FLOOR = 0.50
_CAL_LOW_BW_LEX_DENSE_FLOOR = 0.60
_CAL_CONTENT_LEX_FLOOR = 0.35
_CAL_LOW_BW_CONTENT_LEX_FLOOR = 0.45
_CAL_SHORT_LEX_FLOOR = 0.33
_CAL_SHORT_DENSE_FLOOR = 0.54
_CAL_EPISODIC_BASE_FLOOR = 0.36
_CAL_STRONG_LEX_FLOOR = 0.25
_CAL_SEMANTIC_STRONG_LEX_DENSE_FLOOR = 0.45
_CAL_OFFLINE_LEX_FLOOR = 0.16
_CAL_LOW_BW_OFFLINE_LEX_FLOOR = 0.30


def _passes_calibrated_relevance_gate(
    *,
    kind: str,
    has_dense: bool,
    dense: float,
    lex: float,
    base_rel: float,
    content_ov: int = 0,
    content_lex: float = 0.0,
    q_cbi_len: int = 0,
    low_bandwidth: bool = False,
) -> bool:
    """Unified relevance gate aligned across prehistory and runtime semantic/episodic memories."""
    if kind == "prehistory":
        if not has_dense:
            return lex >= (_CAL_LOW_BW_OFFLINE_LEX_FLOOR if low_bandwidth else _CAL_OFFLINE_LEX_FLOOR)
        dense_floor = _CAL_LOW_BW_DENSE_ONLY_FLOOR if low_bandwidth else _CAL_DENSE_ONLY_FLOOR
        fused_floor = _CAL_LOW_BW_FUSED_FLOOR if low_bandwidth else _CAL_FUSED_FLOOR
        lex_dense_floor = _CAL_LOW_BW_LEX_DENSE_FLOOR if low_bandwidth else _CAL_LEX_DENSE_FLOOR
        content_lex_floor = _CAL_LOW_BW_CONTENT_LEX_FLOOR if low_bandwidth else _CAL_CONTENT_LEX_FLOOR
        return (
            dense >= dense_floor
            or (base_rel >= fused_floor and dense >= lex_dense_floor and content_ov >= 1)
            or ((not low_bandwidth) and content_ov >= 2 and dense >= lex_dense_floor)
            or (content_lex >= content_lex_floor and content_ov >= 3 and dense >= lex_dense_floor)
            or (
                (not low_bandwidth)
                and 1 <= q_cbi_len <= 4
                and content_ov >= 1
                and content_lex >= _CAL_SHORT_LEX_FLOOR
                and dense >= _CAL_SHORT_DENSE_FLOOR
            )
        )
    if kind in {"semantic_repertoire", "idioculture"}:
        if not has_dense:
            return lex >= _CAL_OFFLINE_LEX_FLOOR
        return (
            dense >= _CAL_DENSE_ONLY_FLOOR
            or (content_ov >= 1 and dense >= _CAL_LEX_DENSE_FLOOR)
            or (lex >= _CAL_STRONG_LEX_FLOOR and dense >= _CAL_SEMANTIC_STRONG_LEX_DENSE_FLOOR)
        )
    if not has_dense:
        return lex >= _CAL_OFFLINE_LEX_FLOOR
    return base_rel >= _CAL_EPISODIC_BASE_FLOOR or lex >= _CAL_STRONG_LEX_FLOOR


def update_matching_concrete_anchors(
    anchors: list[str],
    old_keyword: str,
    new_text: str,
    *,
    now_cst: datetime,
    is_private: bool = False,
) -> tuple[list[str], bool]:
    """Update matching entries in `concrete_anchors` in-place when `correct_fact` supersedes an old fact."""
    kw = (old_keyword or "").strip()
    clean_new = (new_text or "").strip()
    if not kw or not clean_new or not anchors:
        return list(anchors), False
    if not any(kw in a for a in anchors):
        return list(anchors), False
    stamp = now_cst.strftime("%m-%d %H:%M")
    had_priv_tag = any(kw in a and "·私下未提]" in a for a in anchors)
    priv_suffix = "·私下未提" if (is_private or had_priv_tag) else ""
    max_body = 110 if priv_suffix else 116
    body = _soft_hazy_clip(clean_new, max_chars=max_body)
    updated_anchor = f"[{stamp}{priv_suffix}] {body}"
    out: list[str] = []
    inserted = False
    for a in anchors:
        if kw in a:
            if not inserted:
                out.append(updated_anchor)
                inserted = True
        else:
            out.append(a)
    return out, True


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


def _parse_zh_int(token: str) -> int | None:
    s = (token or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十", 1)
        tens_str, ones_str = parts[0], parts[1]
        if not tens_str:
            tens = 1
        elif len(tens_str) == 1 and tens_str in _ZH_DIGITS:
            tens = _ZH_DIGITS[tens_str]
        else:
            return None
        if not ones_str:
            ones = 0
        elif len(ones_str) == 1 and ones_str in _ZH_DIGITS:
            ones = _ZH_DIGITS[ones_str]
        else:
            return None
        return tens * 10 + ones
    if len(s) == 2 and s[0] in {"零", "〇"} and s[1] in _ZH_DIGITS:
        return _ZH_DIGITS[s[1]]
    if len(s) == 1 and s in _ZH_DIGITS:
        return _ZH_DIGITS[s]
    return None


def _apply_period_to_hour(hour: int, period: str) -> int | None:
    if hour < 0 or hour > 23:
        return None
    p = (period or "").strip()
    if p in {"下午", "午后", "傍晚", "晚上", "夜里", "今晚", "明晚", "后晚"}:
        if 1 <= hour <= 11:
            return hour + 12
        return hour
    if p == "中午":
        if 1 <= hour <= 4:
            return hour + 12
        return hour
    if p in {"凌晨", "半夜"}:
        if hour == 12:
            return 0
        return hour
    if p in {"清晨", "早晨", "早上", "上午", "今早", "明早", "后早"}:
        return hour
    # No explicit period word: 1..6 in a dated schedule usually means afternoon (13:00-18:00)
    if 1 <= hour <= 6:
        return hour + 12
    return hour


def _format_hm_duration(total_minutes: int) -> str:
    mins = abs(int(total_minutes))
    h, m = divmod(mins, 60)
    if h == 0:
        return f"{m} 分钟"
    if m == 0:
        return f"{h} 小时"
    return f"{h} 小时 {m} 分钟"


_STALE_REL_DATE_RE = re.compile(
    r"(?:"
    r"大后天"
    r"|明早|明晚|明日|今早|今晚|后早|后晚"
    r"|(?<![如古当现])今天(?!气|天气)"
    r"|(?<!清)明天(?!气|天气)"
    r"|(?<![大然以之午雨饭课温学完先后])后天(?![气天黑亮暗晴冷热暖色变性然赋]|努力|培养|养成|形成|习得|(?:都|快|已|已经)[黑亮暗冷热])"
    r")"
)


def _daypart_zh_mem(hour: int) -> str:
    if 0 <= hour < 5:
        return "凌晨"
    if 5 <= hour < 9:
        return "早上"
    if 9 <= hour < 12:
        return "上午"
    if 12 <= hour < 14:
        return "中午"
    if 14 <= hour < 18:
        return "下午"
    if 18 <= hour < 20:
        return "傍晚"
    return "晚上"


def _fuzzy_past_time_label(occ_cst: datetime, now_cst: datetime, age_days: float) -> str:
    """Human temporal source-monitoring decay (Johnson et al. 1993): drops HH:MM after 48h.

    Calendar-factual across all weekdays Mon-Sun (NEVER calls last week '这周早些时候'!).
    """
    if age_days <= 2.0:
        return occ_cst.strftime("%m-%d %H:%M")
    day_diff = (now_cst.date() - occ_cst.date()).days
    dp = _daypart_zh_mem(occ_cst.hour)
    if age_days <= 7.0:
        if day_diff <= 2:
            return f"前天{dp}"
        if day_diff <= 4:
            return f"前几天{dp}"
        same_iso_week = occ_cst.isocalendar()[:2] == now_cst.isocalendar()[:2]
        if same_iso_week and day_diff <= 6:
            return "这周早些时候"
        return "大约上周"
    if age_days <= 13.0:
        return "大约上周"
    if age_days <= 21.0:
        return "约两周前"
    if age_days <= 30.0:
        return "约两三周前"
    if age_days <= 60.0:
        return "约一个多月前"
    return occ_cst.strftime("%Y年%m月左右")


def extract_prospective_datetime(
    text: str,
    now: datetime | None = None,
    *,
    clock: Clock | None = None,
) -> datetime | None:
    """Parse Chinese relative/explicit prospective time expressions into exact Asia/Shanghai CST datetime.

    Supports expressions such as:
    - "今天下午3点半", "今晚八点", "明早9点一刻", "明天下午三点"
    - "明天（11月26号）下午三点大四开题答辩"
    - "后天上午10点半", "11月26号下午15:00"
    Returns None for past-only references ("昨天下午三点") or ambiguous numbers without date/period context.
    """
    raw = (text or "").strip()
    if not raw:
        return None

    now_cst = to_shanghai(now) or resolve_clock(clock).now()

    rel_match = _REL_DAY_RE.search(raw)
    exp_match = _EXPLICIT_DATE_RE.search(raw)

    # Guard against past narratives (e.g. "昨天下午三点...") unless a future/today anchor also exists
    if _PAST_ONLY_RE.search(raw) and not rel_match and not exp_match:
        return None

    # Resolve target date
    target_date = now_cst.date()
    has_day_anchor = False
    implicit_period = ""

    if exp_match is not None:
        try:
            year = int(exp_match.group("year")) if exp_match.group("year") else now_cst.year
            month = int(exp_match.group("month"))
            day = int(exp_match.group("day"))
            cand_date = datetime(year, month, day, tzinfo=SHANGHAI_TZ).date()
            # If year was omitted and the date is > 180 days in the past, roll to next year
            if not exp_match.group("year") and (now_cst.date() - cand_date).days > 180:
                cand_date = datetime(year + 1, month, day, tzinfo=SHANGHAI_TZ).date()
            target_date = cand_date
            has_day_anchor = True
        except ValueError:
            pass

    if rel_match is not None:
        day_word = rel_match.group("day")
        if day_word in {"今天", "今晚", "今早", "今日"}:
            offset = 0
        elif day_word in {"明天", "明晚", "明早", "明日"}:
            offset = 1
        elif day_word in {"后天", "后晚", "后早", "后日"}:
            offset = 2
        elif day_word == "大后天":
            offset = 3
        else:
            offset = 0
        if not has_day_anchor:
            target_date = (now_cst + timedelta(days=offset)).date()
        has_day_anchor = True
        if day_word.endswith("晚"):
            implicit_period = "晚上"
        elif day_word.endswith("早"):
            implicit_period = "早上"

    # Extract time-of-day (HH:MM takes priority over X点Y分 if both present, else X点)
    hour_val: int | None = None
    minute_val = 0
    period_word = ""

    colon_m = _COLON_TIME_RE.search(raw)
    dian_m = _DIAN_TIME_RE.search(raw)

    if colon_m is not None:
        h_raw = int(colon_m.group("hour"))
        m_raw = int(colon_m.group("minute"))
        if 0 <= h_raw <= 23 and 0 <= m_raw <= 59:
            period_word = colon_m.group("period") or implicit_period
            if not period_word:
                pm = _PERIOD_RE.search(raw[: colon_m.start()][-8:])
                if pm:
                    period_word = pm.group("period")
            hour_val = _apply_period_to_hour(h_raw, period_word)
            minute_val = m_raw
    elif dian_m is not None:
        h_parsed = _parse_zh_int(dian_m.group("hour"))
        period_word = dian_m.group("period") or ""
        if not period_word:
            # Look slightly before the match (handles e.g. "明天（11月26号）下午三点" or "今晚八点")
            prefix_slice = raw[max(0, dian_m.start() - 12) : dian_m.start()]
            pm = _PERIOD_RE.search(prefix_slice)
            if pm:
                period_word = pm.group("period")
            else:
                period_word = implicit_period
        # Require either a day anchor OR a period anchor so phrases like "有3点原因" never match
        if h_parsed is not None and (has_day_anchor or period_word):
            hour_val = _apply_period_to_hour(h_parsed, period_word)
            min_part = (dian_m.group("min_part") or "").strip()
            if min_part == "半":
                minute_val = 30
            elif min_part == "一刻":
                minute_val = 15
            elif min_part == "三刻":
                minute_val = 45
            elif min_part:
                m_parsed = _parse_zh_int(min_part.rstrip("分"))
                if m_parsed is not None and 0 <= m_parsed <= 59:
                    minute_val = m_parsed

    if hour_val is None:
        return None
    if not has_day_anchor and not period_word:
        return None

    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour_val,
        minute_val,
        tzinfo=SHANGHAI_TZ,
    )


_LEGACY_RECALL_PREFIX_RE = re.compile(
    r"^(?:\[(?:记录时段|事件发生时间)[^\]]*\]\s*)+",
)


def _clean_prehistory_text(raw: str) -> str:
    return _LEGACY_RECALL_PREFIX_RE.sub("", (raw or "").strip()).strip()


def _clean_atlas_text(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if _LEGACY_V2_ATLAS_SENTENCE in text:
        text = text.replace(_LEGACY_V2_ATLAS_SENTENCE, "")
    return text.strip()


_SEMANTIC_ORIGIN_SEP = "｜来源印象："
ACUTE_TENSION_AFFECT_DIMS = frozenset(
    {"hurt", "sadness", "loneliness", "anger", "resentment", "anxiety"}
)
_AFFECT_NEGATION_RE = re.compile(
    r"(?:不怎么|不再|不太|没那么|没有那么|并没有|并不|没有|并无|不算|谈不上|毫不|没什么|没怎么|不|没)"
    r"(?:[^\s，。！？；、,]{1,4}[和与跟及或])?$"
)


def infer_active_affect_dims(mood_text: str, dominant_tide: str = "") -> tuple[str, ...]:
    """0ms zero-LLM affect cue extractor directly reusing existing 6D markers (with negation guard)."""
    blob = f"{mood_text or ''} {dominant_tide or ''}".strip()
    if not blob:
        return ()
    dims: list[str] = []
    markers = getattr(at, "_AFFECT_DIM_TEXT_MARKERS", {})
    if isinstance(markers, dict):
        for dim, toks in markers.items():
            matched_non_negated = False
            for raw_tok in toks:
                tok = str(raw_tok)
                if not tok:
                    continue
                start = 0
                while True:
                    pos = blob.find(tok, start)
                    if pos < 0:
                        break
                    prefix = blob[max(0, pos - 10) : pos]
                    # Only look back to the nearest clause boundary
                    for sep in ("，", "。", "！", "？", "；", "、", ",", ".", "!", "?", ";", "\n", " "):
                        if sep in prefix:
                            prefix = prefix.rsplit(sep, 1)[-1]
                    if not _AFFECT_NEGATION_RE.search(prefix):
                        matched_non_negated = True
                        break
                    start = pos + len(tok)
                if matched_non_negated:
                    break
            if matched_non_negated:
                dims.append(str(dim))
    return tuple(dims)


def _split_semantic_repertoire(raw: str) -> tuple[str, str]:
    text = (raw or "").strip()
    if _SEMANTIC_ORIGIN_SEP in text:
        body, origin = text.split(_SEMANTIC_ORIGIN_SEP, 1)
        return body.strip(), origin.strip()
    return text, ""


def _close_unbalanced_delimiters(text: str) -> str:
    """Return LIFO closing brackets/quotes for any unclosed Chinese/ASCII opener (Wave-4 Scar guard)."""
    pairs = {
        "（": "）",
        "(": ")",
        "【": "】",
        "[": "]",
        "「": "」",
        "『": "』",
        "“": "”",
        "‘": "’",
        "《": "》",
    }
    closers = set(pairs.values())
    stack: list[str] = []
    ascii_dq_open = False
    for ch in text:
        if ch == '"':
            if ascii_dq_open:
                if stack and stack[-1] == '"':
                    stack.pop()
                ascii_dq_open = False
            else:
                stack.append('"')
                ascii_dq_open = True
            continue
        closer = pairs.get(ch)
        if closer is not None:
            stack.append(closer)
        elif ch in closers:
            if stack and stack[-1] == ch:
                stack.pop()
            elif ch in stack:
                for idx in range(len(stack) - 1, -1, -1):
                    if stack[idx] == ch:
                        del stack[idx:]
                        break
    return "".join(reversed(stack))


def _soft_hazy_clip(text: str, *, max_chars: int = 64) -> str:
    """Clip prose cleanly on natural boundaries without 50% budget collapse or unclosed quotes."""
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    window = s[:max_chars]
    # Cut BEFORE sentence/clause punctuation so we never slice between `。` and `”`/`）` (producing `。…”`),
    # and always end truncated strings with balanced `…{closing}` to preserve the fading contract.
    cut_pos = -1
    sent_floor = int(max_chars * 0.70)
    for sep in ("。", "！", "？"):
        idx = window.rfind(sep)
        if idx >= sent_floor:
            cut_pos = max(cut_pos, idx)
    if cut_pos < 0:
        clause_floor = int(max_chars * 0.62)
        for sep in ("；", "，", "、"):
            idx = window.rfind(sep)
            if idx >= clause_floor:
                cut_pos = max(cut_pos, idx)
    if cut_pos < 0 and max_chars <= 80:
        for sep in ("。", "！", "？", "；", "，", "、"):
            idx = window.rfind(sep)
            if idx >= int(max_chars * 0.45):
                cut_pos = idx
                break
    prefix = (window[:cut_pos] if cut_pos > 0 else window[: max(1, max_chars - 1)]).rstrip(
        "。！？，；、：:;.!?…~～—- （([【「『“‘《\"'"
    )
    if not prefix:
        prefix = window[: max(1, max_chars - 1)]
    closing = _close_unbalanced_delimiters(prefix)
    return f"{prefix}…{closing}"


class MemoryRiver:
    """20-year read-only autobiographical memory river + SQLite-backed runtime episodic river."""

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store,
        *,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self._clock: Clock = resolve_clock(clock)
        self.prehistory: list[EpisodicMemory] = []
        self._prehistory_content_bi_cache: dict[str, tuple[str, set[str]]] = {}
        self.bge_matched_count: int = 0

        try:
            # Mount the 9 core 20-year causal arcs (~3.5k chars) in Tier-0 while keeping all 261
            # detailed prehistory stories searchable via BGE-M3 in `self.prehistory` (cuts ~6.5k
            # chars of dense mini-essay prose prior from every turn with zero long-term amnesia!).
            raw_atlas = at.format_autobiographical_trace_block(include_standalone=False) or ""
        except Exception:
            raw_atlas = ""
        self.core_life_atlas: str = _clean_atlas_text(raw_atlas)

        self._load_prehistory_readonly(config.prehistory_db_path)
        self._supplement_uncovered_standalone_prehistory()

    def _supplement_uncovered_standalone_prehistory(self) -> None:
        """Append any `standalone_sections` traces missing from the legacy prehistory DB (zero amnesia)."""
        try:
            payload = at.load_autobiographical_trace_payload()
        except Exception:
            return
        secs = payload.get("standalone_sections")
        if not isinstance(secs, list) or not secs:
            return
        existing_bis = [_cjk_bigrams(r.text) for r in self.prehistory]
        for sec_idx, sec in enumerate(secs):
            if not isinstance(sec, dict):
                continue
            title = str(sec.get("title") or "")
            ym = re.search(r"(20\d{2})", title)
            sec_year = int(ym.group(1)) if ym else 2020
            traces = sec.get("traces")
            if not isinstance(traces, list):
                continue
            for item_idx, item in enumerate(traces):
                if not isinstance(item, dict):
                    continue
                trace = _clean_prehistory_text(str(item.get("trace") or ""))
                if not trace:
                    continue
                t_bi = _cjk_bigrams(trace)
                if t_bi and any(len(t_bi & eb) >= 4 for eb in existing_bis):
                    continue
                item_id = str(item.get("id") or f"s{sec_idx}_{item_idx}")
                self.prehistory.append(
                    EpisodicMemory(
                        mem_id=f"atlas:{item_id}",
                        kind="prehistory",
                        text=trace,
                        occurred_at=datetime(sec_year, 6, 1, tzinfo=SHANGHAI_TZ),
                        known_by={"self"},
                        embedding=None,
                    )
                )
                existing_bis.append(t_bi)

    def _load_prehistory_readonly(self, db_path: Path) -> None:
        """Load prehistory docs + 1024-dim BGE-M3 vectors from legacy DB strictly read-only."""
        if not db_path or not Path(db_path).is_file():
            return
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True)
            # Load 1024-dim BGE-M3 vectors from world_recall_embedding_cache
            vec_by_hash: dict[str, list[float]] = {}
            try:
                for th, vj in conn.execute(
                    "SELECT text_hash, vector_json FROM world_recall_embedding_cache"
                ).fetchall():
                    try:
                        v = json.loads(vj)
                        if isinstance(v, list) and len(v) == 1024:
                            vec_by_hash[str(th)] = v
                    except Exception:
                        continue
            except sqlite3.OperationalError:
                pass

            try:
                rows = conn.execute(
                    "SELECT document_id, occurred_from, document_json "
                    "FROM world_v2_recall_documents WHERE document_json LIKE '%\"prehistory\"%'"
                ).fetchall()
            except sqlite3.OperationalError:
                return

            matched_bge = 0
            parsed_rows: list[tuple[str, datetime, str, list[float] | None]] = []
            embedded_bigram_union: set[str] = set()
            for doc_id, occ_raw, doc_json in rows:
                try:
                    doc = json.loads(doc_json)
                    raw_text = str(doc.get("text") or "").strip()
                    ret_text = str(doc.get("retrieval_text") or raw_text).strip()
                    text = _clean_prehistory_text(raw_text)
                    if not text:
                        continue
                    occ = to_shanghai(occ_raw) or datetime(2020, 6, 1, tzinfo=SHANGHAI_TZ)
                    emb: list[float] | None = None
                    for cand in (ret_text, raw_text, text):
                        h = hashlib.sha256(cand.encode("utf-8")).hexdigest()
                        if h in vec_by_hash:
                            emb = vec_by_hash[h]
                            matched_bge += 1
                            break
                    if emb is not None:
                        embedded_bigram_union.update(_cjk_bigrams(text))
                    parsed_rows.append((str(doc_id), occ, text, emb))
                except Exception:
                    continue

            for doc_id_s, occ, text, emb in parsed_rows:
                # Skip unembedded parent-essay copies whose content is already >=90% covered by
                # embedded chunk rows in the same DB (zero amnesia; stops unembedded lexical bypass!).
                if emb is None and embedded_bigram_union:
                    t_bi = _cjk_bigrams(text)
                    if t_bi and (len(t_bi & embedded_bigram_union) / len(t_bi)) >= 0.90:
                        continue
                self.prehistory.append(
                    EpisodicMemory(
                        mem_id=doc_id_s,
                        kind="prehistory",
                        text=text,
                        occurred_at=occ,
                        known_by={"self"},
                        embedding=emb,
                    )
                )
            self.bge_matched_count = matched_bge
        except sqlite3.Error:
            return
        finally:
            if conn is not None:
                conn.close()

    async def embed_text(self, text: str) -> list[float] | None:
        """Call local BGE-M3 embeddings endpoint with safe 3.5s timeout; returns None if offline."""
        clean = (text or "").strip()
        if not clean or not self.config.bge_base_url:
            return None
        url = f"{self.config.bge_base_url.rstrip('/')}/embeddings"
        try:
            async with httpx.AsyncClient(timeout=3.5) as client:
                resp = await client.post(
                    url,
                    json={"model": self.config.bge_model, "input": clean[:1000]},
                )
                if resp.status_code == 200:
                    data = resp.json().get("data") or []
                    if data and isinstance(data[0], dict):
                        emb = data[0].get("embedding")
                        if isinstance(emb, list) and emb:
                            return [float(x) for x in emb]
        except Exception:
            return None
        return None

    async def add_episodic(
        self,
        *,
        kind: str,
        text: str,
        occurred_at: datetime,
        known_by: set[str] | None = None,
        prospective_at: datetime | None = None,
        embed: bool = True,
    ) -> EpisodicMemory:
        """Persist any episodic memory / fact / self-detail with zero predicate whitelist."""
        clean_kind = (kind or "episodic_chat").strip()
        occ_cst = to_shanghai(occurred_at) or self._clock.now()
        clean_text = _anchor_if_episodic(text, kind=clean_kind, ref_now=occ_cst, clock=self._clock)
        prosp_cst = to_shanghai(prospective_at) if prospective_at is not None else None
        emb = await self.embed_text(clean_text) if (embed and clean_text) else None
        mem = EpisodicMemory(
            mem_id=f"mem:{uuid.uuid4().hex[:12]}",
            kind=clean_kind,
            text=clean_text,
            occurred_at=occ_cst,
            known_by=set(known_by) if known_by is not None else {"self"},
            embedding=emb,
            prospective_at=prosp_cst,
            superseded_by=None,
        )
        self.store.add_memory(mem)
        return mem

    async def add_semantic_repertoire(
        self,
        *,
        takeaway: str,
        occurred_at: datetime,
        origin_hint: str = "",
        replaces_keyword: str = "",
        known_by: set[str] | None = None,
        embed: bool = True,
    ) -> EpisodicMemory | None:
        """Persist a decontextualized personal view/humor angle/taste (TTT Semanticization + Schema Updating).

        - Strips timestamped event-card framing so everyday sights become dormant personal assets.
        - Supersedes existing matching schemas via:
          (a) explicit `replaces_keyword` (for genuine stance flips where old & new beliefs oppose!),
          (b) BGE-M3 dense cosine >= 0.74 (near-paraphrase same-topic refinement), OR
          (c) CJK bigram lexical overlap.
        - Preserves an optional faint `origin_hint` dual-track for honest source recall if directly asked.
        - Preserves Shared Reality Theory-of-Mind via `known_by` (`{"self"}` for private views vs
          `{"self", "user"}` for insights genuinely co-constructed in two-way conversation).
        """
        clean_body = (takeaway or "").strip()[:140]
        if len(clean_body) < 4:
            return None
        clean_origin = (origin_hint or "").strip()[:48]
        clean_replace = (replaces_keyword or "").strip()[:48]
        occ_cst = to_shanghai(occurred_at) or self._clock.now()
        embed_input = f"{clean_body} {clean_origin}".strip()
        emb = await self.embed_text(embed_input) if embed else None
        new_bi = _cjk_bigrams(clean_body)
        rep_bi = _cjk_bigrams(clean_replace) if len(clean_replace) >= 2 else set()

        # TTT Schema Updating: query `semantic_repertoire` independently so high-frequency episodic rows
        # never push older schemas out of LIMIT 500!
        if hasattr(self.store, "all_active_memories_by_kind"):
            active_sems = self.store.all_active_memories_by_kind(("semantic_repertoire",), limit=500)
        else:
            active_sems = [
                r for r in self.store.all_active_memories(limit=500) if r.kind == "semantic_repertoire"
            ]
        matched_olds: list[EpisodicMemory] = []
        inherited_origin = ""
        for rec in active_sems:
            old_body, old_origin = _split_semantic_repertoire(rec.text)
            old_bi = _cjk_bigrams(old_body)
            explicit_hit = False
            if len(clean_replace) >= 2:
                if clean_replace in old_body:
                    explicit_hit = True
                elif len(rep_bi) >= 2 and old_bi and len(rep_bi & old_bi) >= 2:
                    explicit_hit = True
            dense_hit = bool(
                emb and rec.embedding and len(emb) == len(rec.embedding) and _cosine(emb, rec.embedding) >= 0.74
            )
            lex_hit = False
            if new_bi and old_bi:
                ov = len(new_bi & old_bi)
                ratio = ov / max(1, min(len(new_bi), len(old_bi)))
                lex_hit = (old_body == clean_body) or (ov >= 3 and ratio >= 0.45)
            if explicit_hit or dense_hit or lex_hit:
                matched_olds.append(rec)
                if not inherited_origin and old_origin:
                    inherited_origin = old_origin

        final_origin = clean_origin or inherited_origin
        if embed and not clean_origin and final_origin:
            emb_with_origin = await self.embed_text(f"{clean_body} {final_origin}".strip())
            if emb_with_origin:
                emb = emb_with_origin
        stored_text = (
            f"{clean_body}{_SEMANTIC_ORIGIN_SEP}{final_origin}" if final_origin else clean_body
        )
        final_known_by = (set(known_by) | {"self"}) if known_by else {"self"}
        mem = EpisodicMemory(
            mem_id=f"mem:{uuid.uuid4().hex[:12]}",
            kind="semantic_repertoire",
            text=stored_text,
            occurred_at=occ_cst,
            known_by=final_known_by,
            embedding=emb,
            prospective_at=None,
            superseded_by=None,
        )
        self.store.add_memory(mem)
        for old in matched_olds:
            self.store.supersede_memory(old.mem_id, mem.mem_id)
        return mem

    async def sync_idioculture_memories(
        self,
        items: list[str] | tuple[str, ...],
        *,
        now: datetime,
        supersede_removed: bool = False,
    ) -> None:
        """Keep `episodic_memories` (`kind='idioculture'`) aligned with `LivingNotebook.idioculture`."""
        clean_items: list[str] = []
        seen_txt: set[str] = set()
        for raw in items or ():
            s = str(raw or "").strip()
            if len(s) >= 2 and s not in seen_txt:
                seen_txt.add(s)
                clean_items.append(s)

        if hasattr(self.store, "all_active_memories_by_kind"):
            active_rows = self.store.all_active_memories_by_kind(("idioculture",), limit=200)
        else:
            active_rows = [
                r for r in self.store.all_active_memories(limit=500) if r.kind == "idioculture"
            ]
        active_by_text: dict[str, list[EpisodicMemory]] = {}
        for rec in active_rows:
            active_by_text.setdefault(rec.text.strip(), []).append(rec)

        now_cst = to_shanghai(now) or self._clock.now()
        last_kept_id: str | None = None
        for s in clean_items:
            if s in active_by_text:
                last_kept_id = active_by_text[s][-1].mem_id
                continue
            mem = await self.add_episodic(
                kind="idioculture",
                text=s,
                occurred_at=now_cst,
                known_by={"self", "user"},
                embed=True,
            )
            last_kept_id = mem.mem_id

        if supersede_removed:
            target_id = last_kept_id or "superseded:idioculture"
            for rec in active_rows:
                if rec.text.strip() not in seen_txt:
                    self.store.supersede_memory(rec.mem_id, target_id)

    def format_with_fading(
        self,
        rec: EpisodicMemory,
        now: datetime,
        *,
        prehistory_max_chars: int = 360,
    ) -> str:
        """Dual-track presentation: semanticized repertoire stays crisp (NO [:48] truncation & NO SOP tail!),
        while raw episodic memories undergo natural 3-tier Ebbinghaus fading without mutating source records.
        """
        now_cst = to_shanghai(now) or self._clock.now()
        occ_cst = to_shanghai(rec.occurred_at) or now_cst
        age_days = max(0.0, (now_cst - occ_cst).total_seconds() / 86400.0)
        who_tag = "" if "user" in rec.known_by else "（私下经历，对方按理不知情）"

        if rec.kind == "semantic_repertoire":
            body, origin = _split_semantic_repertoire(rec.text)
            prefix = (
                "[之前聊着聊着一起想明白的看法/梗]"
                if "user" in rec.known_by
                else "[脑海里一直留着的个人看法/梗]"
            )
            if origin:
                return f"{prefix} {body}（模糊印象：{origin}）"
            return f"{prefix} {body}"
        if rec.kind == "idioculture":
            return f"[我们之间的老梗/默契] {rec.text}"
        if rec.kind == "prehistory":
            cap = max(80, int(prehistory_max_chars))
            body = _soft_hazy_clip(rec.text, max_chars=cap)
            return f"[过往记忆·{occ_cst.year}年]{who_tag} {body}"
        if rec.kind == "life_chapter":
            stamp = occ_cst.strftime("%Y年%m月" if age_days > 45.0 else "%m月%d日")
            return f"[过往阶段章节·{stamp}]{who_tag} {_soft_hazy_clip(rec.text, max_chars=140)}"
        if age_days <= 2.0:
            stamp = occ_cst.strftime("%m-%d %H:%M")
            return f"[{stamp}]{who_tag} {rec.text}"
        fuzzy_stamp = _fuzzy_past_time_label(occ_cst, now_cst, age_days)
        if age_days <= 7.0:
            return f"[{fuzzy_stamp}]{who_tag} {rec.text}"
        if age_days <= 30.0:
            gist = _soft_hazy_clip(rec.text, max_chars=80)
            # Safe Source Monitoring decay (Brainerd & Reyna / Johnson et al.):
            # ONLY soften casual older shared chat; NEVER blur private undisclosed ToM boundaries!
            if (
                "user" in rec.known_by
                and rec.kind == "episodic_chat"
                and rec.prospective_at is None
                and age_days >= 12.0
            ):
                return f"[{fuzzy_stamp}·大致印象，细节有点模糊] {gist}"
            return f"[{fuzzy_stamp}·大致印象]{who_tag} {gist}"
        hazy = _soft_hazy_clip(rec.text, max_chars=64)
        return f"[{fuzzy_stamp}·较久远模糊印象]{who_tag} {hazy}"

    async def spontaneous_recall(
        self,
        query: str,
        *,
        now: datetime,
        silence_gap_hours: float = 0.0,
        unresolved_texts: list[str] | None = None,
        active_affect_dims: tuple[str, ...] | list[str] | set[str] = (),
        relational_asymmetry: bool = False,
        top_k_prehistory: int = 2,
        top_k_episodic: int = 3,
        top_k_semantic: int = 2,
        prehistory_max_chars: int = 360,
        exclude_recent_hours: float = 0.0,
        exclude_texts: list[str] | tuple[str, ...] = (),
        low_bandwidth: bool = False,
    ) -> list[str]:
        """Unified 6D CCRT resonance + BGE-M3 multi-cue recall with safe dynamic bandwidth.

        Safety invariants (Einstein & McDaniel 2005 + Tulving & Pearlstone 1966):
        - When `low_bandwidth=True` (tonic low energy with NO phasic circuit-breaker), ONLY
          non-focal associative drift narrows (weak tangential arcs & background prehistory).
        - Focal cued hits (direct strong cue overlap/dense hit OR prospective commitments) are
          100% protected and NEVER dropped due to fatigue.
        """
        q = (query or "").strip()
        if not q or len(q) < 4 or _LOW_INFO_RE.match(q):
            return []

        now_cst = to_shanghai(now) or self._clock.now()
        if hasattr(self.store, "load_notebook"):
            nb_idio = getattr(self.store.load_notebook(), "idioculture", None) or ()
            if nb_idio:
                await self.sync_idioculture_memories(nb_idio, now=now_cst, supersede_removed=False)
        out: list[str] = []

        # 1. 6D CCRT / psychological resonance against 20y causal arcs (narrowed drift if low_bandwidth)
        try:
            arcs = at.match_causal_arc_resonance(
                query_text=q,
                active_affect_dims=active_affect_dims,
                silence_gap_hours=silence_gap_hours,
                relational_asymmetry=relational_asymmetry,
                unresolved_texts=tuple(unresolved_texts or ()),
            )
            arc_min_bp = 2100 if low_bandwidth else 1400
            for arc in arcs:
                if int(arc.get("score_bp") or 0) < arc_min_bp:
                    continue
                title = str(arc.get("title") or "").strip()
                summary = str(
                    arc.get("choice_cost_aftermath")
                    or arc.get("summary")
                    or arc.get("capstone_text")
                    or ""
                ).strip()
                if title:
                    clean_sum = _soft_hazy_clip(summary, max_chars=240) if summary else ""
                    line = (
                        f"[20年过往共鸣·{title}] {clean_sum}"
                        if clean_sum
                        else f"[20年过往共鸣] {title}"
                    )
                    out.append(line)
                    break
        except Exception:
            pass

        q_bi = _cjk_bigrams(q)
        q_cbi = _prehistory_content_bigrams(q)
        q_emb = await self.embed_text(q)

        # 2. Active memories split into two non-competing retrieval slots:
        #    - Slot A (`sem_scored`): `semantic_repertoire` + `idioculture` + `>72h` older memories, ZERO recency boost!
        #    - Slot B (`epi_scored`): recent/general episodic memories
        episodic_rows = list(self.store.all_active_memories(limit=500))
        seen_mem_ids = {r.mem_id for r in episodic_rows}
        if hasattr(self.store, "all_active_memories_by_kind"):
            for lt_rec in self.store.all_active_memories_by_kind(
                ("semantic_repertoire", "idioculture", "life_chapter", "consolidated_portrait", "counterpart_fact"),
                limit=400,
            ):
                if lt_rec.mem_id not in seen_mem_ids:
                    episodic_rows.append(lt_rec)
                    seen_mem_ids.add(lt_rec.mem_id)

        excluded_refs: list[tuple[bool, str, set[str]]] = []
        for raw_ex in exclude_texts or ():
            raw_s = str(raw_ex or "").strip()
            if not raw_s:
                continue
            is_priv_src = has_private_projection_marker(raw_s)
            clean_ex = strip_prompt_line_tags(raw_s)
            if len(clean_ex) >= 4:
                excluded_refs.append((is_priv_src, clean_ex, _prehistory_content_bigrams(clean_ex)))

        def _is_excluded_by_projected(rec: EpisodicMemory) -> bool:
            if not excluded_refs:
                return False
            is_non_event = rec.kind in {"semantic_repertoire", "idioculture"}
            cand_raw = (
                _split_semantic_repertoire(rec.text)[0]
                if rec.kind == "semantic_repertoire"
                else rec.text
            )
            rec_is_priv = "user" not in rec.known_by
            cover_fn = semantic_content_covered if is_non_event else asymmetric_content_covered
            return any(
                cover_fn(cand_raw, ex_cbi, (ex_clean,))
                for src_is_priv, ex_clean, ex_cbi in excluded_refs
                if not rec_is_priv or src_is_priv
            )

        sem_scored: list[tuple[float, EpisodicMemory]] = []
        epi_scored: list[tuple[float, EpisodicMemory]] = []
        excluded_ids: set[str] = set()
        for rec in episodic_rows:
            age_h = max(0.0, (now_cst - rec.occurred_at).total_seconds() / 3600.0)
            if exclude_recent_hours > 0.0 and age_h < exclude_recent_hours:
                continue
            if _is_excluded_by_projected(rec):
                excluded_ids.add(rec.mem_id)
                continue
            is_non_event = rec.kind in {"semantic_repertoire", "idioculture"}
            search_text = (
                " ".join(p for p in _split_semantic_repertoire(rec.text) if p)
                if rec.kind == "semantic_repertoire"
                else rec.text
            )
            has_dense = bool(q_emb and rec.embedding and len(q_emb) == len(rec.embedding))
            dense = _cosine(q_emb, rec.embedding) if has_dense else 0.0  # type: ignore[arg-type]
            r_bi = _cjk_bigrams(search_text)
            lex = len(q_bi & r_bi) / max(1, min(len(q_bi), 6)) if (q_bi and r_bi) else 0.0
            base_rel = (0.72 * dense + 0.28 * lex) if has_dense else lex
            content_ov = (
                len(q_cbi & _prehistory_content_bigrams(search_text))
                if (has_dense and is_non_event and q_cbi)
                else 0
            )
            # Gate on genuine relevance so recency alone never drags unrelated memories in.
            # IRON SAFETY INVARIANT: Direct Step-2 episodic/fact/semantic cue matches ALWAYS stay
            # at 100% full sensitivity even when `low_bandwidth=True` (so paraphrased commitments
            # with strong dense cosine NEVER get dropped due to fatigue!); `low_bandwidth` ONLY
            # narrows unprompted tangential 20y drift (Step 1 arcs, Step 2b non-scene drift, Step 3).
            passes = _passes_calibrated_relevance_gate(
                kind=rec.kind,
                has_dense=has_dense,
                dense=dense,
                lex=lex,
                base_rel=base_rel,
                content_ov=content_ov,
            )
            if not passes:
                continue
            if is_non_event or age_h > 72.0:
                sem_bonus = 0.06 if is_non_event else 0.0
                sem_scored.append((base_rel + sem_bonus, rec))
            else:
                epi_scored.append((base_rel, rec))

        sem_scored.sort(key=lambda x: -x[0])
        epi_scored.sort(key=lambda x: -x[0])
        selected_ids: set[str] = set()
        eff_k_sem = max(0, int(top_k_semantic))
        eff_k_epi = max(0, int(top_k_episodic))
        for _, rec in sem_scored[:eff_k_sem]:
            selected_ids.add(rec.mem_id)
            out.append(self.format_with_fading(rec, now_cst))
        for _, rec in epi_scored[:eff_k_epi]:
            if rec.mem_id in selected_ids:
                continue
            selected_ids.add(rec.mem_id)
            out.append(self.format_with_fading(rec, now_cst))

        # 2b. Equal-treatment 6-Dimensional psychological resonance over ALL runtime understandings
        #     (narrowed off during tonic low_bandwidth without phasic override; focal hits already in Step 2!)
        understanding_rows: list[EpisodicMemory] = []
        if not low_bandwidth:
            lt_understanding_rows: list[EpisodicMemory] = []
            ep_understanding_rows: list[EpisodicMemory] = []
            for rec in episodic_rows:
                if rec.mem_id in selected_ids or rec.mem_id in excluded_ids:
                    continue
                age_h = max(0.0, (now_cst - rec.occurred_at).total_seconds() / 3600.0)
                if exclude_recent_hours > 0.0 and age_h < exclude_recent_hours:
                    continue
                if rec.kind in {"semantic_repertoire", "life_chapter", "consolidated_portrait", "counterpart_fact"}:
                    lt_understanding_rows.append(rec)
                elif rec.kind in {"episodic_chat", "episodic_self", "episodic_world"}:
                    ep_understanding_rows.append(rec)
            understanding_rows = lt_understanding_rows + ep_understanding_rows[-160:]
        if understanding_rows:
            try:
                u_by_id = {rec.mem_id: rec for rec in understanding_rows}
                u_text_by_id = {
                    rec.mem_id: (
                        _split_semantic_repertoire(rec.text)[0]
                        if rec.kind == "semantic_repertoire"
                        else rec.text
                    )
                    for rec in understanding_rows
                }
                ranked_u = at.score_living_understandings_resonance(
                    [(rec.mem_id, u_text_by_id[rec.mem_id]) for rec in understanding_rows],
                    q,
                    active_affect_dims=active_affect_dims,
                    silence_gap_hours=silence_gap_hours,
                    relational_asymmetry=relational_asymmetry,
                    unresolved_texts=tuple(unresolved_texts or ()),
                )
                affect_markers = getattr(at, "_AFFECT_DIM_TEXT_MARKERS", {})
                active_aff_set = {str(d) for d in active_affect_dims if str(d)}
                unr_bgs: set[str] = set()
                for u_item in unresolved_texts or ():
                    unr_bgs.update(_cjk_bigrams(str(u_item)))
                step2b_added = 0
                for hit in ranked_u:
                    if step2b_added >= 2:
                        break
                    score_bp = int(hit.get("score_bp") or 0)
                    uid = str(hit.get("facet") or hit.get("item_id") or "")
                    if score_bp < 1400 or uid not in u_by_id or uid in selected_ids:
                        continue
                    u_txt = u_text_by_id[uid]
                    u_bi = _cjk_bigrams(u_txt)
                    # Require >=2 particle-stripped content bigrams for scene/unresolved matches
                    # (prevents a single generic particle bigram like "吃了" from false-triggering!).
                    has_scene_cue = len(q_bi & u_bi) >= 2
                    has_affect_cue = bool(active_aff_set) and any(
                        any(str(tok) in u_txt for tok in affect_markers.get(d, ()))
                        for d in active_aff_set
                    )
                    has_unr_cue = bool(unr_bgs) and len(unr_bgs & u_bi) >= 2
                    has_silence_cue = silence_gap_hours >= 18.0 and any(
                        k in u_txt for k in ("冷落", "晾", "回消息", "沉默", "断开", "失联")
                    )
                    has_asym_cue = bool(relational_asymmetry) and any(
                        k in u_txt for k in ("对等", "戒备", "分寸", "态度")
                    )
                    if not (has_scene_cue or has_affect_cue or has_unr_cue or has_silence_cue or has_asym_cue):
                        continue
                    selected_ids.add(uid)
                    out.append(self.format_with_fading(u_by_id[uid], now_cst))
                    step2b_added += 1
            except Exception:
                pass

        # 3. Read-only prehistory documents (1024d BGE-M3 dense + CJK bigram lexical fallback).
        # Because Tier-0 mounts the 9 core arcs while detailed episodes live in `self.prehistory`,
        # allow short entity probes (>=4 chars, >=2 bigrams like "你外婆还在吗") while keeping
        # strict dense/hybrid floors so casual remarks never dump unrelated 20y essays.
        pre_scored: list[tuple[float, EpisodicMemory]] = []
        eff_k_pre = min(top_k_prehistory, 1) if low_bandwidth else top_k_prehistory
        if eff_k_pre > 0 and len(q) >= 4 and len(q_bi) >= 2:
            corpus_has_dense = bool(q_emb) and any(
                bool(r.embedding) and len(r.embedding) == len(q_emb) for r in self.prehistory
            )
            for rec in self.prehistory:
                has_dense = bool(q_emb and rec.embedding and len(q_emb) == len(rec.embedding))
                dense = _cosine(q_emb, rec.embedding) if has_dense else 0.0  # type: ignore[arg-type]
                if has_dense:
                    # Use clause-split, stopword-filtered content bigrams so filler/cross-boundary
                    # bigrams ("自己/出来/刚才/说刚") never pull in irrelevant 20y memoirs while
                    # genuine colloquial-to-prose domain overlaps ("实体/书店", "表情/手机") pass.
                    cached_cbi = self._prehistory_content_bi_cache.get(rec.mem_id)
                    if cached_cbi is not None and cached_cbi[0] == rec.text:
                        r_cbi = cached_cbi[1]
                    else:
                        r_cbi = _prehistory_content_bigrams(rec.text)
                        self._prehistory_content_bi_cache[rec.mem_id] = (rec.text, r_cbi)
                    content_ov = len(q_cbi & r_cbi) if (q_cbi and r_cbi) else 0
                    content_lex = content_ov / max(1, min(len(q_cbi), 8)) if (q_cbi and r_cbi) else 0.0
                    score = 0.72 * dense + 0.28 * content_lex
                    # Evaluate dense cosine directly alongside hybrid score so colloquial-to-prose
                    # deep-talk recall works (BGE-M3 topical matches sit around 0.50-0.58) while
                    # low_bandwidth stays strict and ungrounded lexical noise (<0.50) stays rejected.
                    passes = _passes_calibrated_relevance_gate(
                        kind="prehistory",
                        has_dense=True,
                        dense=dense,
                        lex=content_lex,
                        base_rel=score,
                        content_ov=content_ov,
                        content_lex=content_lex,
                        q_cbi_len=len(q_cbi),
                        low_bandwidth=low_bandwidth,
                    )
                elif corpus_has_dense:
                    # Mixed corpus (BGE live, this individual prehistory row missing an embedding):
                    # scale denominator up to min(len(q_bi), 20) so long multi-cue chat queries
                    # never bypass BGE floors on 4-6 generic bigrams, while direct entity probes work!
                    r_bi = _cjk_bigrams(rec.text)
                    shared_ov = len(q_bi & r_bi) if (q_bi and r_bi) else 0
                    unemb_lex = shared_ov / max(1, min(len(q_bi), 20)) if (q_bi and r_bi) else 0.0
                    min_ov = 6 if low_bandwidth else 4
                    min_lex = 0.45 if low_bandwidth else 0.35
                    passes = shared_ov >= min_ov and unemb_lex >= min_lex
                    score = unemb_lex * 0.80
                else:
                    # Pure offline / BGE-timeout lexical fallback: preserve >=8-char & >=4-bigram guard
                    # so casual short greetings ("晚安，早点睡", "今天好累") never dump unrelated 20y essays!
                    r_bi = _cjk_bigrams(rec.text)
                    shared_ov = len(q_bi & r_bi) if (q_bi and r_bi) else 0
                    score = shared_ov / max(1, min(len(q_bi), 8)) if (q_bi and r_bi) else 0.0
                    passes = (
                        len(q) >= 8
                        and len(q_bi) >= 4
                        and _passes_calibrated_relevance_gate(
                            kind="prehistory",
                            has_dense=False,
                            dense=0.0,
                            lex=score,
                            base_rel=score,
                            low_bandwidth=low_bandwidth,
                        )
                    )
                if passes:
                    pre_scored.append((score, rec))

        # Sort strictly by true score (zero distinct-doc rank reversal!), deduplicate overlapping
        # chunks of the same 20y scene, and upgrade an already-picked slot in-place if a fuller
        # slice of that exact scene scores within 0.02!
        pre_scored.sort(key=lambda x: -x[0])
        cap = max(80, min(180, int(prehistory_max_chars)) if low_bandwidth else int(prehistory_max_chars))
        picked_pre: list[tuple[float, str, set[str], EpisodicMemory]] = []
        for score, rec in pre_scored:
            rec_clean = (rec.text or "").strip()
            rec_bi = _cjk_bigrams(rec_clean)
            dup_idx: int | None = None
            for idx_p, (_ps, prev_txt, prev_bi, _pr) in enumerate(picked_pre):
                if (len(rec_clean) >= 60 and rec_clean[:100] in prev_txt) or (
                    len(prev_txt) >= 60 and prev_txt[:100] in rec_clean
                ):
                    dup_idx = idx_p
                    break
                if rec_bi and prev_bi:
                    ov = len(rec_bi & prev_bi) / max(1, min(len(rec_bi), len(prev_bi)))
                    if ov >= 0.55:
                        dup_idx = idx_p
                        break
            if dup_idx is not None:
                prev_score, prev_txt, _prev_bi, _prev_rec = picked_pre[dup_idx]
                if (prev_score - score) <= 0.02 and len(rec_clean) > len(prev_txt):
                    picked_pre[dup_idx] = (prev_score, rec_clean, rec_bi, rec)
                continue
            if len(picked_pre) >= eff_k_pre:
                continue
            picked_pre.append((score, rec_clean, rec_bi, rec))

        for _score, _txt, _bi, rec in picked_pre:
            formatted = self.format_with_fading(rec, now_cst, prehistory_max_chars=cap)
            if len(formatted) > cap + 48:
                formatted = formatted[: cap + 47] + "…"
            out.append(formatted)

        # Deduplicate while preserving order
        return list(dict.fromkeys(out))

    def recent_memories_lines(
        self,
        now: datetime,
        *,
        hours: float = 48.0,
        limit: int = 12,
    ) -> list[str]:
        """Recent episodic memories from MindV3Store within `hours`, deduplicated newest-first."""
        now_cst = to_shanghai(now) or self._clock.now()
        cutoff = now_cst - timedelta(hours=hours)
        items = self.store.recent_memories(since=cutoff, limit=max(limit * 2, 20))
        kept_rev: list[EpisodicMemory] = []
        kept_bis: list[set[str]] = []
        for rec in reversed(items):
            # Dormant semanticized repertoire & idioculture stay underwater until cue-activated!
            if rec.kind in {"semantic_repertoire", "idioculture"}:
                continue
            bi = _cjk_bigrams(rec.text)
            is_dup = False
            for existing, ex_bi in zip(kept_rev, kept_bis):
                if rec.text == existing.text or rec.text in existing.text or existing.text in rec.text:
                    is_dup = True
                    break
                if bi and ex_bi:
                    overlap = len(bi & ex_bi) / max(1, min(len(bi), len(ex_bi)))
                    if overlap >= 0.55:
                        is_dup = True
                        break
            if is_dup:
                continue
            kept_rev.append(rec)
            kept_bis.append(bi)
            if len(kept_rev) >= limit:
                break
        return [self.format_with_fading(rec, now_cst) for rec in reversed(kept_rev)]

    def recent_chapters(self, now: datetime, *, limit: int = 6) -> list[str]:
        """Return chronological cross-month life/relational chapter memories (0ms SQLite scan, starvation-proof)."""
        now_cst = to_shanghai(now) or self._clock.now()
        if hasattr(self.store, "all_active_memories_by_kind"):
            chapters = self.store.all_active_memories_by_kind(("life_chapter",), limit=max(limit, 50))
        else:
            active = self.store.all_active_memories(limit=500)
            chapters = [rec for rec in active if rec.kind == "life_chapter"]
        return [self.format_with_fading(rec, now_cst) for rec in chapters[-limit:]]

    def prospective_countdown_cues(self, now: datetime) -> list[str]:
        """Dual-track prospective time cues within [-6h, +48h]: exact mechanical direction + human time windows.

        Preserves 100% directional fidelity (`还没开始` vs `就是现在左右` vs `原定时间刚过去`) using exact
        mechanical `delta_sec` underneath (zero temporal-reversal scar!) while stripping robotic minute-level
        atomic-clock readouts and treating ALL memories (shared AND private) equally.
        """
        now_cst = to_shanghai(now) or self._clock.now()
        win_start, win_end = _prospective_query_bounds(now_cst)
        try:
            prosp_rows = self.store.prospective_memories(window_start=win_start, window_end=win_end)
        except TypeError:
            prosp_rows = self.store.prospective_memories()
        cues: list[str] = []
        for rec in prosp_rows:
            target = to_shanghai(rec.prospective_at)
            if target is None:
                continue
            delta_sec = (target - now_cst).total_seconds()
            if target < win_start or target > win_end:
                continue

            day_diff = (target.date() - now_cst.date()).days
            dp = _daypart_zh_mem(target.hour)
            if day_diff == 0:
                day_lbl = "今天"
            elif day_diff == 1:
                day_lbl = "明天"
            elif day_diff == 2:
                day_lbl = "后天"
            elif day_diff == -1:
                day_lbl = "昨天"
            else:
                day_lbl = target.strftime("%m月%d日")
            cal_md = target.strftime("%m-%d")
            priv_tag = "" if "user" in rec.known_by else "（私下安排，对方按理不知情）"
            now_dp = _daypart_zh_mem(now_cst.hour)

            delta_min = int(round(delta_sec / 60.0))
            # Only append calendar anchor when the record was written on a DIFFERENT calendar day
            # (so relative words like "明天" have actually shifted across days) and guard non-date compounds.
            occ_cst = to_shanghai(rec.occurred_at)
            rec_body = rec.text
            if (occ_cst is None or occ_cst.date() != now_cst.date()) and _STALE_REL_DATE_RE.search(rec_body):
                rec_body = f"{rec_body}（实为{day_lbl}{cal_md}{dp}）"

            if delta_min > 0:
                if delta_min <= 25:
                    win = f"还没开始｜马上快到点了（{day_lbl}{dp}）"
                elif delta_min <= 90:
                    win = f"还没开始｜大概就在待会儿这一个来小时里（{day_lbl}{dp}）"
                elif day_diff == 0:
                    win = (
                        f"还没开始｜大概在今天{dp}晚些时候"
                        if dp == now_dp
                        else f"还没开始｜大概就在今天{dp}"
                    )
                elif day_diff == 1:
                    win = f"还没开始｜好像是明天{dp}"
                else:
                    win = f"还没开始｜大概在{day_lbl}{dp}"
                cues.append(f"[{win}]{priv_tag} {rec_body}")
            elif delta_min >= -10:
                cues.append(f"[就是现在左右（原定{day_lbl}{dp}）]{priv_tag} {rec_body}")
            elif delta_min >= -90:
                cues.append(f"[原定时间刚过去没多久（{day_lbl}{dp}）]{priv_tag} {rec_body}")
            else:
                cues.append(f"[原定时间已经过去一阵子了（{day_lbl}{dp}）]{priv_tag} {rec_body}")
        return cues

    def detect_prior_knowledge_mismatch(self, user_text: str) -> str | None:
        """Pure Theory-of-Mind check: detect when user brings up an undisclosed private memory."""
        raw = (user_text or "").strip()
        if not raw:
            return None
        full_bi = _cjk_bigrams(raw)
        if len(full_bi) < 4:
            return None
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(raw) if len(c.strip()) >= 5]
        clause_bis = [_cjk_bigrams(c) for c in clauses]

        active = self.store.all_active_memories(limit=300)
        for rec in reversed(active):
            if "user" in rec.known_by or rec.kind in {"semantic_repertoire", "idioculture"}:
                continue
            r_bi = _cjk_bigrams(rec.text)
            if len(r_bi) < 4:
                continue
            # Check whole message AND individual clauses (handles multi-topic messages cleanly)
            full_overlap = len(full_bi & r_bi)
            full_ratio = full_overlap / max(1, min(len(full_bi), len(r_bi)))
            matched = (full_overlap >= 4 and full_ratio >= 0.35) or (
                full_overlap >= 5 and full_ratio >= 0.18
            )
            if not matched:
                for c_bi in clause_bis:
                    if len(c_bi) < 4:
                        continue
                    ov = len(c_bi & r_bi)
                    ratio = ov / max(1, min(len(c_bi), len(r_bi)))
                    if ov >= 4 and ratio >= 0.35:
                        matched = True
                        break
            if matched:
                return f"客观核对：我从未向对方提过这件事（“{rec.text[:48]}”），但对方刚才直接提到了。"
        return None

    def prospective_trigger_candidates(
        self,
        now: datetime,
        *,
        energy_level: float = 0.78,
    ) -> list[dict[str, Any]]:
        """Equal-treatment prospective trigger candidates (ALL memories: private AND shared!).

        Applies Einstein & McDaniel (2005) fatigue physics ONLY to unprompted self-initiated
        monitoring: when `energy_level < 0.35`, unprompted post-event monitoring softens and
        pre-event self-check narrows to imminent 15-45m (while explicit external cues still
        trigger 100% focal retrieval + VAN circuit-breaker!).
        """
        now_cst = to_shanghai(now) or self._clock.now()
        low_energy = float(energy_level) < 0.35
        win_start, win_end = _prospective_query_bounds(now_cst)
        try:
            prosp_rows = self.store.prospective_memories(window_start=win_start, window_end=win_end)
        except TypeError:
            prosp_rows = self.store.prospective_memories()
        out: list[dict[str, Any]] = []
        seen_slots: list[tuple[bool, datetime, set[str]]] = []
        for rec in prosp_rows:
            target = to_shanghai(rec.prospective_at)
            if target is None:
                continue
            delta_min = int(round((target - now_cst).total_seconds() / 60.0))
            pre_hi = 45 if low_energy else 75
            in_pre = 15 <= delta_min <= pre_hi
            in_post = (not low_energy) and (-120 <= delta_min <= -20)
            if not (in_pre or in_post):
                continue
            is_private = "user" not in rec.known_by
            rec_bi = _cjk_bigrams(rec.text)
            is_dup = False
            for prev_priv, prev_t, prev_bi in seen_slots:
                if prev_priv != is_private:
                    continue
                if abs((target - prev_t).total_seconds()) <= 45 * 60:
                    ov = len(rec_bi & prev_bi) / max(1, min(len(rec_bi), len(prev_bi))) if (rec_bi and prev_bi) else 1.0
                    if ov >= 0.30:
                        is_dup = True
                        break
            if is_dup:
                continue
            seen_slots.append((is_private, target, rec_bi))
            slot_key = f"prosp_slot:{'priv:' if is_private else ''}{target.strftime('%Y%m%d%H')}"
            dp = _daypart_zh_mem(target.hour)
            if in_pre:
                span = "马上就快到了" if delta_min <= 25 else "大概就在这一个来小时里"
                out.append(
                    {
                        "dedupe_key": f"prosp_pre:{rec.mem_id}",
                        "slot_key": slot_key,
                        "phase": "pre",
                        "is_private": is_private,
                        "hint": f"之前记挂的事快到点了（还没开始，{span}，{dp}）：{rec.text}",
                    }
                )
            elif in_post:
                out.append(
                    {
                        "dedupe_key": f"prosp_post:{rec.mem_id}",
                        "slot_key": slot_key,
                        "phase": "post",
                        "is_private": is_private,
                        "hint": f"之前记挂的事原定时间刚过去没多久（{dp}）：{rec.text}",
                    }
                )
        return out

    def detect_organic_resonance(
        self,
        stimulus: str,
        *,
        now: datetime,
        silence_gap_hours: float = 0.0,
        lingering_thoughts: list[str] | tuple[str, ...] = (),
        idioculture: list[str] | tuple[str, ...] = (),
        counterpart_threads: list[str] | tuple[str, ...] = (),
        active_affect_dims: tuple[str, ...] | list[str] | set[str] = (),
        relational_asymmetry: bool = False,
        allow_6d_ccrt: bool = True,
    ) -> dict[str, Any] | None:
        """0ms zero-LLM-cost '触景生情' detector using equal-treatment 6D CCRT + shared & private memory echoes.

        Scans ALL lived memories (`idioculture`, `counterpart_threads`, `lingering_thoughts`,
        `semantic_repertoire`, `life_chapter`, private `episodic_self`/`episodic_world`, AND
        shared chat) while labeling private hits `source='private_memory'` so Ring 3 digests them
        privately first rather than cold-broadcasting them on QQ.
        """
        raw = (stimulus or "").strip()
        is_silence_only = not raw
        if raw and (len(raw) < 4 or _LOW_INFO_RE.match(raw)):
            return None

        best: dict[str, Any] | None = None

        # 1. Equal-treatment echo over idioculture / counterpart_threads / lingering_thoughts / ALL memories
        if raw:
            s_bi = _cjk_bigrams(raw)
            if len(s_bi) >= 2:
                for idx, item in enumerate(idioculture):
                    t_bi = _cjk_bigrams(item)
                    if not t_bi:
                        continue
                    ov = len(s_bi & t_bi)
                    ratio = ov / max(1, min(len(s_bi), len(t_bi)))
                    if ov >= 3 or (ov >= 2 and ratio >= 0.28):
                        score = 1800 + ov * 250
                        if best is None or score > best["score"]:
                            best = {
                                "source": "idioculture",
                                "dedupe_key": f"res:idio:{idx}:{hashlib.sha1(raw[:40].encode('utf-8')).hexdigest()[:8]}",
                                "spark": f"刚看到/经历「{raw[:72]}」，突然想到我们之间的老梗/默契「{item[:64]}」",
                                "score": score,
                            }

                for idx, cp_thread in enumerate(counterpart_threads):
                    clean_cp = re.sub(r"^\[\d{2}-\d{2}\]\s*", "", str(cp_thread or "")).strip()
                    t_bi = _cjk_bigrams(clean_cp)
                    if not t_bi:
                        continue
                    ov = len(s_bi & t_bi)
                    ratio = ov / max(1, min(len(s_bi), len(t_bi)))
                    if ov >= 3 or (ov >= 2 and ratio >= 0.26):
                        score = 2100 + ov * 250
                        if best is None or score > best["score"]:
                            best = {
                                "source": "counterpart_thread",
                                "dedupe_key": f"res:cp:{idx}:{hashlib.sha1(raw[:40].encode('utf-8')).hexdigest()[:8]}",
                                "spark": f"刚看到/经历「{raw[:72]}」，突然想起他前阵子提过的事「{clean_cp[:68]}」",
                                "score": score,
                            }

                for idx, thought in enumerate(lingering_thoughts):
                    t_bi = _cjk_bigrams(thought)
                    if not t_bi:
                        continue
                    ov = len(s_bi & t_bi)
                    ratio = ov / max(1, min(len(s_bi), len(t_bi)))
                    if ov >= 3 or (ov >= 2 and ratio >= 0.28):
                        score = 1750 + ov * 240
                        if best is None or score > best["score"]:
                            best = {
                                "source": "lingering_thought",
                                "dedupe_key": f"res:thought:{idx}:{hashlib.sha1(raw[:40].encode('utf-8')).hexdigest()[:8]}",
                                "spark": f"刚看到/经历「{raw[:72]}」，刚好碰上心里还挂着的念头「{thought[:64]}」",
                                "score": score,
                            }

                mem_pool: list[EpisodicMemory] = list(reversed(self.store.all_active_memories(limit=80)))
                seen_pool_ids = {m.mem_id for m in mem_pool}
                if hasattr(self.store, "all_active_memories_by_kind"):
                    for lt_m in reversed(
                        self.store.all_active_memories_by_kind(
                            ("semantic_repertoire", "life_chapter"), limit=120
                        )
                    ):
                        if lt_m.mem_id not in seen_pool_ids:
                            mem_pool.append(lt_m)
                            seen_pool_ids.add(lt_m.mem_id)
                for mem in mem_pool:
                    if mem.kind == "idioculture":
                        continue
                    mem_body = (
                        _split_semantic_repertoire(mem.text)[0]
                        if mem.kind == "semantic_repertoire"
                        else mem.text
                    )
                    m_bi = _cjk_bigrams(mem_body)
                    if len(m_bi) < 3:
                        continue
                    ov = len(s_bi & m_bi)
                    ratio = ov / max(1, min(len(s_bi), len(m_bi)))
                    if ov >= 4 and ratio >= 0.25:
                        score = 1700 + ov * 220
                        is_shared = "user" in mem.known_by
                        if best is None or score > best["score"]:
                            best = {
                                "source": "shared_memory" if is_shared else "private_memory",
                                "dedupe_key": f"res:mem:{mem.mem_id}:{hashlib.sha1(raw[:40].encode('utf-8')).hexdigest()[:8]}",
                                "spark": (
                                    f"刚看到/经历「{raw[:72]}」，突然联想到之前聊过的「{mem_body[:64]}」"
                                    if is_shared
                                    else f"刚看到/经历「{raw[:72]}」，隐约和心里存着的想法/过往「{mem_body[:64]}」撞上了"
                                ),
                                "score": score,
                            }

        # 2. 6-Dimensional CCRT & autobiographical resonance (pure CPU, 0ms!)
        # For non-empty stimulus, score the stimulus strictly on its OWN multi-dimensional text hits
        # (never let unrelated lingering_thoughts inflate a single generic word like "活动"!).
        if not allow_6d_ccrt:
            return best

        try:
            arcs = at.match_causal_arc_resonance(
                query_text=raw,
                active_affect_dims=active_affect_dims,
                silence_gap_hours=silence_gap_hours if is_silence_only else 0.0,
                relational_asymmetry=relational_asymmetry,
                unresolved_texts=tuple(lingering_thoughts) if is_silence_only else (),
            )
        except Exception:
            arcs = []

        if arcs:
            top = arcs[0]
            arc_score = int(top.get("score_bp") or top.get("score") or 0)
            arc_id = str(top.get("arc_id") or "")
            title = str(top.get("title") or "").strip()
            dim_hits = (
                top.get("matched_dims")
                if isinstance(top.get("matched_dims"), dict)
                else (top.get("dim_hits") if isinstance(top.get("dim_hits"), dict) else {})
            )
            if is_silence_only:
                # Prolonged unresolved silence rumination (requires >=18h silence + unresolved thoughts + 6D hit;
                # base 6D state_silence_gap + 2-dim bonus scores 1150 in autobiographical_traces.py)
                if silence_gap_hours >= 18.0 and lingering_thoughts and arc_score >= 1050:
                    now_cst = to_shanghai(now) or self._clock.now()
                    day_half = f"{now_cst.date().isoformat()}:{'pm' if now_cst.hour >= 12 else 'am'}"
                    cand = {
                        "source": "6d_ccrt_rumination",
                        "dedupe_key": f"res:silence:{arc_id}:{day_half}",
                        "spark": (
                            f"已经安静了约 {silence_gap_hours:.0f} 小时，心里挂着的事（{lingering_thoughts[-1][:48]}）"
                            f"隐约勾起过往那段「{title}」的感觉"
                        ),
                        "score": arc_score,
                    }
                    if best is None or cand["score"] > best["score"]:
                        best = cand
            else:
                # Require >=2 genuine text-matched psychological dimensions on the stimulus itself
                # so a single generic noun ("活动"/"室友") can NEVER hijack an unrelated event!
                text_dim_count = sum(
                    1
                    for vals in dim_hits.values()
                    if isinstance(vals, list)
                    and any(not str(v).startswith(("state:", "unr:")) for v in vals)
                )
                if text_dim_count >= 2 and arc_score >= 2000:
                    cand = {
                        "source": "6d_ccrt",
                        "dedupe_key": f"res:6d:{arc_id}:{hashlib.sha1(raw[:40].encode('utf-8')).hexdigest()[:8]}",
                        "spark": f"刚看到/经历「{raw[:72]}」，意外触景生情勾起我心里那段「{title}」的感觉",
                        "score": arc_score,
                    }
                    if best is None or cand["score"] > best["score"]:
                        best = cand

        return best

    async def match_bge_prehistory_resonance(
        self,
        stimulus: str,
        *,
        threshold: float = 0.65,
        exclude_ids: set[str] | tuple[str, ...] = (),
    ) -> dict[str, Any] | None:
        """Zero-LLM local BGE-M3 semantic echo between a live daily event and her 246 20-year memories."""
        raw = (stimulus or "").strip()
        if len(raw) < 8 or not self.prehistory:
            return None
        q_emb = await self.embed_text(raw)
        if not q_emb:
            return None
        excluded = set(exclude_ids)
        best_sim = 0.0
        best_doc: EpisodicMemory | None = None
        for doc in self.prehistory:
            if not doc.embedding or doc.mem_id in excluded:
                continue
            sim = _cosine(q_emb, doc.embedding)
            if sim > best_sim:
                best_sim = sim
                best_doc = doc
        if best_doc is None or best_sim < threshold:
            return None
        return {
            "source": "bge_prehistory",
            "mem_id": best_doc.mem_id,
            "score": round(best_sim, 4),
            "memory_text": best_doc.text,
            "dedupe_key": f"res:bge20y:{best_doc.mem_id}",
            "spark": (
                f"刚刚经历：{raw[:140]}\n"
                f"这个具体瞬间突然勾起我过往真实的一段记忆：{best_doc.text[:220]}"
            ),
        }

    def correct_fact(
        self,
        old_keyword: str,
        new_text: str,
        *,
        now: datetime,
        known_by: set[str] | None = None,
    ) -> EpisodicMemory:
        """Supersede matching active old memories via `store.supersede_memory` and write corrected memory."""
        kw = (old_keyword or "").strip()
        clean_new = (new_text or "").strip()
        now_cst = to_shanghai(now) or self._clock.now()

        active = self.store.all_active_memories(limit=500)
        matched_olds = [m for m in active if kw and kw in m.text]
        inherited_kind = matched_olds[-1].kind if matched_olds else "counterpart_fact"
        resolved_known_by = (
            set(known_by)
            if known_by is not None
            else (set(matched_olds[-1].known_by) if matched_olds else {"self", "user"})
        )
        prospective_dt = extract_prospective_datetime(clean_new, now_cst)
        clean_new = _anchor_if_episodic(clean_new, kind=inherited_kind, ref_now=now_cst, clock=self._clock)

        new_mem = EpisodicMemory(
            mem_id=f"mem:{uuid.uuid4().hex[:12]}",
            kind=inherited_kind,
            text=clean_new,
            occurred_at=now_cst,
            known_by=resolved_known_by,
            embedding=None,
            prospective_at=prospective_dt,
            superseded_by=None,
        )
        self.store.add_memory(new_mem)
        for old in matched_olds:
            self.store.supersede_memory(old.mem_id, new_mem.mem_id)
        nb = self.store.load_notebook()
        updated_anchors, anchors_changed = update_matching_concrete_anchors(
            nb.concrete_anchors,
            kw,
            clean_new,
            now_cst=now_cst,
            is_private=("user" not in resolved_known_by),
        )
        if anchors_changed:
            nb.concrete_anchors = updated_anchors
            self.store.save_notebook(nb, at=now_cst)
        return new_mem

    def retire_semantic_repertoire(
        self,
        keywords: list[str] | tuple[str, ...],
        *,
        now: datetime,
        cue_embeddings: dict[str, list[float] | None] | None = None,
    ) -> int:
        """Retire outdated/superseded `semantic_repertoire` entries matched by cue keywords."""
        cues = [str(k or "").strip() for k in (keywords or ()) if str(k or "").strip()]
        if not cues:
            return 0
        now_cst = to_shanghai(now) or self._clock.now()
        if hasattr(self.store, "all_active_memories_by_kind"):
            active_sems = self.store.all_active_memories_by_kind(("semantic_repertoire",), limit=500)
        else:
            active_sems = [
                r for r in self.store.all_active_memories(limit=500) if r.kind == "semantic_repertoire"
            ]
        marker = f"retired:{now_cst.strftime('%Y%m%d')}"
        retired = 0
        for rec in active_sems:
            body = _split_semantic_repertoire(rec.text)[0]
            if any(
                matches_resolution_cue(
                    body,
                    cue,
                    target_emb=rec.embedding,
                    cue_emb=(cue_embeddings or {}).get(cue),
                )
                or matches_resolution_cue(rec.text, cue)
                for cue in cues
            ):
                self.store.supersede_memory(rec.mem_id, marker)
                retired += 1
        return retired

    def complete_matching_prospective(
        self,
        cues: list[str] | tuple[str, ...],
        *,
        now: datetime,
        cue_embeddings: dict[str, list[float] | None] | None = None,
    ) -> int:
        """Clear `prospective_at` on fulfilled/completed future schedules without deleting memory text."""
        clean_cues = [str(c or "").strip() for c in (cues or ()) if str(c or "").strip()]
        if not clean_cues:
            return 0
        _ = to_shanghai(now) or self._clock.now()
        cleared = 0
        for rec in self.store.prospective_memories():
            if any(
                matches_resolution_cue(
                    rec.text,
                    cue,
                    target_emb=rec.embedding,
                    cue_emb=(cue_embeddings or {}).get(cue),
                    min_lex=_THOUGHT_DUP_LEX_MIN if len(cue) >= 12 else None,
                )
                for cue in clean_cues
            ):
                if hasattr(self.store, "clear_prospective_at"):
                    if self.store.clear_prospective_at(rec.mem_id):
                        cleared += 1
                else:
                    rec.prospective_at = None
                    self.store.add_memory(rec)
                    cleared += 1
        return cleared

    def find_matching_active_memory(
        self,
        text: str,
        *,
        known_by: set[str] | None = None,
        cue_emb: list[float] | None = None,
        kinds: tuple[str, ...] = (
            "episodic_chat",
            "episodic_world",
            "counterpart_fact",
            "self_detail",
        ),
    ) -> EpisodicMemory | None:
        """Find a semantically/lexically equivalent active episodic memory (preferring private `{\"self\"}` first when `known_by is None`)."""
        clean = strip_prompt_line_tags(text) or (text or "").strip()
        if not clean:
            return None
        target_shared = bool(known_by is not None and "user" in known_by)
        first_shared_match: EpisodicMemory | None = None
        for rec in reversed(self.store.all_active_memories(limit=400)):
            if kinds and rec.kind not in kinds:
                continue
            if known_by is not None and ("user" in rec.known_by) != target_shared:
                continue
            rec_clean = strip_prompt_line_tags(rec.text) or rec.text.strip()
            if (
                is_near_duplicate_thought(rec_clean, clean)
                or matches_resolution_cue(
                    rec_clean,
                    clean,
                    target_emb=rec.embedding,
                    cue_emb=cue_emb,
                    min_lex=_THOUGHT_DUP_LEX_MIN,
                )
            ):
                if "user" not in rec.known_by or known_by is not None:
                    return rec
                if first_shared_match is None:
                    first_shared_match = rec
        return first_shared_match

    def reconsolidate_recalled_match(
        self,
        text: str,
        *,
        now: datetime,
        known_by: set[str] | None = None,
        cue_emb: list[float] | None = None,
    ) -> EpisodicMemory | None:
        """Refresh active River trace timestamp when recalled material re-enters working memory."""
        now_cst = to_shanghai(now) or self._clock.now()
        matched = self.find_matching_active_memory(text, known_by=known_by, cue_emb=cue_emb)
        if matched is None:
            return None
        if hasattr(self.store, "touch_memory_timestamp"):
            self.store.touch_memory_timestamp(matched.mem_id, now_cst)
        return matched

    def archive_sunk_working_memory(
        self,
        text: str,
        *,
        kind: str = "episodic_chat",
        occurred_at: datetime,
        known_by: set[str],
    ) -> tuple[EpisodicMemory | None, bool]:
        """Archive a sunk working-memory item into MemoryRiver without creating duplicates or leaking ToM privacy."""
        clean = strip_prompt_line_tags(text) or (text or "").strip()
        if not clean:
            return None, False
        occ_cst = to_shanghai(occurred_at) or self._clock.now()
        clean_kind = (kind or ("episodic_chat" if "user" in (known_by or set()) else "episodic_world")).strip()
        clean = _anchor_if_episodic(clean, kind=clean_kind, ref_now=occ_cst, clock=self._clock)
        final_kb = set(known_by) if known_by else {"self"}
        search_scope = None if "user" in final_kb else {"self"}
        existing = self.find_matching_active_memory(clean, known_by=search_scope)
        if existing is not None:
            if occ_cst > existing.occurred_at and hasattr(self.store, "touch_memory_timestamp"):
                self.store.touch_memory_timestamp(existing.mem_id, occ_cst)
            return existing, False
        mem = EpisodicMemory(
            mem_id=f"mem:{uuid.uuid4().hex[:12]}",
            kind=clean_kind,
            text=clean,
            occurred_at=occ_cst,
            known_by=final_kb,
            embedding=None,
            prospective_at=None,
            superseded_by=None,
        )
        self.store.add_memory(mem)
        return mem, True


__all__ = [
    "ACUTE_TENSION_AFFECT_DIMS",
    "MemoryRiver",
    "_CJK_NOISE_RE",
    "_GENERIC_TEMPORAL_BIGRAMS",
    "_PROMPT_META_TAG_RE",
    "_PROMPT_TRAILING_META_RE",
    "_REL_DATE_ANCHOR_RE",
    "_THOUGHT_BGE_STRONG_MIN",
    "_THOUGHT_BGE_WITH_BIGRAM_MIN",
    "_THOUGHT_LEX_MIN",
    "_UNDERCURRENT_BGE_MIN",
    "_UNDERCURRENT_LEX_MIN",
    "_prehistory_content_bigrams",
    "anchor_relative_dates",
    "asymmetric_content_covered",
    "bigram_overlap_ratio",
    "extract_prospective_datetime",
    "filter_unresolved_by_cues",
    "has_private_projection_marker",
    "infer_active_affect_dims",
    "is_near_duplicate_thought",
    "matches_resolution_cue",
    "resolution_cue_bigrams",
    "semantic_content_covered",
    "strip_prompt_line_tags",
    "thought_bigrams",
    "update_matching_concrete_anchors",
]
