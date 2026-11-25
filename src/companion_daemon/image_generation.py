import base64
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import asyncio
import json
import logging
import math
import mimetypes
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Protocol
import httpx
from companion_daemon.image_requests import detect_style_tags
from companion_daemon.visual_identity import load_visual_identity
if TYPE_CHECKING:
    from companion_daemon.world_v2.model_usage_budget import WorldV2UsageStore
_LOG = logging.getLogger(__name__)
_PAID_GENERATE_LOCK = asyncio.Lock()
_IMAGE_SPEND_STORE: ContextVar[object | None] = ContextVar(
    "image_generation_spend_store", default=None
)
@dataclass(frozen=True)
class GeneratedImage:
    path: Path
    prompt: str
    attempts: int = 1
    content_type: str = "application/octet-stream"
_IMAGE_MAGIC: tuple[tuple[bytes, str, str], ...] = (
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
)
def sniff_generated_image_media_type(data: bytes) -> str | None:
    for magic, media_type, _suffix in _IMAGE_MAGIC:
        if data.startswith(magic):
            return media_type
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None
def sniff_generated_image_suffix(data: bytes) -> str | None:
    media_type = sniff_generated_image_media_type(data)
    if media_type == "image/webp":
        return ".webp"
    for _magic, candidate, suffix in _IMAGE_MAGIC:
        if candidate == media_type:
            return suffix
    return None
def persist_generated_image_bytes(output_path: Path, content: bytes) -> tuple[Path, str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = sniff_generated_image_suffix(content)
    media_type = sniff_generated_image_media_type(content) or "application/octet-stream"
    actual_path = output_path.with_suffix(suffix) if suffix else output_path
    actual_path.write_bytes(content)
    return actual_path, media_type
def _existing_generated_image(output_path: Path) -> Path | None:
    candidates = [output_path]
    for suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        candidate = output_path.with_suffix(suffix)
        if candidate not in candidates:
            candidates.append(candidate)
    for path in candidates:
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None
def _generated_from_bytes(
    output_path: Path, content: bytes, prompt: str, *, attempts: int = 1
) -> GeneratedImage:
    path, content_type = persist_generated_image_bytes(output_path, content)
    return GeneratedImage(
        path=path, prompt=prompt, attempts=attempts, content_type=content_type
    )
class ImageGenerator(Protocol):
    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Iterable[Path] = (),
    ) -> GeneratedImage: ...
class ImageGenerationProviderError(RuntimeError):
    def __init__(
        self,
        *,
        provider: str,
        kind: str,
        status_code: int | None = None,
        detail: str = "",
    ) -> None:
        self.provider = provider
        self.kind = kind
        self.status_code = status_code
        self.detail = detail[:240]
        super().__init__(
            ":".join(
                str(part)
                for part in (provider, kind, status_code, self.detail)
                if part not in (None, "")
            )
        )
    @property
    def retryable(self) -> bool:
        return self.kind in {"transient", "transport"}
class OpenAIImageGenerator:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-image-2",
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        spend_store: object | None = None,
        usage_store: "WorldV2UsageStore | None" = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.proxy_url = proxy_url
        self.transport = transport
        self.spend_store = spend_store
        self.usage_store = usage_store
    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Iterable[Path] = (),
    ) -> GeneratedImage:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        references = tuple(reference_images)
        async with _PAID_GENERATE_LOCK:
            reservation = _refuse_unbounded_image_spend(
                model=self.model,
                size=size,
                quality=quality,
                reference_count=len(references),
                spend_store=self.spend_store,
                usage_store=self.usage_store,
            )
            http_succeeded = False
            request_emitted = False
            provider_rejected = False
            usage_payload: dict[str, object] | None = None
            try:
                proxy_candidates: tuple[str | None, ...] = (
                    (self.proxy_url, None)
                    if (self.proxy_url and self.transport is None)
                    else (self.proxy_url,)
                )
                last_transport_exc: httpx.TransportError | None = None
                for active_proxy in proxy_candidates:
                    try:
                        async with _openai_client(
                            timeout=180,
                            proxy_url=active_proxy,
                            transport=self.transport,
                        ) as client:
                            if references:
                                files = [
                                    (
                                        "image[]",
                                        (
                                            path.name,
                                            path.read_bytes(),
                                            mimetypes.guess_type(path.name)[0]
                                            or "application/octet-stream",
                                        ),
                                    )
                                    for path in references
                                ]
                                request = client.build_request(
                                    "POST",
                                    f"{self.base_url}/images/edits",
                                    headers={"Authorization": f"Bearer {self.api_key}"},
                                    data={
                                        "model": self.model,
                                        "prompt": prompt,
                                        "size": size,
                                        "quality": quality,
                                        "output_format": "png",
                                    },
                                    files=files,
                                )
                            else:
                                request = client.build_request(
                                    "POST",
                                    f"{self.base_url}/images/generations",
                                    headers={
                                        "Authorization": f"Bearer {self.api_key}",
                                        "Content-Type": "application/json",
                                    },
                                    json={
                                        "model": self.model,
                                        "prompt": prompt,
                                        "size": size,
                                        "quality": quality,
                                        "output_format": "png",
                                    },
                                )
                            request_emitted = True
                            response = await client.send(request)
                            if response.status_code != 200:
                                provider_rejected = (
                                    400 <= response.status_code < 500
                                    and response.status_code not in {408, 429}
                                )
                                raise openai_provider_error(response, provider="openai_image")
                            http_succeeded = True
                            try:
                                payload = response.json()
                            except (ValueError, json.JSONDecodeError):
                                payload = None
                            if isinstance(payload, dict):
                                usage_payload = payload
                            last_transport_exc = None
                            break
                    except httpx.TransportError as exc:
                        last_transport_exc = exc
                        continue
                if last_transport_exc is not None:
                    raise last_transport_exc
            except ImageGenerationProviderError:
                raise
            except httpx.TransportError as exc:
                raise ImageGenerationProviderError(
                    provider="openai", kind="transport", detail=type(exc).__name__
                ) from exc
            finally:
                if http_succeeded:
                    _record_paid_image_generation(
                        model=self.model,
                        size=size,
                        quality=quality,
                        reference_count=len(references),
                        usage_payload=usage_payload,
                        spend_store=self.spend_store,
                        reservation=reservation,
                    )
                elif reservation is not None:
                    usage_store, token = reservation
                    usage_store.record_external_usage(
                        reservation_id=token,
                        kind="image_generation",
                        estimated_cny=None,
                        billing_state=(
                            "not_billed" if provider_rejected or not request_emitted else "unknown"
                        ),
                    )
            try:
                if not isinstance(usage_payload, dict):
                    raise ValueError("missing image payload")
                data = usage_payload["data"][0]
                image_b64 = data.get("b64_json") or data.get("image_base64")
                if not isinstance(image_b64, str) or not image_b64:
                    raise ValueError("missing image payload")
                return _generated_from_bytes(output_path, base64.b64decode(image_b64), prompt)
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ImageGenerationProviderError(
                    provider="openai", kind="invalid_response", detail=type(exc).__name__
                ) from exc


class ArkSeedreamImageGenerator:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://ark.cn-beijing.volces.com/api/v3",
        model: str = "doubao-seedream-4-0-250828",
        default_size: str = "2K",
        fallback_delegate: ImageGenerator | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.default_size = default_size
        self.fallback_delegate = fallback_delegate

    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Iterable[Path] = (),
    ) -> GeneratedImage:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        references = tuple(path for path in reference_images if path.is_file())
        if self.fallback_delegate is not None:
            try:
                return await self.fallback_delegate.generate(
                    prompt,
                    output_path=output_path,
                    size=size,
                    quality=quality,
                    reference_images=references,
                )
            except Exception as exc:
                _LOG.warning(
                    "Primary image generator failed (%s); falling back to Ark Seedream (%s)",
                    type(exc).__name__,
                    self.model,
                )
        ark_size = self.default_size if "x" in size else (size or self.default_size)
        body: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "size": ark_size,
            "response_format": "b64_json",
            "watermark": False,
        }
        if references:
            body["image"] = [_civitai_data_url(path) for path in references[:2]]
        try:
            async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
                resp = await client.post(
                    f"{self.base_url}/images/generations",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
                if resp.status_code != 200 and "image" in body:
                    body.pop("image", None)
                    resp = await client.post(
                        f"{self.base_url}/images/generations",
                        headers={
                            "Authorization": f"Bearer {self.api_key}",
                            "Content-Type": "application/json",
                        },
                        json=body,
                    )
                if resp.status_code != 200:
                    raise openai_provider_error(resp, provider="ark_seedream")
                payload = resp.json()
                data = payload["data"][0]
                if isinstance(data.get("b64_json"), str) and data["b64_json"]:
                    raw_bytes = base64.b64decode(data["b64_json"])
                else:
                    dl = await client.get(str(data["url"]), timeout=30)
                    dl.raise_for_status()
                    raw_bytes = dl.content
                return _generated_from_bytes(output_path, raw_bytes, prompt)
        except ImageGenerationProviderError:
            raise
        except httpx.TransportError as exc:
            raise ImageGenerationProviderError(
                provider="ark_seedream", kind="transport", detail=type(exc).__name__
            ) from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ImageGenerationProviderError(
                provider="ark_seedream", kind="invalid_response", detail=type(exc).__name__
            ) from exc
def openai_provider_error(
    response: httpx.Response, *, provider: str = "openai_image"
) -> ImageGenerationProviderError:
    detail = ""
    try:
        payload = response.json()
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        if isinstance(error, dict):
            detail = str(error.get("code") or error.get("type") or error.get("message") or "")
    except (ValueError, json.JSONDecodeError):
        pass
    normalized = detail.lower()
    if response.status_code in {408, 409, 429} or response.status_code >= 500:
        kind = "transient"
    elif any(token in normalized for token in ("policy", "safety", "content", "moderation")):
        kind = "policy"
    else:
        kind = "invalid_request"
    return ImageGenerationProviderError(
        provider=provider,
        kind=kind,
        status_code=response.status_code,
        detail=detail or f"http_{response.status_code}",
    )
def _image_spend_store(explicit: object | None) -> object | None:
    if explicit is not None:
        return explicit
    bound = _IMAGE_SPEND_STORE.get()
    if bound is not None:
        return bound
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    raw = os.environ.get("DATABASE_PATH", "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_file():
        return None
    from companion_daemon.db import CompanionStore
    return CompanionStore(path)
def _refuse_unbounded_image_spend(
    *,
    model: str,
    size: str,
    quality: str,
    reference_count: int,
    spend_store: object | None,
    usage_store: "WorldV2UsageStore | None" = None,
) -> "tuple[WorldV2UsageStore, str] | None":
    store = _image_spend_store(spend_store)
    from companion_daemon.budget import BudgetGate, image_render_estimate
    from companion_daemon.world_v2.model_usage_budget import (
        BackgroundSpendCapDenied,
        WorldV2UsageStore,
    )
    monthly, daily, soft, monthly_images = 80.0, 3.0, 2.0, 20
    vision_limit, audio_limit = 120, 60
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from companion_daemon.config import Settings
            settings = Settings()
            monthly = float(settings.monthly_budget_cny)
            daily = float(settings.daily_budget_cny)
            soft = float(settings.soft_daily_budget_cny)
            monthly_images = int(settings.monthly_image_limit)
            vision_limit = int(settings.monthly_vision_limit)
            audio_limit = int(settings.monthly_audio_limit)
        except Exception:
            pass
    estimate = image_render_estimate(
        reference_count=reference_count, size=size, quality=quality, attempts=1
    )
    shared_spend = usage_store is not None or getattr(store, "path", None) is not None
    if store is not None and hasattr(store, "usage_count"):
        gate = BudgetGate(
            store,  # type: ignore[arg-type]
            monthly_budget_cny=float("inf") if shared_spend else monthly,
            daily_budget_cny=float("inf") if shared_spend else daily,
            soft_daily_budget_cny=float("inf") if shared_spend else soft,
            monthly_image_limit=monthly_images,
            monthly_vision_limit=vision_limit,
            monthly_audio_limit=audio_limit,
        )
        decision = gate.check(estimate, automatic=True)
        if not decision.allowed:
            raise ImageGenerationProviderError(
                provider="openai_image",
                kind="spend_cap",
                detail="image_generation_spend_cap:" + decision.reason,
            )
    if usage_store is None:
        db_path = getattr(store, "path", None)
        if db_path is None:
            return None
        usage_store = WorldV2UsageStore(
            path=str(db_path),
            monthly_budget_cny=monthly,
            daily_budget_cny=daily,
            soft_daily_budget_cny=soft,
        )
    try:
        token = usage_store.admit_provider_call(
            purpose="image_generation",
            actor="agent:companion",
            provider="openai",
            model=model,
            prompt_characters=0,
            estimated_cny=estimate.cny,
        )
    except BackgroundSpendCapDenied as exc:
        raise ImageGenerationProviderError(
            provider="openai_image",
            kind="spend_cap",
            detail="image_generation_spend_cap:" + str(exc),
        ) from exc
    return usage_store, token
def _complete_openai_image_usage(payload: dict[str, object] | None) -> dict[str, int] | None:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None
    details = usage.get("input_tokens_details")
    if not isinstance(details, dict):
        return None
    counts = (
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        usage.get("total_tokens"),
        details.get("text_tokens"),
        details.get("image_tokens"),
    )
    validated: list[int] = []
    for value in counts:
        if type(value) is not int or value < 0:
            return None
        validated.append(value)
    input_tokens, output_tokens, total_tokens, text_tokens, image_tokens = validated
    if (
        output_tokens == 0
        or input_tokens != text_tokens + image_tokens
        or total_tokens != input_tokens + output_tokens
    ):
        return None
    return {
        "text_input_tokens": text_tokens,
        "image_input_tokens": image_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }
def _record_paid_image_generation(
    *,
    model: str,
    size: str,
    quality: str,
    reference_count: int,
    usage_payload: dict[str, object] | None,
    spend_store: object | None,
    reservation: "tuple[WorldV2UsageStore, str] | None" = None,
) -> None:
    from companion_daemon.usage_metrics import (
        CNY_PER_USD,
        estimate_gpt_image_2_cost_usd,
        parse_openai_image_usage,
    )
    parsed = _complete_openai_image_usage(usage_payload)
    usage_complete = parsed is not None
    if parsed is None:
        parsed = parse_openai_image_usage(None)
    usd, pricing_version = estimate_gpt_image_2_cost_usd(
        size=size,
        quality=quality,
        reference_count=reference_count,
        text_input_tokens=parsed["text_input_tokens"],
        image_input_tokens=parsed["image_input_tokens"] or None,
        output_tokens=parsed["output_tokens"] or None,
    )
    cny = round(usd * CNY_PER_USD, 4)
    note = (
        f"gpt-image:{model}:{size}:{quality}:refs={reference_count}"
        f":pricing={pricing_version}"
        f":cost_basis={'reported_tokens' if usage_complete else 'render_estimate'}"
    )
    if reservation is not None:
        usage_store, token = reservation
        usage_store.record_external_usage(
            reservation_id=token,
            kind="image_generation",
            estimated_cny=cny,
            billing_state="known" if usage_complete else "unknown",
            note=note,
        )
    else:
        store = _image_spend_store(spend_store)
        if store is not None and hasattr(store, "record_usage"):
            store.record_usage("image_generation", cny, note=note)
class CivitaiWorkflowImageGenerator:
    def __init__(
        self,
        api_key: str,
        *,
        model: str,
        base_url: str = "https://orchestration.civitai.com/v2/consumer",
        ecosystem: str = "sdxl",
        engine: str = "comfy",
        steps: int = 24,
        cfg_scale: float = 6.0,
        denoise_strength: float = 0.58,
        allow_mature_content: bool = True,
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.ecosystem = ecosystem
        self.engine = engine
        self.steps = steps
        self.cfg_scale = cfg_scale
        self.denoise_strength = denoise_strength
        self.allow_mature_content = allow_mature_content
        self.proxy_url = proxy_url
        self.transport = transport
    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Iterable[Path] = (),
    ) -> GeneratedImage:
        del quality
        output_path.parent.mkdir(parents=True, exist_ok=True)
        width, height = _civitai_dimensions(size)
        references = tuple(path for path in reference_images if path.is_file())
        input_payload: dict[str, object] = {
            "engine": self.engine,
            "ecosystem": self.ecosystem,
            "model": self.model,
            "prompt": prompt,
            "negativePrompt": _civitai_negative_prompt(),
            "width": width,
            "height": height,
            "steps": self.steps,
            "cfgScale": self.cfg_scale,
            "quantity": 1,
            "outputFormat": "png",
        }
        if references:
            input_payload.update(
                {
                    "operation": "createVariant",
                    "image": _civitai_data_url(references[0]),
                    "denoiseStrength": self.denoise_strength,
                }
            )
        else:
            input_payload["operation"] = "createImage"
        workflow = {
            "ephemeral": True,
            "allowMatureContent": self.allow_mature_content,
            "externalId": _civitai_external_id(
                prompt,
                references,
                model=self.model,
                width=width,
                height=height,
            ),
            "steps": [{"$type": "imageGen", "input": input_payload}],
        }
        try:
            async with _openai_client(
                timeout=195,
                proxy_url=self.proxy_url,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    f"{self.base_url}/workflows",
                    params={"wait": 180},
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=workflow,
                )
                if response.is_error:
                    raise _civitai_provider_error(response)
                payload = response.json()
                workflow_id = str(payload.get("id") or "") if isinstance(payload, dict) else ""
                while _civitai_workflow_pending(payload):
                    if not workflow_id:
                        raise ValueError("missing workflow id")
                    await asyncio.sleep(2.0)
                    response = await client.get(
                        f"{self.base_url}/workflows/{workflow_id}",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                    )
                    if response.is_error:
                        raise _civitai_provider_error(response)
                    payload = response.json()
                image_url = _civitai_image_url(payload)
                if not image_url:
                    raise _civitai_terminal_error(payload)
                artifact = await client.get(image_url, follow_redirects=True)
                if artifact.is_error:
                    raise _civitai_provider_error(artifact)
                return _generated_from_bytes(output_path, artifact.content, prompt)
        except ImageGenerationProviderError:
            raise
        except httpx.TransportError as exc:
            raise ImageGenerationProviderError(
                provider="civitai_image", kind="transport", detail=type(exc).__name__
            ) from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ImageGenerationProviderError(
                provider="civitai_image", kind="invalid_response", detail=type(exc).__name__
            ) from exc
class CivitaiTemplateWorkflowImageGenerator(CivitaiWorkflowImageGenerator):
    _PROMPT_SLOT = "{{render_prompt}}"
    _IDENTITY_SLOT = "{{identity_reference_data_url}}"
    _SEED_SLOT = "{{seed}}"
    _SUBMISSION_WAIT_SECONDS = 8
    _REQUEST_TIMEOUT_SECONDS = 20
    _RECONCILE_MIN_INTERVAL_SECONDS = 15
    _ABANDON_AFTER = timedelta(hours=4)
    def __init__(
        self,
        api_key: str,
        *,
        template_path: Path,
        base_url: str = "https://orchestration.civitai.com/v2/consumer",
        proxy_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        require_reference_free: bool = False,
        spend_store: object | None = None,
    ) -> None:
        self.template_path = template_path
        self.template = _load_civitai_imagegen_template(
            template_path,
            require_reference_free=require_reference_free,
        )
        self.require_reference_free = require_reference_free
        self.spend_store = spend_store
        self._submit_lock = asyncio.Lock()
        self._uses_dynamic_identity_anchor = (
            _template_imagegen_input(self.template).get("images") == [self._IDENTITY_SLOT]
        )
        super().__init__(
            api_key,
            model="template",
            base_url=base_url,
            ecosystem="krea2",
            engine="comfy",
            allow_mature_content=bool(self.template.get("allowMatureContent", True)),
            proxy_url=proxy_url,
            transport=transport,
        )
    async def generate(
        self,
        prompt: str,
        *,
        output_path: Path,
        size: str = "1024x1536",
        quality: str = "medium",
        reference_images: Iterable[Path] = (),
    ) -> GeneratedImage:
        del quality
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prior = _read_civitai_workflow_receipt(output_path)
        existing = _existing_generated_image(output_path)
        if (
            existing is not None
            and prior.get("status") == "succeeded"
            and prior.get("has_output") is True
        ):
            media_type = sniff_generated_image_media_type(existing.read_bytes()) or (
                "application/octet-stream"
            )
            return GeneratedImage(path=existing, prompt=prompt, content_type=media_type)
        references = tuple(path for path in reference_images if path.is_file())
        workflow = deepcopy(self.template)
        image_input = _template_imagegen_input(workflow)
        width, height = _civitai_dimensions(size)
        image_input["prompt"] = prompt
        image_input["width"] = width
        image_input["height"] = height
        image_input["seed"] = _civitai_template_seed(prompt, width=width, height=height)
        identity_reference: Path | None = None
        if self._uses_dynamic_identity_anchor:
            if not references:
                raise ImageGenerationProviderError(
                    provider="civitai_template",
                    kind="invalid_request",
                    detail="identity_reference_required",
                )
            identity_reference = references[0]
        workflow["externalId"] = _civitai_external_id(
            prompt,
            references[:1] if self._uses_dynamic_identity_anchor else (),
            model=f"template:{self.template_path.name}",
            width=width,
            height=height,
        )
        workflow["ephemeral"] = False
        try:
            async with _openai_client(
                timeout=195,
                proxy_url=self.proxy_url,
                transport=self.transport,
            ) as client:
                if identity_reference is not None:
                    image_input["images"] = [
                        await _civitai_upload_reference(
                            client,
                            base_url=self.base_url,
                            api_key=self.api_key,
                            reference=identity_reference,
                        )
                    ]
                return await self._submit_or_reconcile(
                    client,
                    workflow=workflow,
                    output_path=output_path,
                    prompt=prompt,
                )
        except ImageGenerationProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ImageGenerationProviderError(
                provider="civitai_template", kind="unknown", detail="request_timeout"
            ) from exc
        except httpx.TransportError as exc:
            raise ImageGenerationProviderError(
                provider="civitai_template", kind="transport", detail=type(exc).__name__
            ) from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ImageGenerationProviderError(
                provider="civitai_template", kind="invalid_response", detail=type(exc).__name__
            ) from exc
    async def _submit_or_reconcile(
        self,
        client: httpx.AsyncClient,
        *,
        workflow: dict[str, object],
        output_path: Path,
        prompt: str,
    ) -> GeneratedImage:
        async with self._submit_lock:
            receipt = _read_civitai_workflow_receipt(output_path)
            workflow_id = str(receipt.get("workflow_id") or "")
            payload: object
            if workflow_id:
                payload = await self._get_workflow(client, workflow_id=workflow_id, receipt=receipt)
            else:
                await _assert_civitai_airs_schedulable(
                    client,
                    base_url=self.base_url,
                    api_key=self.api_key,
                    airs=_template_lora_airs(self.template),
                )
                response = await client.post(
                    f"{self.base_url}/workflows",
                    params={"wait": self._SUBMISSION_WAIT_SECONDS},
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=workflow,
                    timeout=self._REQUEST_TIMEOUT_SECONDS,
                )
                if response.is_error:
                    raise _civitai_provider_error(response)
                payload = response.json()
                workflow_id = str(payload.get("id") or "") if isinstance(payload, dict) else ""
                if not workflow_id:
                    raise ValueError("missing workflow id")
                yellow_buzz, currency = _civitai_debit_buzz(payload)
                _write_civitai_workflow_receipt(
                    output_path,
                    workflow_id=workflow_id,
                    payload=payload,
                    template_name=self.template_path.name,
                    yellow_buzz=yellow_buzz,
                    buzz_currency=currency,
                    billed=True,
                )
                if yellow_buzz:
                    _record_civitai_buzz_usage(
                        yellow_buzz=yellow_buzz,
                        workflow_id=workflow_id,
                        has_output=False,
                        spend_store=self.spend_store,
                    )
                if _civitai_workflow_pending(payload) and not _civitai_ready_image_url(payload):
                    payload = await self._get_workflow(
                        client,
                        workflow_id=workflow_id,
                        receipt=_read_civitai_workflow_receipt(output_path),
                        force=True,
                    )
        return await self._materialize_or_pending(
            client,
            payload=payload,
            output_path=output_path,
            prompt=prompt,
            workflow_id=workflow_id,
        )
    async def _get_workflow(
        self,
        client: httpx.AsyncClient,
        *,
        workflow_id: str,
        receipt: dict[str, object],
        force: bool = False,
    ) -> object:
        if (
            not force
            and _civitai_receipt_polled_recently(
                receipt, min_interval_seconds=self._RECONCILE_MIN_INTERVAL_SECONDS
            )
            and not _civitai_receipt_abandoned(receipt, abandon_after=self._ABANDON_AFTER)
        ):
            return {
                "id": workflow_id,
                "status": receipt.get("status") or "preparing",
                "cost": {"total": receipt.get("yellow_buzz")},
            }
        response = await client.get(
            f"{self.base_url}/workflows/{workflow_id}",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self._REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code == 404:
            raise ImageGenerationProviderError(
                provider="civitai_template",
                kind="unknown",
                status_code=404,
                detail=(
                    f"billed_no_output:{workflow_id}"
                    if receipt.get("billed") or receipt.get("yellow_buzz")
                    else f"workflow_missing:{workflow_id}"
                ),
            )
        if response.is_error:
            raise _civitai_provider_error(response)
        return response.json()
    async def _materialize_or_pending(
        self,
        client: httpx.AsyncClient,
        *,
        payload: object,
        output_path: Path,
        prompt: str,
        workflow_id: str,
    ) -> GeneratedImage:
        yellow_buzz, currency = _civitai_debit_buzz(payload)
        _write_civitai_workflow_receipt(
            output_path,
            workflow_id=workflow_id,
            payload=payload,
            template_name=self.template_path.name,
            yellow_buzz=yellow_buzz,
            buzz_currency=currency,
        )
        image_url = _civitai_ready_image_url(payload)
        if image_url:
            artifact = await client.get(image_url, follow_redirects=True)
            if artifact.is_error:
                raise _civitai_provider_error(artifact)
            generated = _generated_from_bytes(output_path, artifact.content, prompt)
            _write_civitai_workflow_receipt(
                output_path,
                workflow_id=workflow_id,
                payload=payload,
                template_name=self.template_path.name,
                yellow_buzz=yellow_buzz,
                buzz_currency=currency,
                has_output=True,
            )
            if yellow_buzz:
                _record_civitai_buzz_usage(
                    yellow_buzz=yellow_buzz,
                    workflow_id=workflow_id,
                    has_output=True,
                    spend_store=self.spend_store,
                )
            return generated
        receipt = _read_civitai_workflow_receipt(output_path)
        status = str(payload.get("status") or "") if isinstance(payload, dict) else ""
        if status in {"failed", "expired", "canceled", "cancelled"}:
            raise _civitai_terminal_error(payload)
        if _civitai_receipt_abandoned(receipt, abandon_after=self._ABANDON_AFTER):
            _write_civitai_workflow_receipt(
                output_path,
                workflow_id=workflow_id,
                payload=payload,
                template_name=self.template_path.name,
                yellow_buzz=yellow_buzz,
                buzz_currency=currency,
                billed_no_output=True,
            )
            billed_buzz = int(yellow_buzz or receipt.get("yellow_buzz") or 0)
            if billed_buzz:
                _record_civitai_buzz_usage(
                    yellow_buzz=billed_buzz,
                    workflow_id=workflow_id,
                    has_output=False,
                    billed_no_output=True,
                    spend_store=self.spend_store,
                )
            raise ImageGenerationProviderError(
                provider="civitai_template",
                kind="unknown",
                detail=f"billed_no_output:{workflow_id}",
            )
        raise ImageGenerationProviderError(
            provider="civitai_template",
            kind="pending",
            detail=f"workflow_pending:{workflow_id}",
        )
def _load_civitai_imagegen_template(
    path: Path,
    *,
    require_reference_free: bool = False,
) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid Civitai workflow template: {path}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Civitai workflow template must be an object")
    image_input = _template_imagegen_input(raw)
    if image_input.get("prompt") != CivitaiTemplateWorkflowImageGenerator._PROMPT_SLOT:
        raise ValueError("Civitai workflow template must contain the {{render_prompt}} slot")
    images = image_input.get("images")
    reference_free = images is None or images == []
    dynamic_anchor = images == [CivitaiTemplateWorkflowImageGenerator._IDENTITY_SLOT]
    fixed_anchor = (
        isinstance(images, list)
        and len(images) == 1
        and isinstance(images[0], str)
        and bool(images[0].strip())
        and "{{" not in images[0]
    )
    if not reference_free and not dynamic_anchor and not fixed_anchor:
        raise ValueError(
            "Civitai workflow template images must be absent, use one reviewed fixed face anchor, "
            "or use the identity reference slot"
        )
    if require_reference_free and not reference_free:
        raise ValueError("Civitai workflow template must be reference-free for this profile")
    if image_input.get("seed") not in (None, CivitaiTemplateWorkflowImageGenerator._SEED_SLOT):
        raise ValueError("Civitai workflow template seed must use the {{seed}} slot")
    if image_input.get("engine") != "comfy" or image_input.get("ecosystem") != "krea2":
        raise ValueError("Civitai workflow template must be a Comfy Krea2 imageGen recipe")
    if image_input.get("operation") != "createImage" or not image_input.get("model"):
        raise ValueError("Civitai workflow template must declare a Krea2 createImage model")
    if not isinstance(image_input.get("model"), str):
        raise ValueError("Civitai workflow template model must be a string")
    if not isinstance(image_input.get("negativePrompt"), str):
        raise ValueError("Civitai workflow template must pin a negative prompt")
    if not isinstance(image_input.get("loras"), dict) or not image_input["loras"]:
        raise ValueError("Civitai workflow template must pin its LoRA stack")
    if any(
        not isinstance(air, str)
        or not air.startswith("urn:air:krea2:lora:")
        or not isinstance(weight, (int, float))
        or isinstance(weight, bool)
        or not math.isfinite(float(weight))
        or float(weight) <= 0
        for air, weight in image_input["loras"].items()
    ):
        raise ValueError("Civitai workflow template contains an invalid Krea2 LoRA stack")
    if not isinstance(raw.get("allowMatureContent"), bool):
        raise ValueError("Civitai workflow template allowMatureContent must be boolean")
    _template_positive_int(image_input, "width")
    _template_positive_int(image_input, "height")
    _template_positive_int(image_input, "steps")
    _template_positive_int(image_input, "quantity")
    for field in ("cfgScale",):
        value = image_input.get(field)
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or float(value) < 0
        ):
            raise ValueError(f"Civitai workflow template {field} must be a finite non-negative number")
    if not all(isinstance(image_input.get(field), str) and image_input[field] for field in ("sampler", "scheduler")):
        raise ValueError("Civitai workflow template must pin sampler and scheduler")
    return raw
def _template_imagegen_input(workflow: dict[str, object]) -> dict[str, object]:
    steps = workflow.get("steps")
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict):
        raise ValueError("Civitai workflow template must contain exactly one imageGen step")
    step = steps[0]
    if step.get("$type") != "imageGen" or not isinstance(step.get("input"), dict):
        raise ValueError("Civitai workflow template must contain an imageGen input")
    return step["input"]
def _template_positive_int(input_payload: dict[str, object], field: str) -> None:
    value = input_payload.get(field)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"Civitai workflow template {field} must be a positive integer")
def _civitai_template_seed(prompt: str, *, width: int, height: int) -> int:
    digest = sha256(f"{prompt}|{width}x{height}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")
async def _civitai_upload_reference(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    reference: Path,
) -> str:
    presign = await client.get(
        f"{base_url}/blobs/upload",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    if presign.is_error:
        raise _civitai_provider_error(presign)
    try:
        upload_url = str(presign.json().get("uploadUrl") or "")
    except (ValueError, AttributeError) as exc:
        raise ValueError("Civitai blob upload URL missing") from exc
    if not upload_url:
        raise ValueError("Civitai blob upload URL missing")
    mime = mimetypes.guess_type(reference.name)[0] or "application/octet-stream"
    uploaded = await client.post(
        upload_url,
        content=reference.read_bytes(),
        headers={"Content-Type": mime},
    )
    if uploaded.is_error:
        raise _civitai_provider_error(uploaded)
    try:
        payload = uploaded.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("Civitai blob upload response invalid") from exc
    blob_id = str(payload.get("id") or "") if isinstance(payload, dict) else ""
    if not blob_id or not bool(payload.get("available")):
        raise ValueError("Civitai blob upload unavailable")
    return blob_id
def _civitai_dimensions(size: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in size.lower().split("x", maxsplit=1))
    except (AttributeError, TypeError, ValueError):
        return (1024, 1536)
    return (min(2048, max(64, width)), min(2048, max(64, height)))
def _civitai_data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
def _civitai_external_id(
    prompt: str,
    references: tuple[Path, ...],
    *,
    model: str,
    width: int,
    height: int,
) -> str:
    digest = sha256(prompt.encode("utf-8"))
    digest.update(model.encode("utf-8"))
    digest.update(f"{width}x{height}".encode("ascii"))
    if references:
        digest.update(references[0].read_bytes())
    return "media-" + digest.hexdigest()[:40]
def _civitai_negative_prompt() -> str:
    return (
        "text, watermark, logo, public figure, malformed hands, extra fingers, extra limbs, "
        "impossible mirror geometry, visible genitals, explicit sexual activity, transparent clothing, "
        "coercion, fetishized body-part crop"
    )
def _civitai_workflow_pending(payload: object) -> bool:
    return isinstance(payload, dict) and str(payload.get("status") or "") in {
        "unassigned",
        "preparing",
        "scheduled",
        "processing",
    }
def _template_lora_airs(template: dict[str, object]) -> tuple[str, ...]:
    loras = _template_imagegen_input(template).get("loras")
    if not isinstance(loras, dict):
        return ()
    return tuple(str(air) for air in loras if isinstance(air, str) and air)
def _civitai_resources_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    if root.endswith("/consumer"):
        return root[: -len("consumer")] + "resources"
    return root.rsplit("/", 1)[0] + "/resources"
async def _assert_civitai_airs_schedulable(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    airs: tuple[str, ...],
) -> None:
    missing: list[str] = []
    root = _civitai_resources_root(base_url)
    for air in airs:
        response = await client.get(
            f"{root}/{air}",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if response.status_code == 404:
            missing.append(air)
            continue
        if response.is_error:
            raise ImageGenerationProviderError(
                provider="civitai_template",
                kind="transient",
                status_code=response.status_code,
                detail=f"resource_lookup_http_{response.status_code}",
            )
    if missing:
        labels = ",".join(air.rsplit(":", 1)[-1] for air in missing)
        raise ImageGenerationProviderError(
            provider="civitai_template",
            kind="invalid_request",
            status_code=404,
            detail=f"lora_not_schedulable:{labels}",
        )
def _civitai_receipt_path(output_path: Path) -> Path:
    return output_path.with_suffix(output_path.suffix + ".civitai.json")
def _read_civitai_workflow_receipt(output_path: Path) -> dict[str, object]:
    path = _civitai_receipt_path(output_path)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}
def _civitai_parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
def _civitai_receipt_abandoned(
    receipt: dict[str, object], *, abandon_after: timedelta
) -> bool:
    submitted = _civitai_parse_time(receipt.get("submitted_at"))
    if submitted is None:
        return False
    return datetime.now(timezone.utc) - submitted >= abandon_after
def _civitai_receipt_polled_recently(
    receipt: dict[str, object], *, min_interval_seconds: int
) -> bool:
    polled = _civitai_parse_time(receipt.get("last_polled_at"))
    if polled is None:
        return False
    return (datetime.now(timezone.utc) - polled).total_seconds() < min_interval_seconds
def _civitai_debit_buzz(payload: object) -> tuple[int | None, str | None]:
    if not isinstance(payload, dict):
        return None, None
    transactions = payload.get("transactions")
    if isinstance(transactions, dict):
        items = transactions.get("list")
        if isinstance(items, list):
            total = 0
            currency: str | None = None
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "debit":
                    continue
                amount = item.get("amount")
                if isinstance(amount, int) and not isinstance(amount, bool) and amount > 0:
                    total += amount
                    account = item.get("accountType")
                    if isinstance(account, str) and account:
                        currency = account
            if total:
                return total, currency or "yellow"
    cost = payload.get("cost")
    if isinstance(cost, dict):
        total = cost.get("total")
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:
            return total, "yellow"
    return None, None
def _civitai_preparing_resource(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    steps = payload.get("steps")
    step = steps[0] if isinstance(steps, list) and steps and isinstance(steps[0], dict) else {}
    preparation = step.get("preparation") if isinstance(step, dict) else None
    if not isinstance(preparation, dict):
        preparation = payload.get("preparation") if isinstance(payload.get("preparation"), dict) else None
    if not isinstance(preparation, dict):
        return None
    resource = preparation.get("resource")
    return resource if isinstance(resource, str) and resource else None
def _write_civitai_workflow_receipt(
    output_path: Path,
    *,
    workflow_id: str,
    payload: object,
    template_name: str,
    yellow_buzz: int | None = None,
    buzz_currency: str | None = None,
    billed: bool | None = None,
    has_output: bool | None = None,
    billed_no_output: bool | None = None,
) -> None:
    previous = _read_civitai_workflow_receipt(output_path)
    now = datetime.now(timezone.utc).isoformat()
    status = str(previous.get("status") or "unknown")
    if isinstance(payload, dict):
        raw_status = payload.get("status")
        if isinstance(raw_status, str) and raw_status:
            status = raw_status
    submitted_at = previous.get("submitted_at")
    if not isinstance(submitted_at, str) or not submitted_at:
        submitted_at = now
    abandon_after = previous.get("abandon_after")
    if not isinstance(abandon_after, str) or not abandon_after:
        abandon_after = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
    stored_buzz = previous.get("yellow_buzz")
    if yellow_buzz is None and isinstance(stored_buzz, int):
        yellow_buzz = stored_buzz
    stored_currency = previous.get("buzz_currency")
    if not buzz_currency and isinstance(stored_currency, str):
        buzz_currency = stored_currency
    receipt = {
        "provider": "civitai_template",
        "workflow_id": workflow_id or previous.get("workflow_id"),
        "status": status,
        "template": template_name,
        "submitted_at": submitted_at,
        "last_polled_at": now,
        "abandon_after": abandon_after,
        "yellow_buzz": yellow_buzz,
        "buzz_currency": buzz_currency,
        "billed": True if billed else bool(previous.get("billed") or yellow_buzz),
        "has_output": True if has_output else bool(previous.get("has_output")),
        "billed_no_output": True if billed_no_output else bool(previous.get("billed_no_output")),
        "preparing_resource": _civitai_preparing_resource(payload),
        "ephemeral": False,
    }
    _civitai_receipt_path(output_path).write_text(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
def _record_civitai_buzz_usage(
    *,
    yellow_buzz: int,
    workflow_id: str,
    has_output: bool,
    spend_store: object | None,
    billed_no_output: bool = False,
) -> None:
    if yellow_buzz <= 0:
        return
    status = "billed_no_output" if billed_no_output else ("succeeded" if has_output else "billed")
    note = (
        f"civitai:yellow_buzz={yellow_buzz}:workflow={workflow_id}"
        f":has_output={int(has_output)}:billed_no_output={int(billed_no_output)}"
    )
    store = _image_spend_store(spend_store)
    if store is not None and hasattr(store, "record_usage"):
        try:
            store.record_usage("civitai_buzz", 0.0, note=note)
        except Exception:
            _LOG.exception("civitai buzz usage_events record failed")
    db_path = getattr(store, "path", None) if store is not None else None
    if db_path is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        raw = os.environ.get("DATABASE_PATH", "").strip()
        db_path = raw or None
    if not db_path:
        return
    try:
        from companion_daemon.llm import ModelCallUsage
        from companion_daemon.world_v2.model_usage_budget import WorldV2UsageStore
        WorldV2UsageStore(path=str(db_path)).record(
            ModelCallUsage(
                purpose="image_generation",
                model="civitai-krea2-template",
                status=status,
                latency_ms=0,
                prompt_tokens=0,
                completion_tokens=0,
                cache_hit_tokens=0,
                cache_miss_tokens=0,
                total_tokens=0,
                provider="civitai",
                error=note,
            )
        )
    except Exception:
        _LOG.exception("civitai buzz world-v2 usage record failed")
def _civitai_image_url(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps or not isinstance(steps[0], dict):
        return ""
    output = steps[0].get("output")
    images = output.get("images") if isinstance(output, dict) else None
    if not isinstance(images, list) or not images or not isinstance(images[0], dict):
        return ""
    url = images[0].get("url")
    return str(url) if isinstance(url, str) and url else ""
def _civitai_ready_image_url(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps or not isinstance(steps[0], dict):
        return ""
    output = steps[0].get("output")
    images = output.get("images") if isinstance(output, dict) else None
    if not isinstance(images, list) or not images or not isinstance(images[0], dict):
        return ""
    image = images[0]
    if image.get("available") is False:
        return ""
    url = image.get("url")
    return str(url) if isinstance(url, str) and url else ""
def _civitai_terminal_error(payload: object) -> ImageGenerationProviderError:
    detail = "workflow_failed"
    if isinstance(payload, dict):
        steps = payload.get("steps")
        if isinstance(steps, list) and steps and isinstance(steps[0], dict):
            output = steps[0].get("output")
            errors = output.get("errors") if isinstance(output, dict) else None
            if isinstance(errors, list) and errors:
                detail = str(errors[0])[:240]
    kind = "policy" if any(word in detail.lower() for word in ("policy", "safety", "mature")) else "invalid_request"
    return ImageGenerationProviderError(provider="civitai_image", kind=kind, detail=detail)
def _civitai_provider_error(response: httpx.Response) -> ImageGenerationProviderError:
    detail = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = str(payload.get("title") or payload.get("detail") or payload.get("message") or "")
    except (ValueError, json.JSONDecodeError):
        pass
    raw_text = response.text.lower()
    if "insufficientbuzz" in raw_text or "insufficient buzz" in raw_text:
        detail = "insufficient_buzz"
    elif not detail:
        detail = f"http_{response.status_code}"
    normalized = detail.lower()
    if detail == "insufficient_buzz":
        kind = "quota"
    elif response.status_code in {408, 409, 429} or response.status_code >= 500:
        kind = "transient"
    elif any(word in normalized for word in ("policy", "safety", "mature", "content")):
        kind = "policy"
    else:
        kind = "invalid_request"
    return ImageGenerationProviderError(
        provider="civitai_image", kind=kind, status_code=response.status_code, detail=detail
    )
def _openai_client(
    *,
    timeout: float,
    proxy_url: str | None,
    transport: httpx.AsyncBaseTransport | None,
) -> httpx.AsyncClient:
    options: dict[str, Any] = {"timeout": timeout, "trust_env": False}
    if proxy_url:
        options["proxy"] = proxy_url
    if transport is not None:
        options["transport"] = transport
    return httpx.AsyncClient(**options)
def visual_reference_paths(
    visual_identity_path: Path | None,
    *,
    profile: str = "everyday_selfie",
    relationship_tier: str | None = None,
    scene_hint: str = "",
    max_references: int = 2,
) -> tuple[Path, ...]:
    if visual_identity_path is None or not visual_identity_path.is_file():
        return ()
    identity = load_visual_identity(str(visual_identity_path))
    assets = (
        identity.relationship_reference_assets(relationship_tier)
        if relationship_tier
        else identity.reference_assets(profile)
    )
    available = tuple(path for asset in assets if (path := Path(asset)).is_file())
    if not available or max_references <= 0:
        return ()
    anchor = available[0]
    if max_references == 1 or len(available) == 1:
        return (anchor,)
    seed = f"{profile}|{relationship_tier or ''}|{scene_hint}".encode("utf-8")
    variant = available[1:][int.from_bytes(sha256(seed).digest()[:4], "big") % (len(available) - 1)]
    return (anchor, variant)
