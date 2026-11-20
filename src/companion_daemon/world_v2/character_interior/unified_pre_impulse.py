from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import re
import secrets
from typing import Any

from ...llm import model_call_scope

logger = logging.getLogger(__name__)

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.S)

_PASS1_UNIFIED_FLASH_SUFFIX = (
    "[开口前的瞬时念头展开]\n"
    "此刻尚未敲字，也尚未进入正式回复函数。请完全站在上面同一份真实处境、精力带宽与二十岁女生私聊的自然节奏里，先自然泛起 4 个方向彼此不同的第一瞬间念头"
    "（自然覆盖：极短的一句直接本能反应或单丢个表情/贴表情；只顺手抓住对方话里戳中自己的一个小点接茬而不必面面俱到；顺着自己眼下的事或情绪反客为主接话；以及先简短应一声、隔几十秒想到新点再用 come_back 补一句或直接展开聊两句。不写旁白式点评、不写漂亮话、不刻意脑补），"
    "每条用 5 到 22 字第一人称大白话写，并标出各自的直觉概率 p（总和约 1.0）。\n"
    '只输出一个合法 JSON 对象：{"flashes":[{"thought":"...","p":0.45},{"thought":"...","p":0.27},{"thought":"...","p":0.18},{"thought":"...","p":0.10}]}\n'
    "不编造未发生的新经历，不写解释，绝对不要调用任何函数或工具。"
)

_PASS1_NO_TOOL_OVERRIDE = (
    "【步骤覆盖】现在只是开口前的一闪念草稿，不要调用任何函数或工具。"
    '请直接用纯文本回复上面要求的 JSON：{"flashes":[{"thought":"...","p":...},...]}'
)


@dataclass(frozen=True, slots=True)
class UnifiedImpulseFlash:
    thought: str
    probability: float


@dataclass(frozen=True, slots=True)
class UnifiedImpulseResult:
    flashes: tuple[UnifiedImpulseFlash, ...]
    chosen_thought: str
    chosen_probability: float
    tail_exponent: float
    used_prefix_tools: bool


def _parse_unified_flashes(raw: str) -> list[UnifiedImpulseFlash]:
    text = str(raw or "").strip()
    if not text:
        return []
    candidates: list[str] = [text]
    m = _JSON_BLOCK_RE.search(text)
    if m is not None and m.group(0) != text:
        candidates.append(m.group(0))
    parsed: Any = None
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(parsed, dict):
        return []
    raw_flashes = parsed.get("flashes")
    if not isinstance(raw_flashes, list):
        return []
    out: list[UnifiedImpulseFlash] = []
    seen: set[str] = set()
    for item in raw_flashes[:6]:
        if not isinstance(item, dict):
            continue
        thought = str(item.get("thought") or item.get("impulse") or "").strip()
        if not thought or len(thought) < 3:
            continue
        thought = thought[:64]
        if thought in seen:
            continue
        seen.add(thought)
        raw_p = item.get("p")
        try:
            prob = float(raw_p) if raw_p is not None else 0.25
        except (TypeError, ValueError):
            prob = 0.25
        prob = max(0.03, min(1.0, prob))
        out.append(UnifiedImpulseFlash(thought=thought, probability=prob))
    return out


def sample_tail_weighted_flash(
    flashes: list[UnifiedImpulseFlash],
    *,
    attenuation_level: float = 0.0,
    rng: Any | None = None,
) -> tuple[UnifiedImpulseFlash, float]:
    """Sample one flash from the character's own verbalized distribution.

    Uses a smooth tail-flattening exponent:
      - Healthy dialogue (attenuation_level=0.0): exp = +0.65
        (for p=[0.55, 0.25, 0.12, 0.08] -> ~45% / 27% / 17% / 11%, keeping her
        natural primary reaction dominant without over-sampling quirky tails)
      - Heavy self-repetition snowball (attenuation_level=1.0): exp = -0.15
        (gently favors fresher tail angles ~22% / 24% / 26% / 28% to self-heal)
    """
    clamped = max(0.0, min(1.0, float(attenuation_level)))
    exponent = round(0.65 - 0.80 * clamped, 4)
    weights = [max(0.05, item.probability) ** exponent for item in flashes]
    total = sum(weights)
    if total <= 0:
        return flashes[0], exponent
    picker = rng if rng is not None else secrets.SystemRandom()
    draw = picker.random() * total
    acc = 0.0
    for item, weight in zip(flashes, weights, strict=True):
        acc += weight
        if draw <= acc:
            return item, exponent
    return flashes[-1], exponent


def format_pass2_flash_cue(thought: str) -> str:
    clean = str(thought or "").strip().replace("\n", " ")[:72]
    return (
        "此刻脑海里最先掠过的一闪念（只是你刚冒出的一个瞬时念头，"
        f"你可以顺着它开口，也可以转弯、反驳或完全不管）：{clean}"
    )


def build_pass1_user_content(base_user_content: str) -> str:
    """Append the Pass 1 request as the final key inside the JSON payload.

    Keeps the entire serialized prefix up to the closing brace byte-for-byte
    identical to Pass 2 while preserving strict JSON validity.
    """
    stripped = base_user_content.rstrip()
    if stripped.endswith("}"):
        prefix = stripped[:-1]
        sep = "," if len(prefix) > 1 and not prefix.rstrip().endswith("{") else ""
        return (
            prefix
            + sep
            + '"pre_utterance_flash_request":'
            + json.dumps(_PASS1_UNIFIED_FLASH_SUFFIX, ensure_ascii=False)
            + "}"
        )
    return base_user_content + "\n\n" + _PASS1_UNIFIED_FLASH_SUFFIX


def build_pass2_user_content(base_user_content: str, thought: str) -> str:
    """Append the sampled momentary flash as the final key inside the JSON payload."""
    cue = format_pass2_flash_cue(thought)
    stripped = base_user_content.rstrip()
    if stripped.endswith("}"):
        prefix = stripped[:-1]
        sep = "," if len(prefix) > 1 and not prefix.rstrip().endswith("{") else ""
        return (
            prefix
            + sep
            + '"momentary_flash":'
            + json.dumps(cue, ensure_ascii=False)
            + "}"
        )
    return base_user_content + "\n\n[" + cue + "]"


async def sample_unified_pre_impulse(
    *,
    provider: object,
    system_content: str,
    base_user_content: str,
    temperature: float,
    tools: list[dict[str, object]] | None = None,
    attenuation_level: float = 0.0,
    timeout_seconds: float = 8.5,
    rng: Any | None = None,
) -> UnifiedImpulseResult | None:
    """Run Pass 1 of Unified-Prefix Pre-Conscious Flash on the exact same full context.

    Pass 1 and Pass 2 share the exact same byte-for-byte ``system_content``,
    JSON prefix up to the closing brace, and ``tools`` declarations (with
    ``tool_choice="auto"`` on single-tool Pass 1 plus an explicit trailing
    no-tool user override so DeepSeek/OpenAI KV Prefix Cache hits ~96-99%
    on Pass 2 forced tool call) while preserving a single unified continuous
    character interior and strict JSON payload validity.
    """
    pass1_messages: list[dict[str, object]] = [
        {"role": "system", "content": system_content},
        {
            "role": "user",
            "content": build_pass1_user_content(base_user_content),
        },
        {
            "role": "user",
            "content": _PASS1_NO_TOOL_OVERRIDE,
        },
    ]
    pass1_tool_choice = "auto" if (tools and len(tools) == 1) else "none"
    used_prefix_tools = False
    raw = ""
    try:
        with model_call_scope("inbound_unified_impulse", actor="agent:companion"):
            complete_json_with_usage = getattr(provider, "complete_json_with_usage", None)
            complete_with_usage = getattr(provider, "complete_with_usage", None)
            complete_json = getattr(provider, "complete_json", None)
            complete_plain = getattr(provider, "complete", None)

            if tools and callable(complete_json_with_usage):
                used_prefix_tools = True
                res = await asyncio.wait_for(
                    complete_json_with_usage(
                        pass1_messages,
                        temperature=temperature,
                        tools=tools,
                        tool_choice=pass1_tool_choice,
                    ),
                    timeout=timeout_seconds,
                )
                raw = res[0] if isinstance(res, tuple) and res else str(res)
            elif tools and callable(complete_json):
                used_prefix_tools = True
                raw = await asyncio.wait_for(
                    complete_json(
                        pass1_messages,
                        temperature=temperature,
                        tools=tools,
                        tool_choice=pass1_tool_choice,
                    ),
                    timeout=timeout_seconds,
                )
            elif callable(complete_with_usage):
                res = await asyncio.wait_for(
                    complete_with_usage(pass1_messages, temperature=temperature),
                    timeout=timeout_seconds,
                )
                raw = res[0] if isinstance(res, tuple) and res else str(res)
            elif callable(complete_plain):
                raw = await asyncio.wait_for(
                    complete_plain(pass1_messages, temperature=temperature),
                    timeout=timeout_seconds,
                )
            else:
                return None
    except Exception as exc:
        logger.debug("unified pre-impulse skipped cleanly: %s", exc)
        return None

    flashes = _parse_unified_flashes(raw)
    if len(flashes) < 2:
        return None
    chosen, tail_exp = sample_tail_weighted_flash(
        flashes,
        attenuation_level=attenuation_level,
        rng=rng,
    )
    logger.info(
        "unified pre-impulse sampled count=%d chosen_p=%.2f tail_exp=%.2f attenuation=%.2f flash=%r",
        len(flashes),
        chosen.probability,
        tail_exp,
        attenuation_level,
        chosen.thought,
    )
    return UnifiedImpulseResult(
        flashes=tuple(flashes),
        chosen_thought=chosen.thought,
        chosen_probability=chosen.probability,
        tail_exponent=tail_exp,
        used_prefix_tools=used_prefix_tools,
    )


__all__ = [
    "UnifiedImpulseFlash",
    "UnifiedImpulseResult",
    "build_pass1_user_content",
    "build_pass2_user_content",
    "format_pass2_flash_cue",
    "sample_tail_weighted_flash",
    "sample_unified_pre_impulse",
]
