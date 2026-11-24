from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import json
import math
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo
CNY_PER_USD = 7.2
BEIJING_TZ = ZoneInfo("Asia/Shanghai")
DEEPSEEK_PEAK_OFFPEAK_EFFECTIVE_FROM = datetime(2026, 8, 17, 0, 0, tzinfo=BEIJING_TZ)
DEEPSEEK_V41_EFFECTIVE_FROM = datetime(2026, 9, 10, 4, 0, tzinfo=timezone.utc)
DEEPSEEK_PEAK_WINDOWS_BEIJING: tuple[tuple[time, time], ...] = (
    (time(9, 0), time(12, 0)),
    (time(14, 0), time(18, 0)),
)
@dataclass(frozen=True)
class ModelPrice:
    model: str
    version: str
    cache_hit_usd_per_million: float
    cache_miss_usd_per_million: float
    output_usd_per_million: float
    cache_hit_cny_per_million: float | None = None
    cache_miss_cny_per_million: float | None = None
    output_cny_per_million: float | None = None
    window: str = "flat"
    @property
    def has_native_cny(self) -> bool:
        return (
            self.cache_hit_cny_per_million is not None
            and self.cache_miss_cny_per_million is not None
            and self.output_cny_per_million is not None
        )
@dataclass(frozen=True)
class ModelCostEstimate:
    usd: float
    cny: float
    pricing_version: str
    window: str
DEEPSEEK_V4_FLASH_PRICE = ModelPrice(
    model="deepseek-v4-flash",
    version="deepseek-2026-07-13",
    cache_hit_usd_per_million=0.0028,
    cache_miss_usd_per_million=0.14,
    output_usd_per_million=0.28,
)
DEEPSEEK_V4_PRO_PRICE = ModelPrice(
    model="deepseek-v4-pro",
    version="deepseek-2026-07-13",
    cache_hit_usd_per_million=0.003625,
    cache_miss_usd_per_million=0.435,
    output_usd_per_million=0.87,
)
DEEPSEEK_V4_FLASH_OFFPEAK_PRICE = ModelPrice(
    model="deepseek-v4-flash",
    version="deepseek-2026-08-17-offpeak",
    cache_hit_usd_per_million=0.007,
    cache_miss_usd_per_million=0.22,
    output_usd_per_million=0.66,
    cache_hit_cny_per_million=0.05,
    cache_miss_cny_per_million=1.5,
    output_cny_per_million=4.5,
    window="off-peak",
)
DEEPSEEK_V4_FLASH_PEAK_PRICE = ModelPrice(
    model="deepseek-v4-flash",
    version="deepseek-2026-08-17-peak",
    cache_hit_usd_per_million=0.014,
    cache_miss_usd_per_million=0.44,
    output_usd_per_million=1.32,
    cache_hit_cny_per_million=0.10,
    cache_miss_cny_per_million=3.0,
    output_cny_per_million=9.0,
    window="peak",
)
DEEPSEEK_V41_FLASH_OFFPEAK_PRICE = ModelPrice(
    model="deepseek-flash", version="deepseek-2026-09-10-offpeak",
    cache_hit_usd_per_million=0.003, cache_miss_usd_per_million=0.15,
    output_usd_per_million=0.6, cache_hit_cny_per_million=0.02,
    cache_miss_cny_per_million=1.0, output_cny_per_million=4.0, window="off-peak",
)
DEEPSEEK_V41_FLASH_PEAK_PRICE = ModelPrice(
    model="deepseek-flash", version="deepseek-2026-09-10-peak",
    cache_hit_usd_per_million=0.006, cache_miss_usd_per_million=0.3,
    output_usd_per_million=1.2, cache_hit_cny_per_million=0.04,
    cache_miss_cny_per_million=2.0, output_cny_per_million=8.0, window="peak",
)
DEEPSEEK_V4_PRO_OFFPEAK_PRICE = ModelPrice(
    model="deepseek-v4-pro",
    version="deepseek-2026-08-17-offpeak",
    cache_hit_usd_per_million=0.022,
    cache_miss_usd_per_million=0.66,
    output_usd_per_million=1.98,
    cache_hit_cny_per_million=0.15,
    cache_miss_cny_per_million=4.5,
    output_cny_per_million=13.5,
    window="off-peak",
)
DEEPSEEK_V4_PRO_PEAK_PRICE = ModelPrice(
    model="deepseek-v4-pro",
    version="deepseek-2026-08-17-peak",
    cache_hit_usd_per_million=0.044,
    cache_miss_usd_per_million=1.32,
    output_usd_per_million=3.96,
    cache_hit_cny_per_million=0.30,
    cache_miss_cny_per_million=9.0,
    output_cny_per_million=27.0,
    window="peak",
)
GPT_4_1_MINI_PRICE = ModelPrice(
    model="gpt-4.1-mini",
    version="openai-2026-08-13",
    cache_hit_usd_per_million=0.10,
    cache_miss_usd_per_million=0.40,
    output_usd_per_million=1.60,
)
GPT_4O_MINI_PRICE = ModelPrice(
    model="gpt-4o-mini",
    version="openai-2026-08-13",
    cache_hit_usd_per_million=0.075,
    cache_miss_usd_per_million=0.15,
    output_usd_per_million=0.60,
)
GPT_5_4_MINI_PRICE = ModelPrice(
    model="gpt-5.4-mini",
    version="openai-2026-08-13",
    cache_hit_usd_per_million=0.075,
    cache_miss_usd_per_million=0.75,
    output_usd_per_million=4.50,
)
GPT_5_4_NANO_PRICE = ModelPrice(
    model="gpt-5.4-nano",
    version="openai-2026-08-13",
    cache_hit_usd_per_million=0.02,
    cache_miss_usd_per_million=0.20,
    output_usd_per_million=1.25,
)
GPT_5_6_LUNA_PRICE = ModelPrice(
    model="gpt-5.6-luna",
    version="openai-2026-08-13",
    cache_hit_usd_per_million=0.02,
    cache_miss_usd_per_million=0.20,
    output_usd_per_million=1.20,
)
HERMES_4_70B_PRICE = ModelPrice(
    model="nousresearch/hermes-4-70b",
    version="openrouter-hermes-2026-09-07",
    cache_hit_usd_per_million=0.13,
    cache_miss_usd_per_million=0.13,
    output_usd_per_million=0.40,
)
HERMES_4_405B_PRICE = ModelPrice(
    model="nousresearch/hermes-4-405b",
    version="openrouter-hermes4-405b-2026-11-15",
    cache_hit_usd_per_million=0.20,
    cache_miss_usd_per_million=1.00,
    output_usd_per_million=3.00,
)
DEEPSEEK_V32_OPENROUTER_BAIDU_PRICE = ModelPrice(
    model="deepseek/deepseek-v3.2",
    version="openrouter-baidu-fp8-2026-11-22",
    cache_hit_usd_per_million=0.028,
    cache_miss_usd_per_million=0.28,
    output_usd_per_million=0.42,
    cache_hit_cny_per_million=0.20,
    cache_miss_cny_per_million=2.00,
    output_cny_per_million=3.00,
)
TENCENT_HY4_FLASH_OPENROUTER_PRICE = ModelPrice(
    model="tencent/hy4-flash",
    version="openrouter-tencent-fp8-2026-11-22",
    cache_hit_usd_per_million=0.0015,
    cache_miss_usd_per_million=0.035,
    output_usd_per_million=0.1405,
    cache_hit_cny_per_million=0.011,
    cache_miss_cny_per_million=0.25,
    output_cny_per_million=1.00,
)
TENCENT_HY4_FLASH_TOKENHUB_PRICE = ModelPrice(
    model="hy4-flash",
    version="tokenhub-hy4-flash-2026-11-22",
    cache_hit_usd_per_million=0.003,
    cache_miss_usd_per_million=0.07,
    output_usd_per_million=0.281,
    cache_hit_cny_per_million=0.02,
    cache_miss_cny_per_million=0.50,
    output_cny_per_million=2.00,
)
MINIMAX_M31_FLASH_DIRECT_PRICE = ModelPrice(
    model="MiniMax-M3.1-Flash",
    version="minimax-direct-m3.1-flash-2026-11-24",
    cache_hit_usd_per_million=0.10 / 7.2,
    cache_miss_usd_per_million=1.00 / 7.2,
    output_usd_per_million=4.00 / 7.2,
    cache_hit_cny_per_million=0.10,
    cache_miss_cny_per_million=1.00,
    output_cny_per_million=4.00,
)
MINIMAX_M3_DIRECT_PRICE = ModelPrice(
    model="MiniMax-M3",
    version="minimax-direct-m3-2026-11-24",
    cache_hit_usd_per_million=0.42 / 7.2,
    cache_miss_usd_per_million=2.10 / 7.2,
    output_usd_per_million=8.40 / 7.2,
    cache_hit_cny_per_million=0.42,
    cache_miss_cny_per_million=2.10,
    output_cny_per_million=8.40,
)
MINIMAX_M31_FLASH_OPENROUTER_PRICE = ModelPrice(
    model="minimax/minimax-m3.1-flash",
    version="openrouter-minimax-m3.1-flash-2026-11-24",
    cache_hit_usd_per_million=0.015,
    cache_miss_usd_per_million=0.15,
    output_usd_per_million=0.60,
)
MINIMAX_M3_OPENROUTER_PRICE = ModelPrice(
    model="minimax/minimax-m3",
    version="openrouter-minimax-m3-2026-11-24",
    cache_hit_usd_per_million=0.06,
    cache_miss_usd_per_million=0.30,
    output_usd_per_million=1.20,
)
GEMINI_3_8_FLASH_PRICE = ModelPrice(
    model="gemini-3.8-flash",
    version="gemini-3.8-flash-startoken-2026-11-24",
    cache_hit_usd_per_million=0.01245,
    cache_miss_usd_per_million=0.1245,
    output_usd_per_million=0.6225,
)
GEMINI_3_8_FLASH_OPENROUTER_PRICE = ModelPrice(
    model="google/gemini-3.8-flash",
    version="openrouter-gemini-3.8-flash-2026-11-24",
    cache_hit_usd_per_million=0.083,
    cache_miss_usd_per_million=0.83,
    output_usd_per_million=4.12,
)
QWEN_PLUS_PRICE = ModelPrice(
    model="qwen/qwen-plus",
    version="qwen-2026-07-15",
    cache_hit_usd_per_million=0.04,
    cache_miss_usd_per_million=0.40,
    output_usd_per_million=1.20,
)
QWEN3_VL_FLASH_PRICE = ModelPrice(
    model="qwen3-vl-flash",
    version="dashscope-2026-08-15",
    cache_hit_usd_per_million=0.004167,
    cache_miss_usd_per_million=0.020833,
    output_usd_per_million=0.208333,
)
QWEN_3_5_PLUS_PRICE = ModelPrice(
    model="qwen3.5-plus",
    version="dashscope-2026-11-12",
    cache_hit_usd_per_million=0.08 / 7.2,
    cache_miss_usd_per_million=0.80 / 7.2,
    output_usd_per_million=4.80 / 7.2,
    cache_hit_cny_per_million=0.08,
    cache_miss_cny_per_million=0.80,
    output_cny_per_million=4.80,
)
QWEN_3_5_27B_PRICE = ModelPrice(
    model="qwen3.5-27b",
    version="dashscope-2026-11-12",
    cache_hit_usd_per_million=0.60 / 7.2,
    cache_miss_usd_per_million=0.60 / 7.2,
    output_usd_per_million=4.80 / 7.2,
    cache_hit_cny_per_million=0.60,
    cache_miss_cny_per_million=0.60,
    output_cny_per_million=4.80,
)
QWEN_3_5_FLASH_FT_PRICE = ModelPrice(
    model="qwen3.5-flash-2026-02-23",
    version="dashscope-2026-11-12",
    cache_hit_usd_per_million=0.02 / 7.2,
    cache_miss_usd_per_million=0.20 / 7.2,
    output_usd_per_million=2.00 / 7.2,
    cache_hit_cny_per_million=0.02,
    cache_miss_cny_per_million=0.20,
    output_cny_per_million=2.00,
)
QWEN_3_6_FLASH_FT_PRICE = ModelPrice(
    model="qwen3.6-flash-2026-04-16",
    version="dashscope-2026-11-11",
    cache_hit_usd_per_million=0.40 / 7.2,
    cache_miss_usd_per_million=1.20 / 7.2,
    output_usd_per_million=7.20 / 7.2,
    cache_hit_cny_per_million=0.40,
    cache_miss_cny_per_million=1.20,
    output_cny_per_million=7.20,
)
QWEN_3_6_PLUS_PRICE = ModelPrice(
    model="qwen3.6-plus-2026-04-02",
    version="dashscope-2026-11-11",
    cache_hit_usd_per_million=0.40 / 7.2,
    cache_miss_usd_per_million=2.00 / 7.2,
    output_usd_per_million=12.00 / 7.2,
    cache_hit_cny_per_million=0.40,
    cache_miss_cny_per_million=2.00,
    output_cny_per_million=12.00,
)
QWEN_3_6_27B_PRICE = ModelPrice(
    model="qwen3.6-27b",
    version="dashscope-2026-11-11",
    cache_hit_usd_per_million=0.60 / 7.2,
    cache_miss_usd_per_million=3.00 / 7.2,
    output_usd_per_million=18.00 / 7.2,
    cache_hit_cny_per_million=0.60,
    cache_miss_cny_per_million=3.00,
    output_cny_per_million=18.00,
)
QWEN_3_14B_PRICE = ModelPrice(
    model="qwen3-14b",
    version="dashscope-2026-11-11",
    cache_hit_usd_per_million=1.00 / 7.2,
    cache_miss_usd_per_million=1.00 / 7.2,
    output_usd_per_million=4.00 / 7.2,
    cache_hit_cny_per_million=1.00,
    cache_miss_cny_per_million=1.00,
    output_cny_per_million=4.00,
)
GLM_5_3_FLASH_PRICE = ModelPrice(
    model="GLM-5.3-Flash",
    version="glm-5.3-flash-2026-11-05",
    cache_hit_usd_per_million=0.23 / 7.2,
    cache_miss_usd_per_million=0.80 / 7.2,
    output_usd_per_million=2.80 / 7.2,
    cache_hit_cny_per_million=0.23,
    cache_miss_cny_per_million=0.80,
    output_cny_per_million=2.80,
)
GPT_IMAGE_2_PRICE = ModelPrice(
    model="gpt-image-2",
    version="openai-image-2026-08-18",
    cache_hit_usd_per_million=2.00,
    cache_miss_usd_per_million=8.00,
    output_usd_per_million=30.00,
)
GPT_IMAGE_2_TEXT_INPUT_USD_PER_MILLION = 5.00
GPT_IMAGE_2_IMAGE_INPUT_USD_PER_MILLION = 8.00
GPT_IMAGE_2_IMAGE_OUTPUT_USD_PER_MILLION = 30.00
GPT_IMAGE_2_OUTPUT_USD: Mapping[tuple[str, str], float] = {
    ("1024x1024", "low"): 0.006,
    ("1024x1024", "medium"): 0.053,
    ("1024x1024", "high"): 0.211,
    ("1024x1536", "low"): 0.005,
    ("1024x1536", "medium"): 0.041,
    ("1024x1536", "high"): 0.165,
    ("1536x1024", "low"): 0.005,
    ("1536x1024", "medium"): 0.041,
    ("1536x1024", "high"): 0.165,
}
GPT_IMAGE_2_PORTRAIT_REFERENCE_INPUT_USD = 6_563 * 8 / 1_000_000
UNPRICED_MODEL_CONSERVATIVE_PRICE = ModelPrice(
    model="__unpriced__",
    version="unpriced-conservative-2026-07-13",
    cache_hit_usd_per_million=0.01,
    cache_miss_usd_per_million=1.20,
    output_usd_per_million=2.40,
)
MODEL_PRICES: Mapping[str, ModelPrice] = {
    GPT_4_1_MINI_PRICE.model: GPT_4_1_MINI_PRICE,
    GPT_4O_MINI_PRICE.model: GPT_4O_MINI_PRICE,
    "openai/gpt-4o-mini": GPT_4O_MINI_PRICE,
    GPT_5_4_MINI_PRICE.model: GPT_5_4_MINI_PRICE,
    "openai/gpt-5.4-mini": GPT_5_4_MINI_PRICE,
    GPT_5_4_NANO_PRICE.model: GPT_5_4_NANO_PRICE,
    "openai/gpt-5.4-nano": GPT_5_4_NANO_PRICE,
    GPT_5_6_LUNA_PRICE.model: GPT_5_6_LUNA_PRICE,
    HERMES_4_70B_PRICE.model: HERMES_4_70B_PRICE,
    HERMES_4_405B_PRICE.model: HERMES_4_405B_PRICE,
    DEEPSEEK_V32_OPENROUTER_BAIDU_PRICE.model: DEEPSEEK_V32_OPENROUTER_BAIDU_PRICE,
    "deepseek-v3.2": DEEPSEEK_V32_OPENROUTER_BAIDU_PRICE,
    TENCENT_HY4_FLASH_OPENROUTER_PRICE.model: TENCENT_HY4_FLASH_OPENROUTER_PRICE,
    TENCENT_HY4_FLASH_TOKENHUB_PRICE.model: TENCENT_HY4_FLASH_TOKENHUB_PRICE,
    MINIMAX_M31_FLASH_DIRECT_PRICE.model: MINIMAX_M31_FLASH_DIRECT_PRICE,
    "minimax-m3.1-flash": MINIMAX_M31_FLASH_DIRECT_PRICE,
    "MiniMax/MiniMax-M3.1-Flash": MINIMAX_M31_FLASH_DIRECT_PRICE,
    MINIMAX_M3_DIRECT_PRICE.model: MINIMAX_M3_DIRECT_PRICE,
    "minimax-m3": MINIMAX_M3_DIRECT_PRICE,
    "MiniMax/MiniMax-M3": MINIMAX_M3_DIRECT_PRICE,
    MINIMAX_M31_FLASH_OPENROUTER_PRICE.model: MINIMAX_M31_FLASH_OPENROUTER_PRICE,
    MINIMAX_M3_OPENROUTER_PRICE.model: MINIMAX_M3_OPENROUTER_PRICE,
    GEMINI_3_8_FLASH_PRICE.model: GEMINI_3_8_FLASH_PRICE,
    "models/gemini-3.8-flash": GEMINI_3_8_FLASH_PRICE,
    GEMINI_3_8_FLASH_OPENROUTER_PRICE.model: GEMINI_3_8_FLASH_OPENROUTER_PRICE,
    QWEN_PLUS_PRICE.model: QWEN_PLUS_PRICE,
    "qwen-plus": QWEN_PLUS_PRICE,
    QWEN_3_5_PLUS_PRICE.model: QWEN_3_5_PLUS_PRICE,
    "qwen3.5-plus-2026-02-15": QWEN_3_5_PLUS_PRICE,
    "qwen/qwen3.5-plus": QWEN_3_5_PLUS_PRICE,
    "qwen3.6-plus": QWEN_3_6_PLUS_PRICE,
    QWEN_3_6_PLUS_PRICE.model: QWEN_3_6_PLUS_PRICE,
    "qwen3.7-plus": QWEN_PLUS_PRICE,
    QWEN3_VL_FLASH_PRICE.model: QWEN3_VL_FLASH_PRICE,
    "qwen/qwen3-vl-flash": QWEN3_VL_FLASH_PRICE,
    QWEN_3_5_27B_PRICE.model: QWEN_3_5_27B_PRICE,
    "qwen/qwen3.5-27b": QWEN_3_5_27B_PRICE,
    QWEN_3_5_FLASH_FT_PRICE.model: QWEN_3_5_FLASH_FT_PRICE,
    "qwen3.5-flash": QWEN_3_5_FLASH_FT_PRICE,
    QWEN_3_6_FLASH_FT_PRICE.model: QWEN_3_6_FLASH_FT_PRICE,
    "qwen3.6-flash": QWEN_3_6_FLASH_FT_PRICE,
    QWEN_3_6_27B_PRICE.model: QWEN_3_6_27B_PRICE,
    "qwen/qwen3.6-27b": QWEN_3_6_27B_PRICE,
    QWEN_3_14B_PRICE.model: QWEN_3_14B_PRICE,
    "qwen/qwen3-14b": QWEN_3_14B_PRICE,
    GLM_5_3_FLASH_PRICE.model: GLM_5_3_FLASH_PRICE,
    "glm-5.3-flash": GLM_5_3_FLASH_PRICE,
    GPT_IMAGE_2_PRICE.model: GPT_IMAGE_2_PRICE,
    "openai/gpt-image-2": GPT_IMAGE_2_PRICE,
}
def parse_usage_datetime(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return datetime.now(timezone.utc)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
def beijing_datetime(value: datetime | str | None) -> datetime:
    return parse_usage_datetime(value).astimezone(BEIJING_TZ)
def is_deepseek_peak(value: datetime | str | None = None) -> bool:
    local = beijing_datetime(value)
    if local >= DEEPSEEK_V41_EFFECTIVE_FROM and local.weekday() >= 5:
        return False
    clock = local.time()
    return any(start <= clock < end for start, end in DEEPSEEK_PEAK_WINDOWS_BEIJING)
def seconds_until_deepseek_offpeak_start(value: datetime | str | None = None) -> int:
    instant = beijing_datetime(value)
    clock = instant.time()
    for start, end in DEEPSEEK_PEAK_WINDOWS_BEIJING:
        if start <= clock < end:
            end_dt = instant.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
            if end_dt <= instant:
                end_dt = end_dt + timedelta(days=1)
            return max(0, int((end_dt - instant).total_seconds()))
    return 0
def interaction_fact_retry_delay_seconds(
    *,
    failure_code: str,
    retry_ordinal: int,
    default_delays: tuple[int, ...],
) -> int:
    normalized = str(failure_code or "").strip()
    if normalized in {
        "soft_daily_budget_exceeded",
        "daily_budget_exceeded",
        "monthly_budget_exceeded",
        "deferred_offpeak",
    }:
        offpeak_wait = seconds_until_deepseek_offpeak_start()
        if offpeak_wait > 0:
            return max(60, offpeak_wait)
        return max(600, default_delays[min(max(retry_ordinal, 1), len(default_delays)) - 1])
    index = min(max(retry_ordinal, 1), len(default_delays)) - 1
    return default_delays[index]
def billed_output_tokens(completion_tokens: int, reasoning_tokens: int = 0) -> int:
    completion = max(0, int(completion_tokens or 0))
    reasoning = max(0, int(reasoning_tokens or 0))
    return max(completion, reasoning)
def _deepseek_family(model: str) -> str | None:
    lowered = (model or "").strip().casefold()
    if "deepseek" not in lowered or "v3.2" in lowered:
        return None
    if "pro" in lowered and "flash" not in lowered:
        return "pro"
    return "flash"
def resolve_model_price(
    model: str,
    *,
    at: datetime | str | None = None,
    conservative_peak: bool = False,
) -> ModelPrice:
    family = _deepseek_family(model)
    if family is not None:
        instant = parse_usage_datetime(at)
        if beijing_datetime(instant) < DEEPSEEK_PEAK_OFFPEAK_EFFECTIVE_FROM:
            return DEEPSEEK_V4_PRO_PRICE if family == "pro" else DEEPSEEK_V4_FLASH_PRICE
        peak = True if conservative_peak else is_deepseek_peak(instant)
        if family == "pro":
            return DEEPSEEK_V4_PRO_PEAK_PRICE if peak else DEEPSEEK_V4_PRO_OFFPEAK_PRICE
        if instant >= DEEPSEEK_V41_EFFECTIVE_FROM:
            return DEEPSEEK_V41_FLASH_PEAK_PRICE if peak else DEEPSEEK_V41_FLASH_OFFPEAK_PRICE
        return DEEPSEEK_V4_FLASH_PEAK_PRICE if peak else DEEPSEEK_V4_FLASH_OFFPEAK_PRICE
    keyed = MODEL_PRICES.get(model)
    if keyed is not None:
        return keyed
    lowered_model = (model or "").strip().casefold().removeprefix("qwen/")
    if lowered_model.startswith("qwen3.6-plus"):
        return QWEN_3_6_PLUS_PRICE
    if lowered_model.startswith("qwen3.6-flash"):
        return QWEN_3_6_FLASH_FT_PRICE
    if lowered_model.startswith("qwen3.5-flash"):
        return QWEN_3_5_FLASH_FT_PRICE
    if lowered_model.startswith("qwen3.5-27b") or "qwen3.5-27b" in lowered_model:
        return QWEN_3_5_27B_PRICE
    if lowered_model.startswith("qwen3.6-27b") or "qwen3.6-27b" in lowered_model:
        return QWEN_3_6_27B_PRICE
    if lowered_model.startswith("qwen3-14b") or "qwen3-14b" in lowered_model:
        return QWEN_3_14B_PRICE
    if model.startswith("openai/"):
        return MODEL_PRICES.get(model.removeprefix("openai/"), UNPRICED_MODEL_CONSERVATIVE_PRICE)
    prefixed = MODEL_PRICES.get(f"openai/{model}")
    if prefixed is not None:
        return prefixed
    return UNPRICED_MODEL_CONSERVATIVE_PRICE
def _price_for(model: str) -> ModelPrice:
    return resolve_model_price(model, conservative_peak=True)
def billed_model_ids(model: str) -> tuple[str, ...]:
    value = (model or "").strip()
    if not value:
        return (value,)
    if value.startswith("source-review-authority:"):
        parts = tuple(
            part.strip()
            for part in value.removeprefix("source-review-authority:").split("|")
            if part.strip()
        )
        if len(parts) >= 2:
            return parts
    if "->" in value:
        parts = tuple(part.strip() for part in value.split("->") if part.strip())
        if parts:
            return (
                max(parts, key=lambda item: _price_for(item).cache_miss_usd_per_million),
            )
    return (value,)
def _component_cost(
    price: ModelPrice,
    *,
    hit: int,
    miss: int,
    output: int,
    cny_per_usd: float,
) -> tuple[float, float]:
    usd = (
        hit * price.cache_hit_usd_per_million
        + miss * price.cache_miss_usd_per_million
        + output * price.output_usd_per_million
    ) / 1_000_000
    if price.has_native_cny:
        cny = (
            hit * float(price.cache_hit_cny_per_million)
            + miss * float(price.cache_miss_cny_per_million)
            + output * float(price.output_cny_per_million)
        ) / 1_000_000
    else:
        cny = usd * max(0.0, cny_per_usd)
    return usd, cny
def estimate_model_cost(
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_hit_tokens: int,
    cache_miss_tokens: int,
    reasoning_tokens: int = 0,
    at: datetime | str | None = None,
    cny_per_usd: float = CNY_PER_USD,
    conservative_peak: bool = False,
) -> ModelCostEstimate:
    hit = max(0, int(cache_hit_tokens or 0))
    miss = max(0, int(cache_miss_tokens or 0))
    if hit + miss == 0:
        miss = max(0, int(prompt_tokens or 0))
    output = billed_output_tokens(completion_tokens, reasoning_tokens)
    usd = 0.0
    cny = 0.0
    versions: list[str] = []
    windows: list[str] = []
    for component in billed_model_ids(model):
        price = resolve_model_price(
            component, at=at, conservative_peak=conservative_peak
        )
        part_usd, part_cny = _component_cost(
            price, hit=hit, miss=miss, output=output, cny_per_usd=cny_per_usd
        )
        usd += part_usd
        cny += part_cny
        versions.append(price.version)
        windows.append(price.window)
    window = windows[0] if len(set(windows)) == 1 else "+".join(windows)
    return ModelCostEstimate(
        usd=usd,
        cny=cny,
        pricing_version="+".join(versions),
        window=window,
    )
def estimate_routed_model_reserve_cny(
    *,
    model: str,
    prompt_characters: int,
    observed_output_tokens: Iterable[int] = (),
    cny_per_usd: float = CNY_PER_USD,
    at: datetime | str | None = None,
) -> float:
    prompt_tokens = max(1, math.ceil(max(0, prompt_characters) * 0.75))
    observed = tuple(
        max(0, int(tokens)) for tokens in observed_output_tokens if int(tokens) > 0
    )
    output_tokens = nearest_rank(observed, 0.95) if observed else 256
    conservative = _deepseek_family(model) is not None
    priced = estimate_model_cost(
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=output_tokens,
        cache_hit_tokens=0,
        cache_miss_tokens=prompt_tokens,
        at=at,
        cny_per_usd=cny_per_usd,
        conservative_peak=conservative,
    )
    return round(priced.cny, 6)
class ProviderRequestPricingUnavailable(ValueError):
    """An outbound request has no supported pre-emission cost envelope."""
def estimate_provider_request_reserve_cny(
    *,
    request_payload: Mapping[str, object],
    cny_per_usd: float = CNY_PER_USD,
    fallback_model: str = "",
) -> float:
    model = str(request_payload.get("model") or fallback_model or "")
    price = resolve_model_price(model, conservative_peak=True)
    if price is UNPRICED_MODEL_CONSERVATIVE_PRICE:
        raise ProviderRequestPricingUnavailable("provider request model has no installed price")
    if _deepseek_family(model) is not None and model not in {
        "deepseek-chat",
        "deepseek-reasoner",
        "deepseek-flash",
        "deepseek-v4-flash",
        "deepseek-v4-pro",
    }:
        raise ProviderRequestPricingUnavailable("provider request model has no installed price")
    gen_cfg = request_payload.get("generationConfig")
    output_limit = request_payload.get(
        "max_completion_tokens",
        request_payload.get(
            "max_tokens",
            gen_cfg.get("maxOutputTokens") if isinstance(gen_cfg, Mapping) else None,
        ),
    )
    if type(output_limit) is not int or output_limit <= 0:
        raise ProviderRequestPricingUnavailable("provider request requires a positive output ceiling")
    count = request_payload.get("n", 1)
    if type(count) is not int or count <= 0:
        raise ProviderRequestPricingUnavailable("provider request completion count is invalid")
    messages = request_payload.get("messages", ())
    if not isinstance(messages, (list, tuple)):
        raise ProviderRequestPricingUnavailable("provider request messages are not text-priced")
    for message in messages:
        if not isinstance(message, Mapping):
            raise ProviderRequestPricingUnavailable("provider request messages are not text-priced")
        content = message.get("content")
        if isinstance(content, (list, tuple)) and any(
            not isinstance(part, Mapping) or part.get("type") != "text" for part in content
        ):
            raise ProviderRequestPricingUnavailable("provider request contains non-text input")
    wire = json.dumps(request_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    prompt_tokens = len(wire.encode("utf-8")) + 1024
    priced = estimate_model_cost(
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=output_limit * count,
        cache_hit_tokens=0,
        cache_miss_tokens=prompt_tokens,
        cny_per_usd=cny_per_usd,
        conservative_peak=True,
    )
    return math.ceil(priced.cny * 1_000_000) / 1_000_000
def estimate_gpt_image_2_cost_usd(
    *,
    size: str = "1024x1536",
    quality: str = "medium",
    reference_count: int = 0,
    text_input_tokens: int = 0,
    image_input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> tuple[float, str]:
    if output_tokens is not None and output_tokens > 0:
        image_in = max(0, int(image_input_tokens or 0))
        text_in = max(0, int(text_input_tokens or 0))
        usd = (
            text_in * GPT_IMAGE_2_TEXT_INPUT_USD_PER_MILLION
            + image_in * GPT_IMAGE_2_IMAGE_INPUT_USD_PER_MILLION
            + max(0, int(output_tokens)) * GPT_IMAGE_2_IMAGE_OUTPUT_USD_PER_MILLION
        ) / 1_000_000
        return usd, GPT_IMAGE_2_PRICE.version
    output_usd = GPT_IMAGE_2_OUTPUT_USD.get((size, quality))
    if output_usd is None:
        output_usd = GPT_IMAGE_2_OUTPUT_USD[("1024x1536", "medium")]
    image_in = image_input_tokens
    if image_in is None:
        input_usd = max(0, int(reference_count)) * GPT_IMAGE_2_PORTRAIT_REFERENCE_INPUT_USD
    else:
        input_usd = max(0, int(image_in)) * GPT_IMAGE_2_IMAGE_INPUT_USD_PER_MILLION / 1_000_000
    text_usd = max(0, int(text_input_tokens)) * GPT_IMAGE_2_TEXT_INPUT_USD_PER_MILLION / 1_000_000
    return output_usd + input_usd + text_usd, GPT_IMAGE_2_PRICE.version
def parse_openai_image_usage(payload: Mapping[str, object] | None) -> dict[str, int]:
    empty = {
        "text_input_tokens": 0,
        "image_input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
    }
    if not isinstance(payload, Mapping):
        return empty
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return empty
    details = usage.get("input_tokens_details")
    text_tokens = 0
    image_tokens = 0
    if isinstance(details, Mapping):
        text_tokens = max(0, int(details.get("text_tokens") or 0))
        image_tokens = max(0, int(details.get("image_tokens") or 0))
    input_tokens = max(0, int(usage.get("input_tokens") or 0))
    if text_tokens + image_tokens == 0 and input_tokens:
        text_tokens = input_tokens
    output_tokens = max(0, int(usage.get("output_tokens") or 0))
    total_tokens = max(0, int(usage.get("total_tokens") or 0))
    if total_tokens == 0:
        total_tokens = text_tokens + image_tokens + output_tokens
    return {
        "text_input_tokens": text_tokens,
        "image_input_tokens": image_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }
def _as_usage_mapping(row: Mapping[str, object] | object) -> Mapping[str, object]:
    if isinstance(row, Mapping):
        return row
    keys = getattr(row, "keys", None)
    if callable(keys):
        return {str(key): row[key] for key in keys()}
    return {}
def _row_int(row: Mapping[str, object], *names: str) -> int:
    for name in names:
        if name in row and row[name] is not None:
            try:
                return max(0, int(row[name] or 0))
            except (TypeError, ValueError):
                return 0
    return 0
def _row_str(row: Mapping[str, object], *names: str) -> str:
    for name in names:
        if name in row and row[name] is not None:
            return str(row[name] or "")
    return ""
def _row_float(row: Mapping[str, object], *names: str) -> float:
    for name in names:
        if name in row and row[name] is not None:
            try:
                return float(row[name] or 0.0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0
def price_usage_row(
    row: Mapping[str, object],
    *,
    cny_per_usd: float = CNY_PER_USD,
) -> ModelCostEstimate:
    row = _as_usage_mapping(row)
    model = _row_str(row, "model")
    at = _row_str(row, "recorded_at", "created_at") or None
    priced = estimate_model_cost(
        model=model or "__unpriced__",
        prompt_tokens=_row_int(row, "prompt_tokens"),
        completion_tokens=_row_int(row, "completion_tokens"),
        cache_hit_tokens=_row_int(row, "cache_hit_tokens"),
        cache_miss_tokens=_row_int(row, "cache_miss_tokens"),
        reasoning_tokens=_row_int(row, "reasoning_tokens"),
        at=at,
        cny_per_usd=cny_per_usd,
    )
    if priced.cny == 0.0 and priced.usd == 0.0:
        stored_cny = _row_float(row, "estimated_cost_cny", "cost_cny")
        stored_usd = _row_float(row, "estimated_cost_usd")
        if stored_cny:
            return ModelCostEstimate(
                usd=stored_usd,
                cny=stored_cny,
                pricing_version=_row_str(row, "pricing_version") or priced.pricing_version,
                window=priced.window,
            )
        if stored_usd:
            return ModelCostEstimate(
                usd=stored_usd,
                cny=stored_usd * max(0.0, cny_per_usd),
                pricing_version=_row_str(row, "pricing_version") or priced.pricing_version,
                window=priced.window,
            )
    return priced
def nearest_rank(values: Iterable[int], percentile: float) -> int:
    ordered = sorted(max(0, int(value)) for value in values)
    if not ordered:
        return 0
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]
def aggregate_usage_rows(
    rows: Iterable[Mapping[str, object]], *, cny_per_usd: float
) -> dict[str, object]:
    materialized = list(rows)
    calls = len(materialized)
    succeeded = sum(1 for row in materialized if row["status"] == "succeeded")
    latencies = [int(row["latency_ms"] or 0) for row in materialized]
    priced_rows = [price_usage_row(row, cny_per_usd=cny_per_usd) for row in materialized]
    usd = sum(item.usd for item in priced_rows)
    cny = sum(item.cny for item in priced_rows)
    return {
        "calls": calls,
        "succeeded_calls": succeeded,
        "failed_calls": calls - succeeded,
        "success_rate": succeeded / calls if calls else 0.0,
        "prompt_tokens": sum(int(row["prompt_tokens"] or 0) for row in materialized),
        "completion_tokens": sum(int(row["completion_tokens"] or 0) for row in materialized),
        "reasoning_tokens": sum(int(row["reasoning_tokens"] or 0) for row in materialized),
        "cache_hit_tokens": sum(int(row["cache_hit_tokens"] or 0) for row in materialized),
        "cache_miss_tokens": sum(int(row["cache_miss_tokens"] or 0) for row in materialized),
        "total_tokens": sum(int(row["total_tokens"] or 0) for row in materialized),
        "latency_ms": sum(latencies),
        "p50_latency_ms": nearest_rank(latencies, 0.50),
        "p95_latency_ms": nearest_rank(latencies, 0.95),
        "attempts": calls,
        "max_attempt": max((max(1, int(row["attempt"] or 1)) for row in materialized), default=0),
        "estimated_cost_usd": usd,
        "estimated_cost_cny": cny,
    }
