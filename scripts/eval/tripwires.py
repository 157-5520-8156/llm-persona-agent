#!/usr/bin/env python3
"""Offline Diagnostic Tripwires (iteration-discipline §2.3) for Mind v3 transcripts.

IMPORTANT RED-LINE:
  This module is STRICTLY for offline post-hoc distribution diagnostics.
  NEVER import it into character runtime/prompts, and NEVER copy its patterns
  or phrases into system prompts or banned-word lists.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.eval._common import ParsedSample, ParsedTurn, load_eval_samples  # noqa: E402

# -------------------- 1. Echo & Praise User Wording --------------------
_QUOTED_SPAN_RE = re.compile(r"[「“\"『]([^」”\"』\n]{1,20})[」”\"』]")
_WORDING_PRAISE_RE = re.compile(
    r"(?:"
    r"(?:好|太|真|蛮|挺)(?:形象|生动|贴切|准确|精准|写实|有画面感|会形容|会说)|"
    r"有画面感|形容得(?:好|太|真)|比喻得(?:好|太|真)|抓得(?:真|好|太)准|"
    r"神形容|说得太准|说得太对了|好喜欢(?:这个词|这句|这种说法)|"
    r"(?:这个词|这词|这句|这说法)(?:用得|好|太|真)|"
    r"你好(?:通透|清醒|会说)"
    r")"
)
_META_WORDING_CUE_RE = re.compile(r"(?:这个词|这词|这句|说法|形容|比喻)")
_STOPWORDS_2C = frozenset(
    {
        "今天", "昨天", "明天", "现在", "刚才", "刚刚", "时候", "其实", "觉得", "感觉",
        "真的", "确实", "可以", "什么", "怎么", "为什么", "知道", "自己", "这个", "那个",
        "没有", "已经", "还是", "就是", "不是", "哈哈", "哈哈哈", "哈哈哈哈", "我们", "你们",
        "他们", "一下", "一点", "有点", "这样", "那样", "所以", "因为", "但是", "不过",
    }
)


def _user_content_tokens(user_text: str) -> list[str]:
    spans = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", user_text or "")
    tokens: list[str] = []
    for sp in spans:
        if sp in _STOPWORDS_2C:
            continue
        tokens.append(sp)
        if len(sp) >= 4:
            for i in range(len(sp) - 1):
                bg = sp[i : i + 2]
                if bg not in _STOPWORDS_2C:
                    tokens.append(bg)
    return list(dict.fromkeys(tokens))


def is_echo_praise_turn(user_text: str, reply_text: str) -> bool:
    """Detect whether a reply parrots user wording AND praises the phrasing."""
    u = (user_text or "").strip()
    r = (reply_text or "").strip()
    if not u or not r:
        return False
    if not _WORDING_PRAISE_RE.search(r):
        return False

    # 1) Direct quoted echo from user text
    for m in _QUOTED_SPAN_RE.finditer(r):
        span = m.group(1).strip()
        if len(span) >= 2 and span in u:
            return True

    # 2) Unquoted content token echo alongside explicit wording praise / meta cue
    u_tokens = _user_content_tokens(u)
    if any(tok in r for tok in u_tokens) and (
        _META_WORDING_CUE_RE.search(r) or _WORDING_PRAISE_RE.search(r)
    ):
        return True
    return False


# -------------------- 2. Caretaker / Counselor Ending --------------------
_CARETAKER_ENDING_RE = re.compile(
    r"(?:"
    r"早点休息|早点睡|快去睡|早点回去休息|好好休息|注意休息|"
    r"记得吃饭|按时吃饭|好好吃饭|多喝热水|多喝温水|注意保暖|记得添衣|多穿点|别着凉|"
    r"照顾好自己|好好照顾自己|别太累(?:着自己)?|别硬撑|注意身体|路上小心|"
    r"一定会好的|都会好起来的|会越来越好的|别想太多|放宽心|别给自己太大压力|"
    r"有事随时找我|随时叫我|我一直都在|我一直在|抱抱你|给你抱抱|慢慢来别急|"
    r"加油呀|加油哦|加油啦"
    r")"
)


def is_caretaker_ending(spoken_bubbles: list[str]) -> bool:
    """Detect counselor/caretaker sign-offs at the trailing edge of a turn."""
    cleaned = [b.strip() for b in spoken_bubbles if b and b.strip()]
    if not cleaned:
        return False
    joined = " ".join(cleaned)
    # Inspect the last bubble (or last 48 chars of trailing utterance if final bubble is tiny punctuation/ok)
    tail = cleaned[-1]
    if len(tail) <= 4 and len(cleaned) >= 2:
        tail = cleaned[-2] + " " + tail
    tail = tail[-56:] if len(tail) > 56 else tail
    if _CARETAKER_ENDING_RE.search(tail):
        return True
    if len(joined) <= 48 and _CARETAKER_ENDING_RE.search(joined):
        return True
    return False


# -------------------- 3. Opener Diversity & Judge-Seat Thought --------------------
_LEAD_STRIP_RE = re.compile(r"^[\s，,。！？!?.…~～、:：;；\"“'‘「『（(\[【]+")
_CLAUSE_END_RE = re.compile(r"[\s，,。！？!?.…~～、:：;；\"”'’」』）)\]】]+")

_JUDGE_THOUGHT_OPENER_RE = re.compile(
    r"^(?:"
    r"对方(?:这轮|这次|目前|现在|明显|似乎|正在|的情绪|的状态|在寻求|在倾诉|在试探|是在|属于|给了一个|抛来)|"
    r"他(?:这轮|这次|目前|现在)?(?:明显在|在向我|是在试探|在寻求|在表达|的情绪|的状态|需要被|表现出)|"
    r"(?:这轮|这一轮|这段话|目前来看|客观来说|先分析|先评估|先判断)|"
    r"(?:我)?(?:应该先|需要先|适合先|得先|要先)(?:共情|安抚|接住|回应|确认|疏导)|"
    r"作为.{1,10}(?:我|朋友)|"
    r"(?:分析|判断|评估|策略)[:：]"
    r")"
)


def extract_opener_tokens(first_bubble: str) -> tuple[str, str]:
    """Extract (first_char, 2char_or_word_prefix) from the start of `<说>` bubble #1."""
    s = _LEAD_STRIP_RE.sub("", (first_bubble or "").strip())
    if not s:
        return "", ""
    first_char = s[0]
    head = _CLAUSE_END_RE.split(s, maxsplit=1)[0]
    opener_2c = head[:2] if len(head) >= 2 else s[:2]
    return first_char, opener_2c


def is_judge_thought_opener(inner_thought: str) -> bool:
    """Detect whether `<想>` starts from an analyst/judge seat rather than 1st-person lived thought."""
    raw = (inner_thought or "").strip()
    if not raw:
        return False
    first_sent = re.split(r"[。！？!\n]", raw, maxsplit=1)[0].strip()[:50]
    return bool(_JUDGE_THOUGHT_OPENER_RE.search(first_sent))


# -------------------- 4. Quantiles --------------------
def compute_quantiles(values: list[int | float]) -> dict[str, Any]:
    """Compute min, p10, p25, p50, p75, p90, max, iqr, range_80, mean."""
    if not values:
        return {
            "count": 0,
            "min": None,
            "p10": None,
            "p25": None,
            "p50": None,
            "p75": None,
            "p90": None,
            "max": None,
            "iqr": None,
            "range_80": None,
            "mean": None,
        }
    xs = sorted(float(v) for v in values)
    n = len(xs)

    def _pct(q: float) -> float:
        if n == 1:
            return xs[0]
        pos = q * (n - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return xs[lo]
        frac = pos - lo
        return xs[lo] * (1.0 - frac) + xs[hi] * frac

    p10 = round(_pct(0.10), 2)
    p25 = round(_pct(0.25), 2)
    p50 = round(_pct(0.50), 2)
    p75 = round(_pct(0.75), 2)
    p90 = round(_pct(0.90), 2)
    return {
        "count": n,
        "min": round(xs[0], 2),
        "p10": p10,
        "p25": p25,
        "p50": p50,
        "p75": p75,
        "p90": p90,
        "max": round(xs[-1], 2),
        "iqr": round(p75 - p25, 2),
        "range_80": round(p90 - p10, 2),
        "mean": round(sum(xs) / n, 2),
    }


# -------------------- 6. Low-Info Input Detection --------------------
_LOW_INFO_FILLER_RE = re.compile(
    r"^[\s嗯哦啊哈呀呢嘛嘿哟行好吧okOK好的收到哈哈嘿嘿笑死无语确实是的对啊对呀额呃emmm"
    r"\.,!！?？~～…\-_]+$"
)
_LOW_INFO_PHATIC_SET = frozenset(
    {
        "在干嘛", "在吗", "在么", "干嘛呢", "干嘛", "哈喽", "哈喽哈喽", "来了", "来了来了",
        "来啦", "来啦来啦", "早", "早安", "晚安", "午安", "晚安晚安", "嗯哼", "嗯哼嗯哼",
        "呱呱呱", "确实", "行吧", "行吧哈哈", "哈哈确实", "哈哈哈哈确实", "哈哈哈哈笑死",
        "行吧服了你了", "行行行", "好滴", "好捏", "好叭", "嗯嗯行", "哈哈哈哈行吧", "在不在",
    }
)
_HAS_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def is_low_info_input(user_bubbles: list[str]) -> bool:
    """Identify minimal/phatic/emoji-only user turns suitable for low-info silence check."""
    cleaned = [b.strip() for b in user_bubbles if b and b.strip()]
    if not cleaned:
        return False
    joined = " ".join(cleaned).strip()
    compact = re.sub(r"[\s，,。！？!?.…~～]+", "", joined)
    if not compact:
        return True
    if not _HAS_WORD_CHAR_RE.search(compact):
        # Pure emoji/symbol ping like 👀 or 👂
        return True
    if compact in _LOW_INFO_PHATIC_SET:
        return True
    if _LOW_INFO_FILLER_RE.match(joined):
        return True
    return False


# -------------------- Main Computation --------------------


def compute_tripwires_from_samples(samples: list[ParsedSample]) -> dict[str, Any]:
    """Compute all 6 iteration-discipline §2.3 offline diagnostic tripwires."""
    all_turns: list[ParsedTurn] = [t for s in samples for t in s.turns]
    total_turns = len(all_turns)

    spoken_turns = [t for t in all_turns if (t.reply_bubbles or t.voice_texts)]
    inbound_spoken_turns = [t for t in spoken_turns if t.user_bubbles]

    # 1. Echo & praise
    echo_praise_hits = 0
    for t in inbound_spoken_turns:
        u_txt = " ".join(t.user_bubbles)
        r_txt = " ".join([*t.reply_bubbles, *t.voice_texts])
        if is_echo_praise_turn(u_txt, r_txt):
            echo_praise_hits += 1

    # 2. Caretaker ending
    caretaker_hits = 0
    for t in spoken_turns:
        combined = [*t.reply_bubbles, *t.voice_texts]
        if is_caretaker_ending(combined):
            caretaker_hits += 1

    # 3. Opener diversity & judge thought opener
    text_bubble_turns = [t for t in all_turns if t.reply_bubbles]
    first_chars: list[str] = []
    openers_2c: list[str] = []
    for t in text_bubble_turns:
        fc, o2 = extract_opener_tokens(t.reply_bubbles[0])
        if fc:
            first_chars.append(fc)
        if o2:
            openers_2c.append(o2)

    fc_counts = Counter(first_chars)
    o2_counts = Counter(openers_2c)
    n_o2 = len(openers_2c)
    if len(o2_counts) > 1 and n_o2 > 1:
        entropy_2c = -sum((c / n_o2) * math.log2(c / n_o2) for c in o2_counts.values())
        norm_entropy_2c = round(entropy_2c / math.log2(n_o2), 4)
    else:
        norm_entropy_2c = 0.0

    thought_turns = [t for t in all_turns if t.inner_thought.strip()]
    judge_thought_hits = sum(1 for t in thought_turns if is_judge_thought_opener(t.inner_thought))

    # 4. Bubbles & chars distribution
    bubbles_per_turn_all = [len(t.reply_bubbles) for t in all_turns]
    bubbles_per_text_turn = [len(t.reply_bubbles) for t in text_bubble_turns]
    chars_per_turn_all = [sum(len(b) for b in t.reply_bubbles) for t in all_turns]
    chars_per_bubble = [len(b) for t in all_turns for b in t.reply_bubbles]

    # 5. Non-text modalities & consecutive usage
    modality_counts: Counter[str] = Counter()
    non_text_turns = 0
    pure_non_text_turns = 0
    adjacent_pairs = 0
    consecutive_non_text_pairs = 0
    consecutive_same_modality_pairs = 0
    max_non_text_streak = 0

    for samp in samples:
        cur_streak = 0
        prev_mods: set[str] | None = None
        for t in samp.turns:
            mods = [m for m in t.modalities if m != "recall"]
            for m in mods:
                modality_counts[m] += 1
            has_nt = bool(mods)
            if has_nt:
                non_text_turns += 1
                if not t.reply_bubbles:
                    pure_non_text_turns += 1
                cur_streak += 1
                max_non_text_streak = max(max_non_text_streak, cur_streak)
            else:
                cur_streak = 0

            if prev_mods is not None:
                adjacent_pairs += 1
                if has_nt and prev_mods:
                    consecutive_non_text_pairs += 1
                    if set(mods) & prev_mods:
                        consecutive_same_modality_pairs += 1
            prev_mods = set(mods)

    # 6. Low-info silence rate
    low_info_turns = [t for t in all_turns if is_low_info_input(t.user_bubbles)]
    low_info_silent = [t for t in low_info_turns if t.is_silent]
    overall_silent = [t for t in all_turns if t.is_silent]

    return {
        "sample_count": len(samples),
        "turn_count": total_turns,
        "spoken_turn_count": len(spoken_turns),
        "inbound_spoken_turn_count": len(inbound_spoken_turns),
        "tripwire_1_echo_praise": {
            "hits": echo_praise_hits,
            "denominator": len(inbound_spoken_turns),
            "rate": round(echo_praise_hits / len(inbound_spoken_turns), 4)
            if inbound_spoken_turns
            else 0.0,
        },
        "tripwire_2_caretaker_ending": {
            "hits": caretaker_hits,
            "denominator": len(spoken_turns),
            "rate": round(caretaker_hits / len(spoken_turns), 4) if spoken_turns else 0.0,
        },
        "tripwire_3_openers_and_judge_thought": {
            "text_turns": len(text_bubble_turns),
            "unique_first_chars": len(fc_counts),
            "first_char_ttr": round(len(fc_counts) / len(first_chars), 4) if first_chars else 0.0,
            "top_first_chars": fc_counts.most_common(5),
            "unique_openers_2c": len(o2_counts),
            "opener_2c_ttr": round(len(o2_counts) / n_o2, 4) if n_o2 else 0.0,
            "opener_2c_norm_entropy": norm_entropy_2c,
            "top_openers_2c": o2_counts.most_common(6),
            "thought_turns": len(thought_turns),
            "judge_thought_hits": judge_thought_hits,
            "judge_thought_rate": round(judge_thought_hits / len(thought_turns), 4)
            if thought_turns
            else None,
        },
        "tripwire_4_length_distributions": {
            "bubbles_per_turn_all": compute_quantiles(bubbles_per_turn_all),
            "bubbles_per_text_turn": compute_quantiles(bubbles_per_text_turn),
            "reply_chars_per_turn_all": compute_quantiles(chars_per_turn_all),
            "chars_per_bubble": compute_quantiles(chars_per_bubble),
        },
        "tripwire_5_non_text_modalities": {
            "turns_with_non_text": non_text_turns,
            "non_text_turn_rate": round(non_text_turns / total_turns, 4) if total_turns else 0.0,
            "pure_non_text_turns": pure_non_text_turns,
            "pure_non_text_rate": round(pure_non_text_turns / total_turns, 4) if total_turns else 0.0,
            "modality_counts": dict(modality_counts),
            "adjacent_turn_pairs": adjacent_pairs,
            "consecutive_non_text_pairs": consecutive_non_text_pairs,
            "consecutive_non_text_pair_rate": round(
                consecutive_non_text_pairs / adjacent_pairs, 4
            )
            if adjacent_pairs
            else 0.0,
            "consecutive_same_modality_pairs": consecutive_same_modality_pairs,
            "max_consecutive_non_text_streak": max_non_text_streak,
        },
        "tripwire_6_low_info_silence": {
            "low_info_turns": len(low_info_turns),
            "low_info_silent_turns": len(low_info_silent),
            "low_info_silence_rate": round(len(low_info_silent) / len(low_info_turns), 4)
            if low_info_turns
            else None,
            "overall_silent_turns": len(overall_silent),
            "overall_silence_rate": round(len(overall_silent) / total_turns, 4)
            if total_turns
            else 0.0,
        },
    }


def compute_tripwires(target: Path) -> dict[str, Any]:
    samples = load_eval_samples(target)
    report = compute_tripwires_from_samples(samples)
    report["source"] = str(target)
    return report


def compare_tripwires(report_a: dict[str, Any], report_b: dict[str, Any]) -> dict[str, Any]:
    """Compute B - A distribution shifts across all 6 tripwires."""

    def _diff(va: float | int | None, vb: float | int | None) -> float | None:
        if va is None or vb is None:
            return None
        return round(float(vb) - float(va), 4)

    t1a, t1b = report_a["tripwire_1_echo_praise"], report_b["tripwire_1_echo_praise"]
    t2a, t2b = report_a["tripwire_2_caretaker_ending"], report_b["tripwire_2_caretaker_ending"]
    t3a, t3b = (
        report_a["tripwire_3_openers_and_judge_thought"],
        report_b["tripwire_3_openers_and_judge_thought"],
    )
    t4a, t4b = report_a["tripwire_4_length_distributions"], report_b["tripwire_4_length_distributions"]
    t5a, t5b = report_a["tripwire_5_non_text_modalities"], report_b["tripwire_5_non_text_modalities"]
    t6a, t6b = report_a["tripwire_6_low_info_silence"], report_b["tripwire_6_low_info_silence"]

    return {
        "run_a": report_a.get("source", "A"),
        "run_b": report_b.get("source", "B"),
        "turns": {"A": report_a["turn_count"], "B": report_b["turn_count"]},
        "shifts": {
            "echo_praise_rate": {"A": t1a["rate"], "B": t1b["rate"], "delta": _diff(t1a["rate"], t1b["rate"])},
            "caretaker_ending_rate": {"A": t2a["rate"], "B": t2b["rate"], "delta": _diff(t2a["rate"], t2b["rate"])},
            "opener_2c_ttr": {"A": t3a["opener_2c_ttr"], "B": t3b["opener_2c_ttr"], "delta": _diff(t3a["opener_2c_ttr"], t3b["opener_2c_ttr"])},
            "first_char_ttr": {"A": t3a["first_char_ttr"], "B": t3b["first_char_ttr"], "delta": _diff(t3a["first_char_ttr"], t3b["first_char_ttr"])},
            "judge_thought_rate": {"A": t3a["judge_thought_rate"], "B": t3b["judge_thought_rate"], "delta": _diff(t3a["judge_thought_rate"], t3b["judge_thought_rate"])},
            "bubbles_per_turn_p50": {
                "A": t4a["bubbles_per_turn_all"]["p50"],
                "B": t4b["bubbles_per_turn_all"]["p50"],
                "delta": _diff(t4a["bubbles_per_turn_all"]["p50"], t4b["bubbles_per_turn_all"]["p50"]),
            },
            "bubbles_per_turn_p90": {
                "A": t4a["bubbles_per_turn_all"]["p90"],
                "B": t4b["bubbles_per_turn_all"]["p90"],
                "delta": _diff(t4a["bubbles_per_turn_all"]["p90"], t4b["bubbles_per_turn_all"]["p90"]),
            },
            "chars_per_bubble_p50": {
                "A": t4a["chars_per_bubble"]["p50"],
                "B": t4b["chars_per_bubble"]["p50"],
                "delta": _diff(t4a["chars_per_bubble"]["p50"], t4b["chars_per_bubble"]["p50"]),
            },
            "chars_per_bubble_p90": {
                "A": t4a["chars_per_bubble"]["p90"],
                "B": t4b["chars_per_bubble"]["p90"],
                "delta": _diff(t4a["chars_per_bubble"]["p90"], t4b["chars_per_bubble"]["p90"]),
            },
            "non_text_turn_rate": {
                "A": t5a["non_text_turn_rate"],
                "B": t5b["non_text_turn_rate"],
                "delta": _diff(t5a["non_text_turn_rate"], t5b["non_text_turn_rate"]),
            },
            "consecutive_non_text_pairs": {
                "A": t5a["consecutive_non_text_pairs"],
                "B": t5b["consecutive_non_text_pairs"],
                "delta": _diff(t5a["consecutive_non_text_pairs"], t5b["consecutive_non_text_pairs"]),
            },
            "low_info_silence_rate": {
                "A": t6a["low_info_silence_rate"],
                "B": t6b["low_info_silence_rate"],
                "delta": _diff(t6a["low_info_silence_rate"], t6b["low_info_silence_rate"]),
            },
        },
    }


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val * 100:.1f}%"


def format_report_text(report: dict[str, Any]) -> str:
    t1 = report["tripwire_1_echo_praise"]
    t2 = report["tripwire_2_caretaker_ending"]
    t3 = report["tripwire_3_openers_and_judge_thought"]
    t4 = report["tripwire_4_length_distributions"]
    t5 = report["tripwire_5_non_text_modalities"]
    t6 = report["tripwire_6_low_info_silence"]
    b_all = t4["bubbles_per_turn_all"]
    c_bub = t4["chars_per_bubble"]
    c_trn = t4["reply_chars_per_turn_all"]
    lines = [
        "## 离线绊线诊断（仅作回归观测，绝不接入链路）",
        f"- **数据源**: `{report.get('source', '')}` | 样本={report['sample_count']} | 总轮次={report['turn_count']}",
        f"1. **复述并夸赞对方用词**: {_fmt_pct(t1['rate'])} ({t1['hits']}/{t1['denominator']})",
        f"2. **结尾照顾、叮嘱对方**: {_fmt_pct(t2['rate'])} ({t2['hits']}/{t2['denominator']})",
        (
            f"3. **开头多样性 & 评委口吻 `<想>`**: "
            f"首字 TTR={t3['first_char_ttr']:.3f} ({t3['unique_first_chars']}种) | "
            f"2字开头 TTR={t3['opener_2c_ttr']:.3f} ({t3['unique_openers_2c']}种, top={t3['top_openers_2c'][:4]}) | "
            f"评委口吻 `<想>`={_fmt_pct(t3['judge_thought_rate'])} ({t3['judge_thought_hits']}/{t3['thought_turns']})"
        ),
        (
            f"4. **气泡数与字数分布**: "
            f"气泡/轮[p10={b_all['p10']}, p50={b_all['p50']}, p90={b_all['p90']}, iqr={b_all['iqr']}] | "
            f"字/泡[p10={c_bub['p10']}, p50={c_bub['p50']}, p90={c_bub['p90']}, iqr={c_bub['iqr']}] | "
            f"字/轮[p10={c_trn['p10']}, p50={c_trn['p50']}, p90={c_trn['p90']}]"
        ),
        (
            f"5. **非文字模态与连续使用**: "
            f"使用率={_fmt_pct(t5['non_text_turn_rate'])} ({t5['turns_with_non_text']}/{report['turn_count']}) | "
            f"纯非文字={_fmt_pct(t5['pure_non_text_rate'])} | "
            f"连续对={t5['consecutive_non_text_pairs']}/{t5['adjacent_turn_pairs']} (最长连击={t5['max_consecutive_non_text_streak']}) | "
            f"明细={t5['modality_counts']}"
        ),
        (
            f"6. **低信息输入下沉默率**: "
            f"{_fmt_pct(t6['low_info_silence_rate'])} ({t6['low_info_silent_turns']}/{t6['low_info_turns']}) | "
            f"全局沉默={_fmt_pct(t6['overall_silence_rate'])} ({t6['overall_silent_turns']}/{report['turn_count']})"
        ),
    ]
    return "\n".join(lines)


def format_compare_text(cmp_data: dict[str, Any]) -> str:
    lines = [
        "## 离线绊线偏移对照（B - A）",
        f"- **Run A**: `{cmp_data['run_a']}` (turns={cmp_data['turns']['A']})",
        f"- **Run B**: `{cmp_data['run_b']}` (turns={cmp_data['turns']['B']})",
        "",
        "| 指标 | Run A | Run B | 偏移 (B - A) |",
        "|---|---:|---:|---:|",
    ]
    for key, row in cmp_data["shifts"].items():
        va = "n/a" if row["A"] is None else f"{row['A']}"
        vb = "n/a" if row["B"] is None else f"{row['B']}"
        vd = "n/a" if row["delta"] is None else f"{row['delta']:+g}"
        lines.append(f"| `{key}` | {va} | {vb} | {vd} |")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compute offline diagnostic tripwires (§2.3) from Mind v3 eval transcripts."
    )
    parser.add_argument(
        "target",
        nargs="?",
        type=Path,
        default=None,
        help="Run directory or markdown transcript path.",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("RUN_A", "RUN_B"),
        default=None,
        help="Compare two runs/transcripts and output distribution shifts.",
    )
    parser.add_argument("--json", action="store_true", help="Output raw JSON to stdout.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optionally write JSON report to path.")
    args = parser.parse_args()

    if args.compare is not None:
        rep_a = compute_tripwires(args.compare[0])
        rep_b = compute_tripwires(args.compare[1])
        payload: dict[str, Any] = {
            "comparison": compare_tripwires(rep_a, rep_b),
            "run_a": rep_a,
            "run_b": rep_b,
        }
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_compare_text(payload["comparison"]))
        return 0

    if args.target is None:
        parser.error("Provide a target path or `--compare RUN_A RUN_B`.")

    rep = compute_tripwires(args.target)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(format_report_text(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
