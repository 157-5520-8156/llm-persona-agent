"""Mind v3 — Unified Multimodal LLM Client (DeepSeek-V4.1-Flash primary + 1-line Gemini 3.8 Flash switch).

Features:
- Defaults to `config.primary_provider` (`"deepseek"` or `"gemini"`), with optional `provider_override`.
- Native multimodal `image_data_urls` support for BOTH DeepSeek OpenAI-compatible payloads
  (`[{"type": "text", ...}, {"type": "image_url", "image_url": {"url": ...}}]`) AND Gemini native
  `/v1beta` `inlineData` parts (while text-only Gemini calls leverage `GeminiNativeCharacterChatModel`
  for double-layer explicit Context Caching).
- Enforces `top_p=0.78` when `temperature > 1.05` (falsified redline D11); supports Cold-Writer `<= 0.7`.
- Records exact `CallTelemetry` (tokens, KV cache hits, latency, CNY cost, errors) into `MindV3Store`.
- Never logs or leaks API keys.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from companion_daemon.llm import GeminiNativeCharacterChatModel, ModelCallUsage

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .models import CallTelemetry
from .store import MindV3Store

_JSON_OBJ_RE = re.compile(r"\{.*\}", re.S)
_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.S | re.IGNORECASE)


_USD_TO_CNY = 7.25


def estimate_cost_cny(
    model: str,
    *,
    prompt_tokens: int = 0,
    cache_hit_tokens: int = 0,
    completion_tokens: int = 0,
) -> float:
    """Published CNY cost accounting for DeepSeek, OpenRouter Gemini Flash-Lite, and Gemini Flash models."""
    pt = max(0, int(prompt_tokens))
    hit = max(0, min(pt, int(cache_hit_tokens)))
    miss = max(0, pt - hit)
    ct = max(0, int(completion_tokens))
    m = (model or "").lower()
    if "deepseek-v4-pro" in m or "deepseek-pro" in m:
        # DeepSeek-V4-Pro official CNY/1M (blended 75% off-peak 0.15/4.5/13.5 + 25% peak 0.30/9.0/27.0)
        return (hit * 0.1875 + miss * 5.625 + ct * 16.875) / 1_000_000.0
    if "deepseek-flash" in m or "deepseek-v4.1-flash" in m:
        # DeepSeek-V4.1-Flash official CNY/1M (blended 75% off-peak 0.02/1.0/4.0 + 25% peak 0.04/2.0/8.0)
        return (hit * 0.025 + miss * 1.25 + ct * 5.0) / 1_000_000.0
    if "deepseek" in m:
        # DeepSeek legacy/deepseek-chat benchmark rate: cache hit ¥0.2/M, cache miss ¥2.0/M, output ¥3.0/M
        return (hit * 0.2 + miss * 2.0 + ct * 3.0) / 1_000_000.0
    if "gemini-3.5-flash-lite" in m:
        # OpenRouter Google Gemini 3.5 Flash-Lite: $0.03/M cached, $0.30/M miss, $2.50/M out @ 7.25
        return (hit * 0.03 + miss * 0.30 + ct * 2.50) * _USD_TO_CNY / 1_000_000.0
    if "gemini-3-flash-preview" in m:
        return (hit * 0.05 + miss * 0.50 + ct * 3.00) * _USD_TO_CNY / 1_000_000.0
    if "google/gemini-3.8-flash" in m:
        return (hit * 0.083 + miss * 0.825 + ct * 4.125) * _USD_TO_CNY / 1_000_000.0
    if "minimax-m3.1-flash" in m:
        return (hit * 0.015 + miss * 0.15 + ct * 0.60) * _USD_TO_CNY / 1_000_000.0
    if "minimax-m3" in m:
        return (hit * 0.06 + miss * 0.30 + ct * 1.20) * _USD_TO_CNY / 1_000_000.0
    if "qwen3.7-plus" in m:
        return (hit * 0.064 + miss * 0.32 + ct * 1.28) * _USD_TO_CNY / 1_000_000.0
    if "glm-5.3" in m:
        return (hit * 0.0689 + miss * 0.0699 + ct * 1.40) * _USD_TO_CNY / 1_000_000.0
    if "tencent/hy4-flash" in m:
        return (hit * 0.0015 + miss * 0.035 + ct * 0.1405) * _USD_TO_CNY / 1_000_000.0
    if "hy4-flash" in m:
        # Tencent TokenHub direct hy4-flash CNY/1M (usage_metrics.py verified)
        return (hit * 0.02 + miss * 0.50 + ct * 2.00) / 1_000_000.0
    if "tencent/hy4" in m:
        return (hit * 0.021 + miss * 0.417 + ct * 1.2505) * _USD_TO_CNY / 1_000_000.0
    if m == "hy4" or m.startswith("hy4-"):
        # Tencent TokenHub direct hy4 CNY/1M benchmark fallback
        return (hit * 0.15 + miss * 3.00 + ct * 9.00) / 1_000_000.0
    if "gpt-6-luna-pro" in m:
        return (hit * 0.010 + miss * 0.100 + ct * 0.500) * _USD_TO_CNY / 1_000_000.0
    if "mimo-v2.6" in m:
        return (hit * 0.050 + miss * 0.500 + ct * 1.000) * _USD_TO_CNY / 1_000_000.0
    if "gemma-4" in m:
        return (hit * 0.05 + miss * 0.14 + ct * 0.36) * _USD_TO_CNY / 1_000_000.0
    # Gemini Flash estimate (~$0.15/M input, ~$0.0375/M cached, ~$0.60/M output @ 7.2 CNY/USD)
    return (hit * 0.27 + miss * 1.08 + ct * 4.32) / 1_000_000.0


def _resolve_top_p(temperature: float) -> float:
    """Falsified redline D11: clamp top_p=0.78 whenever temperature > 1.05."""
    if temperature > 1.05:
        return 0.78
    if temperature <= 0.7:
        return 0.85
    return 0.92


def build_openai_user_content(
    user_prompt: str,
    image_data_urls: list[str] | None = None,
) -> str | list[dict[str, Any]]:
    """Build OpenAI-compatible user content (plain str when text-only; multimodal parts when images present)."""
    urls = [str(u).strip() for u in (image_data_urls or []) if isinstance(u, str) and u.strip()]
    if not urls:
        return user_prompt
    parts: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
    for url in urls:
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def build_openrouter_payload(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    image_data_urls: list[str] | None = None,
    max_tokens: int = 1200,
    json_mode: bool = False,
    enable_prompt_cache: bool = True,
    disable_reasoning: bool = False,
    reasoning_effort: str = "",
    history_messages: list[dict[str, Any]] | None = None,
    frequency_penalty: float | None = None,
    presence_penalty: float | None = None,
) -> dict[str, Any]:
    """Build OpenRouter OpenAI-compatible payload with dual-breakpoint ephemeral caching & reasoning control."""
    eff_temp = max(0.0, float(temperature))
    _TIER1_MARKERS = (
        "\n\n【二十岁之后的续写与当下成长",
        "\n\n【近阶段跨周/跨月人生主线与已落定节点",
    )
    if enable_prompt_cache and system_prompt:
        split_positions = [
            pos for marker in _TIER1_MARKERS if (pos := system_prompt.find(marker)) >= 0
        ]
        if split_positions:
            split_idx = min(split_positions)
            t0_text = system_prompt[:split_idx]
            t1_tail = system_prompt[split_idx:]
            sys_content: str | list[dict[str, Any]] = [
                {"type": "text", "text": t0_text, "cache_control": {"type": "ephemeral"}},
                {
                    "type": "text",
                    "text": t1_tail,
                    "cache_control": {"type": "ephemeral"},
                },
            ]
        else:
            sys_content = [
                {"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}
            ]
    else:
        sys_content = system_prompt
    msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_content}]
    if history_messages:
        # Copy history messages and attach a second ephemeral cache breakpoint on the latest
        # historical `user` message (OpenAI-spec compliant across all providers) so growing
        # multi-turn chat history hits prompt cache instead of paying uncached input every turn.
        hist_copies = [dict(m) for m in history_messages]
        if enable_prompt_cache:
            for idx in range(len(hist_copies) - 1, -1, -1):
                if hist_copies[idx].get("role") == "user" and isinstance(hist_copies[idx].get("content"), str):
                    txt = hist_copies[idx]["content"]
                    if txt:
                        hist_copies[idx]["content"] = [
                            {"type": "text", "text": txt, "cache_control": {"type": "ephemeral"}}
                        ]
                    break
        msgs.extend(hist_copies)
    msgs.append(
        {
            "role": "user",
            "content": build_openai_user_content(user_prompt, image_data_urls),
        }
    )

    eff = (reasoning_effort or "").strip().lower()
    if not eff and disable_reasoning:
        eff = "off"

    reasoning_cfg: dict[str, Any] | None = None
    think_headroom = 0
    if eff in {"minimal", "low", "medium", "high"}:
        reasoning_cfg = {"effort": eff}
        think_headroom = 600 if eff in {"minimal", "low"} else 1200
    elif eff.startswith("budget:") and eff[7:].isdigit():
        budget_tok = max(64, min(4096, int(eff[7:])))
        reasoning_cfg = {"max_tokens": budget_tok}
        think_headroom = budget_tok + 400
    elif eff in {"on", "enabled", "true"}:
        reasoning_cfg = {"enabled": True}
        think_headroom = 1000
    elif eff in {"off", "none", "disabled", "false"}:
        reasoning_cfg = {"enabled": False}
    elif eff in {"default", "auto"}:
        think_headroom = 1000

    payload: dict[str, Any] = {
        "model": model,
        "messages": msgs,
        "temperature": eff_temp,
        "top_p": _resolve_top_p(eff_temp),
        "max_tokens": max(64, int(max_tokens)) + think_headroom,
    }
    if frequency_penalty is not None:
        payload["frequency_penalty"] = float(frequency_penalty)
    if presence_penalty is not None:
        payload["presence_penalty"] = float(presence_penalty)
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if reasoning_cfg is not None:
        payload["reasoning"] = reasoning_cfg
    return payload


def build_deepseek_payload(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    image_data_urls: list[str] | None = None,
    max_tokens: int = 1500,
    reasoning_effort: str = "",
    json_mode: bool = True,
    history_messages: list[dict[str, Any]] | None = None,
    frequency_penalty: float | None = None,
    presence_penalty: float | None = None,
) -> dict[str, Any]:
    """Build DeepSeek OpenAI-compatible request payload with D11 top_p guard, native multi-turn & thinking control."""
    eff_temp = max(0.0, float(temperature))
    effort = (reasoning_effort or "").strip().lower()
    use_think = effort in {"low", "medium", "high"}
    disable_think = effort in {"none", "off", "disabled"}
    eff_max_tokens = max(64, int(max_tokens)) + (700 if use_think else 0)
    msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if history_messages:
        msgs.extend(history_messages)
    msgs.append(
        {
            "role": "user",
            "content": build_openai_user_content(user_prompt, image_data_urls),
        }
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": msgs,
        "temperature": eff_temp,
        "top_p": _resolve_top_p(eff_temp),
        "max_tokens": eff_max_tokens,
    }
    if not use_think:
        if frequency_penalty is not None:
            payload["frequency_penalty"] = float(frequency_penalty)
        if presence_penalty is not None:
            payload["presence_penalty"] = float(presence_penalty)
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if use_think:
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = effort
    elif disable_think:
        payload["thinking"] = {"type": "disabled"}
    return payload


def build_tokenhub_payload(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    image_data_urls: list[str] | None = None,
    max_tokens: int = 1200,
    reasoning_effort: str = "off",
    json_mode: bool = False,
    history_messages: list[dict[str, Any]] | None = None,
    frequency_penalty: float | None = None,
    presence_penalty: float | None = None,
) -> dict[str, Any]:
    """Build Tencent Cloud TokenHub direct payload (`hy4` temp <= 0.80, omit `top_p`, native `thinking` + implicit cache)."""
    is_hy4 = "hy4" in (model or "").lower()
    temp_ceiling = 0.80 if is_hy4 else 1.25
    eff_temp = max(0.0, min(float(temperature), temp_ceiling))
    eff = (reasoning_effort or "").strip().lower()
    disable_think = eff in {"off", "none", "disabled", "false"}
    enable_think = eff in {"on", "enabled", "true", "low", "medium", "high"}
    headroom = 0
    if eff in {"low"}:
        headroom = 800
    elif enable_think or eff in {"default", "auto"}:
        # TokenHub hy4 thinking traces with the full 10k-char atlas routinely use 1,800-2,600 tokens;
        # provide generous headroom so `content` is never truncated empty inside reasoning_content.
        headroom = 2800 if is_hy4 else 1200

    msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if history_messages:
        msgs.extend(dict(m) for m in history_messages)
    msgs.append(
        {
            "role": "user",
            "content": build_openai_user_content(user_prompt, image_data_urls),
        }
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": msgs,
        "temperature": eff_temp,
        "max_tokens": max(64, int(max_tokens)) + headroom,
    }
    if not is_hy4 and eff_temp > 1.05:
        payload["top_p"] = 0.78
    if frequency_penalty is not None:
        payload["frequency_penalty"] = max(-2.0, min(2.0, float(frequency_penalty)))
    if presence_penalty is not None:
        payload["presence_penalty"] = max(-2.0, min(2.0, float(presence_penalty)))
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if disable_think:
        payload["thinking"] = {"type": "disabled"}
    elif enable_think:
        payload["thinking"] = {"type": "enabled"}
        if eff in {"low", "medium", "high"}:
            payload["reasoning_effort"] = eff
    return payload


def build_gemini_multimodal_payload(
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    image_data_urls: list[str] | None = None,
    max_tokens: int = 1500,
) -> dict[str, Any]:
    """Build Gemini native `/v1beta` generateContent payload with native `inlineData` image parts."""
    eff_temp = max(0.0, min(float(temperature), 1.25))
    parts: list[dict[str, Any]] = [{"text": user_prompt}]
    for raw_url in image_data_urls or []:
        url = str(raw_url or "").strip()
        if not url:
            continue
        m = _DATA_URL_RE.match(url)
        if m:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": m.group(1).strip(),
                        "data": m.group(2).strip(),
                    }
                }
            )
        else:
            parts.append({"fileData": {"fileUri": url}})

    gen_cfg: dict[str, Any] = {
        "temperature": eff_temp,
        "maxOutputTokens": max(64, int(max_tokens)),
        "responseMimeType": "application/json",
        "thinkingConfig": {"thinkingBudget": 0},
    }
    if eff_temp > 1.05:
        gen_cfg["topP"] = 0.78

    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    return payload


class UnifiedLLMClient:
    """Unified multimodal LLM client supporting OpenRouter (Gemini 3.5 Flash-Lite), DeepSeek, and native Gemini."""

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store | None = None,
        *,
        provider_override: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self._clock: Clock = resolve_clock(clock)
        self.provider = (provider_override or config.primary_provider or "deepseek").strip().lower()
        self.telemetry: list[CallTelemetry] = []
        self._gemini: GeminiNativeCharacterChatModel | None = None
        self._http: httpx.AsyncClient | None = None
        self._last_gemini_usage: ModelCallUsage | None = None
        self._deepseek_endpoint: str = "/v1/chat/completions"
        self._openrouter_endpoint: str = "/chat/completions"
        self._tokenhub_endpoint: str = "/chat/completions"
        self._retry_transient: bool = transport is None

        if self.provider == "deepseek":
            self.model = config.deepseek_model or "deepseek-chat"
            base = (config.deepseek_base_url or "https://api.deepseek.com").rstrip("/")
            if base.endswith("/v1"):
                self._deepseek_endpoint = "/chat/completions"
            else:
                self._deepseek_endpoint = "/v1/chat/completions"
            self._http = httpx.AsyncClient(
                base_url=base,
                timeout=45.0,
                headers={"Authorization": f"Bearer {config.deepseek_api_key or ''}"},
                transport=transport,
            )
        elif self.provider == "tokenhub":
            self.model = config.tokenhub_model or "hy4"
            base = (config.tokenhub_base_url or "https://tokenhub.tencentmaas.com/v1").rstrip("/")
            self._tokenhub_endpoint = "/chat/completions" if base.endswith("/v1") else "/v1/chat/completions"
            th_kwargs: dict[str, Any] = {
                "base_url": base,
                "timeout": 60.0,
                "headers": {
                    "Authorization": f"Bearer {config.tokenhub_api_key or ''}",
                    "Content-Type": "application/json",
                },
            }
            if transport is not None:
                th_kwargs["transport"] = transport
            else:
                th_kwargs["transport"] = httpx.AsyncHTTPTransport(retries=2)
            self._http = httpx.AsyncClient(**th_kwargs)
        elif self.provider == "openrouter":
            self.model = config.openrouter_model or "google/gemini-3.5-flash-lite"
            base = (config.openrouter_base_url or "https://openrouter.ai/api/v1").rstrip("/")
            self._openrouter_endpoint = "/chat/completions"
            client_kwargs: dict[str, Any] = {
                "base_url": base,
                "timeout": 60.0,
                "headers": {
                    "Authorization": f"Bearer {config.openrouter_api_key or ''}",
                    "Content-Type": "application/json",
                },
            }
            if transport is not None:
                client_kwargs["transport"] = transport
            else:
                client_kwargs["transport"] = httpx.AsyncHTTPTransport(
                    proxy=config.openai_proxy_url or None,
                    retries=2,
                )
            self._http = httpx.AsyncClient(**client_kwargs)
        elif self.provider == "gemini":
            self.model = config.gemini_model or "gemini-3.8-flash"
            self._gemini = GeminiNativeCharacterChatModel(
                api_key=config.gemini_api_key or "",
                base_url=config.gemini_base_url,
                model=self.model,
                tool_result_carrier="json_object",
                reasoning_effort="none",
                max_completion_tokens=1600,
                proxy_url=config.openai_proxy_url,
                transport=transport,
                usage_observer=self._on_gemini_usage,
            )
        else:
            raise ValueError(f"Unsupported Mind v3 LLM provider: {self.provider!r}")

    def __repr__(self) -> str:
        return f"UnifiedLLMClient(provider={self.provider!r}, model={self.model!r})"

    def _on_gemini_usage(self, usage: ModelCallUsage) -> None:
        self._last_gemini_usage = usage

    def _sanitize_error(self, exc: Exception) -> str:
        msg = f"{type(exc).__name__}: {exc}"
        for secret in (
            self.config.deepseek_api_key,
            self.config.gemini_api_key,
            self.config.openrouter_api_key,
            self.config.tokenhub_api_key,
        ):
            if secret and secret in msg:
                msg = msg.replace(secret, "[REDACTED]")
        return msg[:240]

    def _record_telemetry(self, tel: CallTelemetry) -> None:
        self.telemetry.append(tel)
        if self.store is not None:
            self.store.record_usage(tel)

    async def _post_http(self, endpoint: str, payload: dict[str, Any]) -> httpx.Response:
        assert self._http is not None
        attempts = 2 if self._retry_transient else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                return await self._http.post(endpoint, json=payload)
            except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float = 0.85,
        image_data_urls: list[str] | None = None,
        max_tokens: int = 1200,
        history_messages: list[dict[str, Any]] | None = None,
        frequency_penalty: float | None = None,
        presence_penalty: float | None = None,
        reasoning_override: str | None = None,
    ) -> tuple[str, str, CallTelemetry]:
        """Complete a free-text (non-JSON) multimodal LLM call with prompt caching and exact telemetry."""
        t0 = time.perf_counter()
        cleaned_images = [
            str(u).strip() for u in (image_data_urls or []) if isinstance(u, str) and u.strip()
        ]
        pt = 0
        hit = 0
        ct = 0
        billed_usd: float | None = None
        raw = ""
        reasoning = ""

        ds_effort = ""
        or_effort = "off"
        th_effort = "off"
        is_mind_turn = (
            purpose.startswith("mind_v3_")
            and "consolidation" not in purpose
            and "bookkeeper" not in purpose
        )
        override_eff = (reasoning_override or "").strip().lower()
        if self.provider == "deepseek":
            raw_eff = override_eff or str(getattr(self.config, "deepseek_reasoning_effort", "low") or "").strip().lower()
            if (is_mind_turn or bool(override_eff)) and raw_eff in {"low", "medium", "high", "none", "off", "disabled"}:
                ds_effort = raw_eff
        elif self.provider == "tokenhub":
            raw_th_eff = override_eff or str(getattr(self.config, "tokenhub_reasoning_effort", "off") or "off").strip().lower()
            if (is_mind_turn or bool(override_eff)) and raw_th_eff in {
                "off",
                "none",
                "disabled",
                "on",
                "enabled",
                "low",
                "medium",
                "high",
                "default",
                "auto",
            }:
                th_effort = raw_th_eff
        elif self.provider == "openrouter":
            raw_or_eff = override_eff or str(getattr(self.config, "openrouter_reasoning_effort", "off") or "off").strip().lower()
            if (is_mind_turn or bool(override_eff)) and (
                raw_or_eff
                in {
                    "off",
                    "none",
                    "disabled",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "on",
                    "enabled",
                    "default",
                    "auto",
                }
                or (raw_or_eff.startswith("budget:") and raw_or_eff[7:].isdigit())
            ):
                or_effort = raw_or_eff

        try:
            if self.provider == "openrouter":
                assert self._http is not None
                payload = build_openrouter_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    json_mode=False,
                    enable_prompt_cache=True,
                    reasoning_effort=or_effort,
                    history_messages=history_messages,
                    frequency_penalty=frequency_penalty,
                    presence_penalty=presence_penalty,
                )
                resp = await self._post_http(self._openrouter_endpoint, payload)
                if resp.status_code == 400 and "reasoning" in (resp.text or "").lower():
                    cur_r = payload.get("reasoning")
                    if cur_r == {"enabled": False} and "mandatory" in (resp.text or "").lower():
                        payload["reasoning"] = {"effort": "low"}
                        resp = await self._post_http(self._openrouter_endpoint, payload)
                    elif isinstance(cur_r, dict) and "effort" in cur_r:
                        payload["reasoning"] = {"enabled": True}
                        resp = await self._post_http(self._openrouter_endpoint, payload)
                    if resp.status_code == 400 and "reasoning" in (resp.text or "").lower():
                        payload.pop("reasoning", None)
                        resp = await self._post_http(self._openrouter_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                msg_obj = data["choices"][0]["message"]
                raw = str(msg_obj.get("content") or "")
                reasoning = str(msg_obj.get("reasoning") or msg_obj.get("reasoning_content") or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
                if usage.get("cost") is not None:
                    try:
                        billed_usd = float(usage["cost"])
                    except (TypeError, ValueError):
                        billed_usd = None
            elif self.provider == "tokenhub":
                assert self._http is not None
                payload = build_tokenhub_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    reasoning_effort=th_effort,
                    json_mode=False,
                    history_messages=history_messages,
                    frequency_penalty=frequency_penalty,
                    presence_penalty=presence_penalty,
                )
                resp = await self._post_http(self._tokenhub_endpoint, payload)
                if resp.status_code == 400 and any(
                    k in payload for k in ("reasoning_effort", "frequency_penalty", "presence_penalty")
                ):
                    payload.pop("reasoning_effort", None)
                    payload.pop("frequency_penalty", None)
                    payload.pop("presence_penalty", None)
                    resp = await self._post_http(self._tokenhub_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                msg_obj = data["choices"][0]["message"]
                raw = str(msg_obj.get("content") or "")
                reasoning = str(msg_obj.get("reasoning_content") or msg_obj.get("reasoning") or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int(
                    usage.get("prompt_cache_hit_tokens")
                    or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    or 0
                )
                ct = int(usage.get("completion_tokens") or 0)
            elif self.provider == "deepseek":
                assert self._http is not None
                payload = build_deepseek_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    reasoning_effort=ds_effort,
                    json_mode=False,
                    history_messages=history_messages,
                    frequency_penalty=frequency_penalty,
                    presence_penalty=presence_penalty,
                )
                resp = await self._post_http(self._deepseek_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                msg_obj = data["choices"][0]["message"]
                raw = str(msg_obj.get("content") or "")
                reasoning = str(msg_obj.get("reasoning_content") or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int(
                    usage.get("prompt_cache_hit_tokens")
                    or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    or 0
                )
                ct = int(usage.get("completion_tokens") or 0)
            else:
                assert self._gemini is not None
                payload = build_gemini_multimodal_payload(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                )
                payload["generationConfig"].pop("responseMimeType", None)
                resp = await self._gemini.client.post(
                    self._gemini._completion_url(),
                    headers=self._gemini._completion_headers(),
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                msg_obj = self._gemini._response_message(data)
                raw = str(msg_obj.get("content") or "")
                usage = self._gemini._response_usage(data)
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            tel = CallTelemetry(
                recorded_at=self._clock.now(),
                provider=self.provider,
                model=self.model,
                purpose=purpose,
                latency_ms=ms,
                prompt_tokens=pt,
                cache_hit_tokens=hit,
                completion_tokens=ct,
                cost_cny=estimate_cost_cny(
                    self.model,
                    prompt_tokens=pt,
                    cache_hit_tokens=hit,
                    completion_tokens=ct,
                ),
                error=self._sanitize_error(exc),
            )
            self._record_telemetry(tel)
            raise

        ms = int((time.perf_counter() - t0) * 1000)
        cost_cny = (
            billed_usd * _USD_TO_CNY
            if billed_usd is not None and billed_usd >= 0.0
            else estimate_cost_cny(
                self.model,
                prompt_tokens=pt,
                cache_hit_tokens=hit,
                completion_tokens=ct,
            )
        )
        tel = CallTelemetry(
            recorded_at=self._clock.now(),
            provider=self.provider,
            model=self.model,
            purpose=purpose,
            latency_ms=ms,
            prompt_tokens=pt,
            cache_hit_tokens=hit,
            completion_tokens=ct,
            cost_cny=cost_cny,
            error="",
        )
        self._record_telemetry(tel)
        return raw, reasoning, tel

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str,
        temperature: float = 0.95,
        image_data_urls: list[str] | None = None,
        max_tokens: int = 1500,
    ) -> tuple[dict[str, Any], CallTelemetry]:
        """Complete a JSON-object LLM call with multimodal image support and exact telemetry."""
        t0 = time.perf_counter()
        cleaned_images = [
            str(u).strip() for u in (image_data_urls or []) if isinstance(u, str) and u.strip()
        ]
        pt = 0
        hit = 0
        ct = 0
        billed_usd: float | None = None
        err = ""
        raw = ""

        is_mind_turn = (
            purpose.startswith("mind_v3_")
            and "consolidation" not in purpose
            and "bookkeeper" not in purpose
        )
        # Enable DeepSeek lowthink for MindCore dialogue/reflection turns when configured,
        # while explicitly disabling thinking on Cold-Writer background JSON jobs (bookkeeper,
        # consolidation, world_engine) for DeepSeek V4 endpoints that otherwise default to thinking ON.
        ds_effort = ""
        if self.provider == "deepseek":
            raw_eff = str(getattr(self.config, "deepseek_reasoning_effort", "low") or "").strip().lower()
            if is_mind_turn and raw_eff in {"low", "medium", "high"}:
                ds_effort = raw_eff
            elif (not is_mind_turn) and any(
                k in (self.model or "").lower() for k in ("deepseek-flash", "deepseek-v4")
            ):
                ds_effort = "disabled"

        try:
            if self.provider == "deepseek":
                assert self._http is not None
                payload = build_deepseek_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    reasoning_effort=ds_effort,
                )
                resp = await self._post_http(self._deepseek_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                raw = str(data["choices"][0]["message"]["content"] or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int(
                    usage.get("prompt_cache_hit_tokens")
                    or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    or 0
                )
                ct = int(usage.get("completion_tokens") or 0)
            elif self.provider == "tokenhub":
                assert self._http is not None
                payload = build_tokenhub_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    reasoning_effort="off",
                    json_mode=True,
                )
                resp = await self._post_http(self._tokenhub_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                raw = str(data["choices"][0]["message"]["content"] or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int(
                    usage.get("prompt_cache_hit_tokens")
                    or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    or 0
                )
                ct = int(usage.get("completion_tokens") or 0)
            elif self.provider == "openrouter":
                assert self._http is not None
                payload = build_openrouter_payload(
                    model=self.model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    image_data_urls=cleaned_images or None,
                    max_tokens=max_tokens,
                    json_mode=True,
                    enable_prompt_cache=True,
                    reasoning_effort="off",
                )
                resp = await self._post_http(self._openrouter_endpoint, payload)
                if resp.status_code == 400 and "reasoning" in (resp.text or "").lower():
                    payload.pop("reasoning", None)
                    resp = await self._post_http(self._openrouter_endpoint, payload)
                resp.raise_for_status()
                data = resp.json()
                raw = str(data["choices"][0]["message"]["content"] or "")
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                hit = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
                if usage.get("cost") is not None:
                    try:
                        billed_usd = float(usage["cost"])
                    except (TypeError, ValueError):
                        billed_usd = None
            else:
                assert self._gemini is not None
                if cleaned_images:
                    # GeminiNativeCharacterChatModel._split_system_and_contents is text-only;
                    # use native /v1beta generateContent with inlineData parts for multimodal vision.
                    payload = build_gemini_multimodal_payload(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        temperature=temperature,
                        image_data_urls=cleaned_images,
                        max_tokens=max_tokens,
                    )
                    resp = await self._gemini.client.post(
                        self._gemini._completion_url(),
                        headers=self._gemini._completion_headers(),
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    msg_obj = self._gemini._response_message(data)
                    raw = str(msg_obj.get("content") or "")
                    usage = self._gemini._response_usage(data)
                    pt = int(usage.get("prompt_tokens") or 0)
                    hit = int(
                        (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                    )
                    ct = int(usage.get("completion_tokens") or 0)
                else:
                    self._last_gemini_usage = None
                    prev_max = self._gemini.max_completion_tokens
                    self._gemini.max_completion_tokens = max(64, int(max_tokens))
                    try:
                        raw, _ = await self._gemini.complete_json_with_usage(
                            [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            temperature=temperature,
                        )
                    finally:
                        self._gemini.max_completion_tokens = prev_max
                    u = self._last_gemini_usage
                    pt = int(u.prompt_tokens or 0) if u else 0
                    hit = int(u.cache_hit_tokens or 0) if u else 0
                    ct = int(u.completion_tokens or 0) if u else 0
                    err = str(u.error or "") if u else ""
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            tel = CallTelemetry(
                recorded_at=self._clock.now(),
                provider=self.provider,
                model=self.model,
                purpose=purpose,
                latency_ms=ms,
                prompt_tokens=pt,
                cache_hit_tokens=hit,
                completion_tokens=ct,
                cost_cny=estimate_cost_cny(
                    self.model,
                    prompt_tokens=pt,
                    cache_hit_tokens=hit,
                    completion_tokens=ct,
                ),
                error=self._sanitize_error(exc),
            )
            self._record_telemetry(tel)
            raise

        parsed = self._parse_json(raw)
        if "parse_error" in parsed:
            # Single lightweight recovery retry at lower temperature so a stray unescaped quote
            # never silently ghosts an inbound user turn.
            retry_prompt = (
                f"{user_prompt}\n\n"
                "（格式校正：只输出一个严格合法的 JSON 对象，所有字符串内不要使用未转义的英文双引号 \" ，"
                "中文对话引用请用「」或“”。）"
            )
            retry_temp = min(float(temperature), 0.5)
            retry_max_tokens = max(int(max_tokens), 2400)
            try:
                if self.provider == "deepseek":
                    assert self._http is not None
                    retry_ds_effort = ds_effort or ("disabled" if not is_mind_turn else "")
                    retry_payload = build_deepseek_payload(
                        model=self.model,
                        system_prompt=system_prompt,
                        user_prompt=retry_prompt,
                        temperature=retry_temp,
                        image_data_urls=cleaned_images or None,
                        max_tokens=retry_max_tokens,
                        reasoning_effort=retry_ds_effort,
                    )
                    r2 = await self._http.post(self._deepseek_endpoint, json=retry_payload)
                    r2.raise_for_status()
                    d2 = r2.json()
                    raw2 = str(d2["choices"][0]["message"]["content"] or "")
                    u2 = d2.get("usage") or {}
                    pt += int(u2.get("prompt_tokens") or 0)
                    hit += int(
                        u2.get("prompt_cache_hit_tokens")
                        or (u2.get("prompt_tokens_details") or {}).get("cached_tokens")
                        or 0
                    )
                    ct += int(u2.get("completion_tokens") or 0)
                    cand2 = self._parse_json(raw2)
                    if "parse_error" not in cand2:
                        parsed = cand2
                elif self.provider == "tokenhub":
                    assert self._http is not None
                    retry_payload = build_tokenhub_payload(
                        model=self.model,
                        system_prompt=system_prompt,
                        user_prompt=retry_prompt,
                        temperature=retry_temp,
                        image_data_urls=cleaned_images or None,
                        max_tokens=retry_max_tokens,
                        reasoning_effort="off",
                        json_mode=True,
                    )
                    r2 = await self._http.post(self._tokenhub_endpoint, json=retry_payload)
                    r2.raise_for_status()
                    d2 = r2.json()
                    raw2 = str(d2["choices"][0]["message"]["content"] or "")
                    u2 = d2.get("usage") or {}
                    pt += int(u2.get("prompt_tokens") or 0)
                    hit += int(
                        u2.get("prompt_cache_hit_tokens")
                        or (u2.get("prompt_tokens_details") or {}).get("cached_tokens")
                        or 0
                    )
                    ct += int(u2.get("completion_tokens") or 0)
                    cand2 = self._parse_json(raw2)
                    if "parse_error" not in cand2:
                        parsed = cand2
                elif self.provider == "openrouter":
                    assert self._http is not None
                    retry_payload = build_openrouter_payload(
                        model=self.model,
                        system_prompt=system_prompt,
                        user_prompt=retry_prompt,
                        temperature=retry_temp,
                        image_data_urls=cleaned_images or None,
                        max_tokens=retry_max_tokens,
                        json_mode=True,
                        enable_prompt_cache=True,
                        reasoning_effort="off",
                    )
                    r2 = await self._http.post(self._openrouter_endpoint, json=retry_payload)
                    r2.raise_for_status()
                    d2 = r2.json()
                    raw2 = str(d2["choices"][0]["message"]["content"] or "")
                    u2 = d2.get("usage") or {}
                    pt += int(u2.get("prompt_tokens") or 0)
                    hit += int((u2.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                    ct += int(u2.get("completion_tokens") or 0)
                    if u2.get("cost") is not None:
                        try:
                            billed_usd = (billed_usd or 0.0) + float(u2["cost"])
                        except (TypeError, ValueError):
                            pass
                    cand2 = self._parse_json(raw2)
                    if "parse_error" not in cand2:
                        parsed = cand2
                elif self._gemini is not None and not cleaned_images:
                    raw2, _ = await self._gemini.complete_json_with_usage(
                        [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": retry_prompt},
                        ],
                        temperature=retry_temp,
                    )
                    cand2 = self._parse_json(raw2)
                    if "parse_error" not in cand2:
                        parsed = cand2
            except Exception as retry_exc:
                err = self._sanitize_error(retry_exc)
            if "parse_error" in parsed and not err:
                err = "json_parse_error"

        ms = int((time.perf_counter() - t0) * 1000)
        final_cost = (
            billed_usd * _USD_TO_CNY
            if billed_usd is not None and billed_usd >= 0.0
            else estimate_cost_cny(
                self.model,
                prompt_tokens=pt,
                cache_hit_tokens=hit,
                completion_tokens=ct,
            )
        )
        tel = CallTelemetry(
            recorded_at=self._clock.now(),
            provider=self.provider,
            model=self.model,
            purpose=purpose,
            latency_ms=ms,
            prompt_tokens=pt,
            cache_hit_tokens=hit,
            completion_tokens=ct,
            cost_cny=final_cost,
            error=err,
        )
        self._record_telemetry(tel)
        return parsed, tel

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        txt = (raw or "").strip()
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\s*```$", "", txt).strip()
        candidates = [txt]
        m = _JSON_OBJ_RE.search(txt)
        if m and m.group(0) != txt:
            candidates.append(m.group(0))
        for cand in candidates:
            for cleaned in (cand, re.sub(r",\s*([}\]])", r"\1", cand)):
                try:
                    obj = json.loads(cleaned, strict=False)
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError:
                    continue
        return {"parse_error": txt[:200], "messages": []}

    async def aclose(self) -> None:
        if self._gemini is not None:
            await self._gemini.aclose()
        if self._http is not None:
            await self._http.aclose()


__all__ = [
    "UnifiedLLMClient",
    "build_deepseek_payload",
    "build_gemini_multimodal_payload",
    "build_openai_user_content",
    "build_openrouter_payload",
    "build_tokenhub_payload",
    "estimate_cost_cny",
]
