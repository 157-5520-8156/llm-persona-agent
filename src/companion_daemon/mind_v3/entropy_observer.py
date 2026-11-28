"""Ultra-restrained 0ms local conversational information-entropy observer for Mind v3.

Design invariants (strictly non-intrusive & anti-usurpation):
- Silent (`None`) on ~90%+ of ordinary turns (zero token overhead, never steals agency).
- NEVER outputs numeric scores, telemetry, or behavioral commands (e.g. "建议不回").
- Triple safety exemption protects short-but-emotionally-loaded human messages
  ("算了", "没事", "想你了", "难受", "你忙吧", "晚安", active dominant_tide, or recent vulnerability)
  from EVER being mislabeled as low-information dead ends.
- Surfaces at most ONE neutral factual observation ONLY when a message adds essentially zero
  new information, entities, stance, or conversational hook.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

_URL_RE = re.compile(r"https?://|\bBV1[0-9A-Za-z]{9}\b", re.IGNORECASE)
_MEDIA_PLACEHOLDER_RE = re.compile(r"^\[[^\]]{1,48}\]$")
_QUESTION_RE = re.compile(
    r"[?？]|(?:吗|么|啥|什么|怎么|咋|哪儿|哪里|哪个|哪部|哪家|谁|几点|几个|多少|为啥|为什么|是不是|要不要|有没有|行不行|能不能|干嘛|干啥|吃啥|去哪)"
)
_WHITESPACE_PUNCT_RE = re.compile(r"[\s，。、；：:!！~～…·,.()（）「」『』“”\"'—\-]+")

# Short-but-loaded emotional, relational, apology, boundary, or farewell expressions that MUST be
# exempted so a mathematical observer NEVER flattens human subtext into "low information".
_EMOTIONAL_OR_RELATIONAL_EXEMPT_RE = re.compile(
    r"(?:"
    r"算了|没事|没关系|难受|不开心|委屈|烦死|好烦|好累|累死|崩了|崩溃|想你|想见|"
    r"别说了|不聊了|不想聊|你忙吧|去忙吧|先忙|滚|闭嘴|讨厌|生气|别理|对不起|抱歉|"
    r"晚安|早安|早点睡|先睡了|睡了|我去睡|洗漱|走了|拜拜|再见|谢谢|谢了|多谢|"
    r"喜欢|开心|高兴|抱抱|哭了|气死|心疼|加油|辛苦|保重|注意|小心|冷死|热死|饿死|困死|"
    r"绕死了|不想|不要|真好|太惨|好惨|笑死|离谱|厉害|牛啊|绝了"
    r")"
)

# Pure backchannel / low-content filler phrases that carry virtually zero new topic payload.
_BACKCHANNEL_PHRASES: tuple[str, ...] = (
    "听着挺绕",
    "听不懂",
    "不太懂",
    "没听懂",
    "有点绕",
    "挺绕的",
    "有道理",
    "原来如此",
    "知道了",
    "我知道了",
    "明白了",
    "了解了",
    "没啥事",
    "随便吧",
    "无所谓",
    "差不多",
    "那倒是",
    "倒也是",
    "也是哈",
    "确实是",
    "确实啊",
    "这样啊",
    "这样呀",
    "这样哦",
    "好吧",
    "好叭",
    "好呀",
    "好的",
    "行吧",
    "行叭",
    "行啊",
    "可以的",
    "可以啊",
    "还行吧",
    "一般般",
    "懂了",
    "确实",
    "也是",
    "对呀",
    "对啊",
    "对的",
    "是啊",
    "是呀",
    "是的",
    "嗯嗯",
    "哦哦",
    "噢噢",
    "哈哈",
    "呵呵",
    "好嘞",
    "行嘞",
    "成吧",
    "看你",
)
_FILLER_CHARS_RE = re.compile(r"[嗯哦噢啊呀吧呢嘛啦哇呐哟诶欸哈呵嘿唔呃就也是对行好挺蛮还倒这那样呢的了着过都]")

_RECENT_VULNERABILITY_RE = re.compile(
    r"(?:难受|委屈|自卑|焦虑|发慌|愧疚|压力大|吵架|绝交|生病|闪了腰|撑不住|不想说|害怕|孤单|失落|哭|对不起|抱歉|家里.*难)"
)


@dataclass(frozen=True, slots=True)
class EntropyObservation:
    """Purely factual perceptual result (silent unless `is_low_entropy` is True)."""

    is_low_entropy: bool = False
    reason: str = ""
    note: str | None = None


def _strip_noise(text: str) -> str:
    return _WHITESPACE_PUNCT_RE.sub("", (text or "").strip())


def _extract_prior_content_chars(prior_texts: Sequence[str]) -> set[str]:
    chars: set[str] = set()
    for raw in prior_texts[-4:]:
        clean = _strip_noise(str(raw or ""))
        for ch in clean:
            if "\u4e00" <= ch <= "\u9fff" or ch.isalnum():
                chars.add(ch.lower())
    return chars


def _residual_content_chars(clean: str, prior_chars: set[str]) -> list[str]:
    """Return content-bearing characters remaining after removing backchannel phrases, filler & prior echo."""
    rem = clean
    for phrase in _BACKCHANNEL_PHRASES:
        if phrase in rem:
            rem = rem.replace(phrase, "")
    rem = _FILLER_CHARS_RE.sub("", rem)
    out: list[str] = []
    for ch in rem:
        if not ("\u4e00" <= ch <= "\u9fff" or ch.isalnum()):
            continue
        if ch.lower() in prior_chars:
            continue
        out.append(ch)
    return out


def observe_message_entropy(
    *,
    current_text: str,
    prior_turn_texts: Sequence[str] = (),
    prior_counterpart_texts: Sequence[str] = (),
    has_media: bool = False,
    has_dominant_tide: bool = False,
) -> EntropyObservation:
    """Return a whisper-quiet factual observation ONLY on clear low-entropy dead-end turns.

    Always returns `EntropyObservation(is_low_entropy=False, note=None)` for:
    - empty or media-bearing turns;
    - questions, invitations, or URLs;
    - emotionally or relationally loaded short phrases;
    - turns occurring under an active `dominant_tide` or right after vulnerability/conflict;
    - ordinary messages carrying real new content.
    """
    raw = (current_text or "").strip()
    if not raw or has_media or _MEDIA_PLACEHOLDER_RE.match(raw):
        return EntropyObservation()
    if has_dominant_tide:
        return EntropyObservation()
    if _URL_RE.search(raw) or _QUESTION_RE.search(raw):
        return EntropyObservation()
    if _EMOTIONAL_OR_RELATIONAL_EXEMPT_RE.search(raw):
        return EntropyObservation()

    # Protect delicate moments right after emotional vulnerability or conflict
    for prev in list(prior_turn_texts)[-3:]:
        if _RECENT_VULNERABILITY_RE.search(str(prev or "")):
            return EntropyObservation()

    clean = _strip_noise(raw)
    if not clean:
        return EntropyObservation()

    # Messages with substantial length almost never qualify as dead-end low-entropy backchannels
    if len(clean) > 12:
        return EntropyObservation()

    prior_chars = _extract_prior_content_chars(prior_turn_texts)
    residual = _residual_content_chars(clean, prior_chars)

    # Case A: Single-turn pure backchannel / dead-end closure (<=10 chars, <=1 novel content char)
    if len(clean) <= 10 and len(residual) <= 1:
        # Guard against short standalone concrete nouns/verbs (e.g. "咖啡", "加班", "看书", "下雨了")
        # Only trigger if the stripped text itself is tiny (<=3 chars filler) OR matched a backchannel
        # phrase OR echoed prior turn content.
        matched_backchannel = any(p in clean for p in _BACKCHANNEL_PHRASES)
        non_filler = _FILLER_CHARS_RE.sub("", clean)
        echo_only = bool(non_filler) and all(ch.lower() in prior_chars for ch in non_filler)
        pure_filler = len(non_filler) == 0
        if pure_filler or matched_backchannel or echo_only:
            return EntropyObservation(
                is_low_entropy=True,
                reason="low_entropy_closure",
                note="客观语境观察：对方这句几乎没带新话头或新信息",
            )

    # Case B: Consecutive low-novelty decay across 2 counterpart turns (both short, no new hook)
    if prior_counterpart_texts:
        prev_cp = _strip_noise(str(prior_counterpart_texts[-1] or ""))
        if (
            1 <= len(prev_cp) <= 10
            and not _QUESTION_RE.search(str(prior_counterpart_texts[-1] or ""))
            and len(residual) <= 2
            and (len(residual) / max(1, len(clean))) < 0.25
        ):
            return EntropyObservation(
                is_low_entropy=True,
                reason="sustained_low_entropy",
                note="客观语境观察：连续两轮都几乎没有新话头或新信息推进",
            )

    return EntropyObservation()


__all__ = ["EntropyObservation", "observe_message_entropy"]
