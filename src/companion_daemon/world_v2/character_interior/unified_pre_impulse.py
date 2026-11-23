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
    "[开口前的瞬时念头]\n"
    "此刻刚看到消息，尚未进入正式回复函数。请站在当下真实处境与心情里，直接冒出 4 个彼此不同的第一瞬间念头"
    "（覆盖不同自然走向：1. 极短的本能反应、随口应一句或丢个表情包；"
    "2. 顺着眼下真正勾起兴致的点自然接茬、共鸣、好奇追问或玩梗；"
    "3. 不被旧话头牵着走，顺着自己此刻手边在做的事或新冒出的念头自然聊开或换个频道；"
    "4. 顺着当下真实情绪（无论开心上头、委屈发火、心里憋着别扭强忍、还是犯懒）直接流露、收着应一声或隔会儿再用 come_back 聊），"
    "每条 4 到 16 字第一人称大白话，标出直觉概率 p（总和约 1.0）与当下说话篇幅感 shape（选 \"极短\" / \"随口\" / \"展开\"）。\n"
    '只输出一个合法 JSON 对象：{"flashes":[{"thought":"...","p":0.45,"shape":"极短"},{"thought":"...","p":0.27,"shape":"随口"},{"thought":"...","p":0.18,"shape":"随口"},{"thought":"...","p":0.10,"shape":"展开"}]}\n'
    "不编造未发生的新经历，不写点评或解释，绝对不要调用任何函数或工具。"
)

_PASS1_NO_TOOL_OVERRIDE = (
    "【步骤覆盖】现在只是开口前的一闪念草稿，不要调用任何函数或工具，也不要输出 result_kind 或 payload_json。"
    '请直接用纯文本回复上面要求的 JSON：{"flashes":[{"thought":"...","p":...,"shape":"..."},...]}'
)

_VALID_FLASH_SHAPES = frozenset({"极短", "随口", "展开"})


@dataclass(frozen=True, slots=True)
class UnifiedImpulseFlash:
    thought: str
    probability: float
    shape: str = ""


@dataclass(frozen=True, slots=True)
class UnifiedImpulseResult:
    flashes: tuple[UnifiedImpulseFlash, ...]
    chosen_thought: str
    chosen_probability: float
    tail_exponent: float
    used_prefix_tools: bool
    chosen_shape: str = ""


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
    if raw_flashes is None and "payload_json" in parsed:
        pj = parsed.get("payload_json")
        if isinstance(pj, str):
            try:
                pj = json.loads(pj)
            except json.JSONDecodeError:
                pj = None
        if isinstance(pj, dict):
            raw_flashes = pj.get("flashes")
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
        raw_shape = str(item.get("shape") or "").strip()
        shape = raw_shape if raw_shape in _VALID_FLASH_SHAPES else ""
        out.append(UnifiedImpulseFlash(thought=thought, probability=prob, shape=shape))
    return out


def arousal_level_from_peak_bp(peak_arousal_bp: int | float) -> float:
    """Map symmetric 14-emotion peak_arousal_bp in [3000, 6000] smoothly to [0.0, 1.0]."""
    bp = float(peak_arousal_bp or 0.0)
    if bp <= 3000.0:
        return 0.0
    if bp >= 6000.0:
        return 1.0
    return round((bp - 3000.0) / 3000.0, 4)


def sample_tail_weighted_flash(
    flashes: list[UnifiedImpulseFlash],
    *,
    attenuation_level: float = 0.0,
    arousal_level: float = 0.0,
    rng: Any | None = None,
) -> tuple[UnifiedImpulseFlash, float]:
    """Sample one flash from the character's own verbalized distribution.

    Uses a smooth symmetric tail-flattening exponent:
      - Healthy calm dialogue (attenuation_level=0.0, arousal_level=0.0): exp = +0.65
        (for p=[0.55, 0.25, 0.12, 0.08] -> ~45% / 27% / 17% / 11%, keeping her
        natural primary reaction dominant without over-sampling quirky tails)
      - Heavy self-repetition snowball (attenuation_level=1.0): attenuation_exp = -0.15
      - High live affect arousal (arousal_level=1.0, >= 6000bp across ANY of the 14
        emotions, positive OR negative identically): arousal_exp = -0.10
      - Effective exponent = min(attenuation_exp, arousal_exp).
    """
    attenuation_clamped = max(0.0, min(1.0, float(attenuation_level)))
    arousal_clamped = max(0.0, min(1.0, float(arousal_level)))
    attenuation_exp = 0.65 - 0.80 * attenuation_clamped
    arousal_exp = 0.65 - 0.75 * arousal_clamped
    exponent = round(min(attenuation_exp, arousal_exp), 4)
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


def format_pass2_flash_cue(thought: str, *, shape: str = "") -> str:
    clean = str(thought or "").strip().replace("\n", " ")[:72]
    if shape == "极短":
        shape_tag = "（篇幅感：极短），一句短话或单个表情包自然落地就行"
    elif shape in _VALID_FLASH_SHAPES:
        shape_tag = f"（篇幅感：{shape}）"
    else:
        shape_tag = ""
    return (
        "此刻脑海里最先掠过的一闪念（只是你刚冒出的一个瞬时念头，"
        f"你可以顺着它开口，也可以转弯或换种说法）：{clean}{shape_tag}"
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


def build_pass2_user_content(
    base_user_content: str,
    thought: str,
    *,
    shape: str = "",
) -> str:
    """Append the sampled momentary flash as the final key inside the JSON payload."""
    cue = format_pass2_flash_cue(thought, shape=shape)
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
    arousal_level: float = 0.0,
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
        arousal_level=arousal_level,
        rng=rng,
    )
    logger.info(
        "unified pre-impulse sampled count=%d chosen_p=%.2f tail_exp=%.2f attenuation=%.2f arousal=%.2f flash=%r",
        len(flashes),
        chosen.probability,
        tail_exp,
        attenuation_level,
        arousal_level,
        chosen.thought,
    )
    return UnifiedImpulseResult(
        flashes=tuple(flashes),
        chosen_thought=chosen.thought,
        chosen_probability=chosen.probability,
        tail_exponent=tail_exp,
        used_prefix_tools=used_prefix_tools,
        chosen_shape=chosen.shape,
    )


__all__ = [
    "UnifiedImpulseFlash",
    "UnifiedImpulseResult",
    "arousal_level_from_peak_bp",
    "build_pass1_user_content",
    "build_pass2_user_content",
    "format_pass2_flash_cue",
    "sample_tail_weighted_flash",
    "sample_unified_pre_impulse",
]
