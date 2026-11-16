from functools import lru_cache
import subprocess
import sys
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_CIVITAI_KREA2_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[2] / "configs" / "civitai-krea2-celia-realism-template.json"
)


def _macos_launchctl_env(name: str) -> str | None:
    """Read a GUI-session variable when the daemon was launched from macOS.

    Desktop applications inherit LaunchServices rather than the interactive
    shell environment.  This fallback makes a user-owned ``ARK_API_KEY``
    available to a local daemon without logging or persisting its value.
    A normal process environment value still wins through Pydantic's alias.
    """

    if sys.platform != "darwin":
        return None
    try:
        result = subprocess.run(
            ["launchctl", "getenv", name],
            capture_output=True,
            check=False,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    deepseek_api_key: str | None = Field(default=None, alias="DEEPSEEK_API_KEY")
    # Clones, scripts and companion-sim must use this key instead of the live
    # recharge balance.  Non-production ledger paths refuse DEEPSEEK_API_KEY when
    # this is unset (see spend_account.resolve_deepseek_api_key).
    deepseek_debug_api_key: str | None = Field(default=None, alias="DEEPSEEK_DEBUG_API_KEY")
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    world_v2_character_provider: Literal["deepseek", "qwen"] = Field(
        default="deepseek",
        alias="WORLD_V2_CHARACTER_PROVIDER",
    )
    world_v2_character_model: str = Field(
        default="qwen3.6-plus-2026-04-02",
        alias="WORLD_V2_CHARACTER_MODEL",
    )
    world_v2_character_temperature: float = Field(
        default=1.3,
        ge=0.0,
        le=2.0,
        alias="WORLD_V2_CHARACTER_TEMPERATURE",
    )
    world_v2_background_provider: Literal['deepseek', 'anthropic_subscription', 'glm'] = Field(
        default='deepseek', alias='WORLD_V2_BACKGROUND_PROVIDER'
    )
    world_v2_background_base_url: str = Field(
        default='http://localhost:8788', alias='WORLD_V2_BACKGROUND_BASE_URL'
    )
    world_v2_background_api_key: str | None = Field(
        default=None, alias='WORLD_V2_BACKGROUND_API_KEY', repr=False
    )
    world_v2_background_model: str = Field(
        default='gemini-3.8-flash-medium', alias='WORLD_V2_BACKGROUND_MODEL'
    )
    world_v2_background_reasoning_effort: Literal['low', 'high', 'max'] = Field(
        default='low', alias='WORLD_V2_BACKGROUND_REASONING_EFFORT'
    )
    world_v2_background_timeout_seconds: float = Field(
        default=90, gt=0, le=300, alias='WORLD_V2_BACKGROUND_TIMEOUT_SECONDS'
    )
    world_v2_background_output_tokens: int = Field(
        default=64000, ge=1024, le=65536, alias='WORLD_V2_BACKGROUND_OUTPUT_TOKENS'
    )
    world_v2_background_tool_result_carrier: Literal['native', 'native_or_json_object', 'json_object', 'json_schema'] = Field(
        default='native', alias='WORLD_V2_BACKGROUND_TOOL_RESULT_CARRIER'
    )
    world_v2_background_tokens_5h: int = Field(
        default=150_000_000, gt=0, alias='WORLD_V2_BACKGROUND_TOKENS_5H'
    )
    world_v2_background_tokens_7d: int = Field(
        default=500_000_000, gt=0, alias='WORLD_V2_BACKGROUND_TOKENS_7D'
    )
    # Historical reply/expression/thinking selectors described separate role
    # authors but have no production consumer after the CharacterInterior
    # cutover. Keep them only as rejected inputs so a stale deployment cannot
    # appear configured while silently running a different topology.
    removed_deepseek_reply_model: str | None = Field(
        default=None, alias="DEEPSEEK_REPLY_MODEL", exclude=True, repr=False
    )
    removed_deepseek_expressive_model: str | None = Field(
        default=None, alias="DEEPSEEK_EXPRESSIVE_MODEL", exclude=True, repr=False
    )
    removed_deepseek_expressive_thinking_enabled: bool | None = Field(
        default=None,
        alias="DEEPSEEK_EXPRESSIVE_THINKING_ENABLED",
        exclude=True,
        repr=False,
    )
    removed_deepseek_expressive_reasoning_effort: str | None = Field(
        default=None,
        alias="DEEPSEEK_EXPRESSIVE_REASONING_EFFORT",
        exclude=True,
        repr=False,
    )
    removed_deepseek_thinking_enabled: bool | None = Field(
        default=None, alias="DEEPSEEK_THINKING_ENABLED", exclude=True, repr=False
    )
    removed_deepseek_reasoning_effort: str | None = Field(
        default=None, alias="DEEPSEEK_REASONING_EFFORT", exclude=True, repr=False
    )
    deepseek_character_thinking_model: str = Field(
        default="deepseek-v4-flash", alias="DEEPSEEK_CHARACTER_THINKING_MODEL"
    )
    deepseek_character_thinking_enabled: bool = Field(
        # This is a second compute route for the same CharacterInterior author,
        # never an independent Appraisal/Affect role.
        default=False, alias="DEEPSEEK_CHARACTER_THINKING_ENABLED"
    )
    deepseek_character_thinking_reasoning_effort: str = Field(
        default="high", alias="DEEPSEEK_CHARACTER_THINKING_REASONING_EFFORT"
    )
    world_v2_text_endpoint_base_url: str = Field(
        default="http://127.0.0.1:8188/v1", alias="WORLD_V2_TEXT_ENDPOINT_BASE_URL"
    )
    world_v2_text_endpoint_model: str = Field(
        default="mlx-community/Qwen3-1.7B-4bit", alias="WORLD_V2_TEXT_ENDPOINT_MODEL"
    )
    world_v2_text_endpoint_api_key: str = Field(
        default="local", alias="WORLD_V2_TEXT_ENDPOINT_API_KEY"
    )
    # Removed settings remain declared only so an old environment fails with a
    # precise migration error. They are not aliases and never enter runtime
    # composition, which prevents an old deployment from silently re-enabling
    # the retired semantic-appraisal side path.
    removed_deepseek_deep_appraisal_model: str | None = Field(
        default=None,
        alias="DEEPSEEK_DEEP_APPRAISAL_MODEL",
        exclude=True,
        repr=False,
    )
    removed_deepseek_deep_appraisal_thinking_enabled: bool | None = Field(
        default=None,
        alias="DEEPSEEK_DEEP_APPRAISAL_THINKING_ENABLED",
        exclude=True,
        repr=False,
    )
    removed_deepseek_deep_appraisal_reasoning_effort: str | None = Field(
        default=None,
        alias="DEEPSEEK_DEEP_APPRAISAL_REASONING_EFFORT",
        exclude=True,
        repr=False,
    )
    removed_local_appraisal_enabled: bool | None = Field(
        default=None,
        alias="LOCAL_APPRAISAL_ENABLED",
        exclude=True,
        repr=False,
    )
    removed_local_appraisal_base_url: str | None = Field(
        default=None,
        alias="LOCAL_APPRAISAL_BASE_URL",
        exclude=True,
        repr=False,
    )
    removed_local_appraisal_model: str | None = Field(
        default=None,
        alias="LOCAL_APPRAISAL_MODEL",
        exclude=True,
        repr=False,
    )
    removed_local_appraisal_api_key: str | None = Field(
        default=None,
        alias="LOCAL_APPRAISAL_API_KEY",
        exclude=True,
        repr=False,
    )
    removed_world_v2_advisory_timeout_seconds: float | None = Field(
        default=None,
        alias="WORLD_V2_ADVISORY_TIMEOUT_SECONDS",
        exclude=True,
        repr=False,
    )
    enable_reply_rewrite: bool = Field(default=False, alias="ENABLE_REPLY_REWRITE")
    enable_reply_decision: bool = Field(default=True, alias="ENABLE_REPLY_DECISION")
    qq_adapter: Literal["official", "napcat", "onebot"] = Field(
        default="official", alias="QQ_ADAPTER"
    )
    wechat_adapter: Literal["disabled", "fake"] = Field(
        default="disabled", alias="WECHAT_ADAPTER"
    )
    napcat_api_url: str = Field(
        default="http://127.0.0.1:3000",
        validation_alias=AliasChoices("NAPCAT_API_URL"),
    )
    napcat_access_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("NAPCAT_ACCESS_TOKEN"),
    )
    napcat_allow_group_messages: bool = Field(default=False, alias="NAPCAT_ALLOW_GROUP_MESSAGES")
    napcat_allowed_private_user_ids: str = Field(
        default="",
        alias="NAPCAT_ALLOWED_PRIVATE_USER_IDS",
    )
    napcat_proactive_user_id: str | None = Field(
        default=None,
        alias="NAPCAT_PROACTIVE_USER_ID",
    )
    napcat_accept_unauthenticated_local_events: bool = Field(
        default=True,
        alias="NAPCAT_ACCEPT_UNAUTHENTICATED_LOCAL_EVENTS",
    )
    # The 30-second scheduler pass is normally read-only: it checks recovery,
    # exact Action/retry deadlines and WAL maintenance. Durable ClockAdvanced
    # events are ingress/due driven with the idle heartbeat below as a
    # ten-minute fallback, so visible replies never wait for this interval.
    qq_c2c_scheduler_interval_seconds: float = Field(
        default=30.0,
        alias="QQ_C2C_SCHEDULER_INTERVAL_SECONDS",
        gt=0,
    )
    qq_c2c_idle_heartbeat_seconds: float = Field(
        default=600.0,
        alias="QQ_C2C_IDLE_HEARTBEAT_SECONDS",
        ge=60,
    )
    # This is transport packet coalescing only. Human turn completion is
    # estimated separately by the advisory text endpoint model.
    qq_c2c_transport_coalesce_ms: int = Field(
        default=100,
        alias="QQ_C2C_TRANSPORT_COALESCE_MS",
        ge=100,
        le=500,
    )
    qq_c2c_barge_in_enabled: bool = Field(
        default=True,
        alias="QQ_C2C_BARGE_IN_ENABLED",
    )
    # Provider-local typing gap before each already-authored follow-up beat
    # (world_v2/beat_composition_pacing.py). Presentation physics only: it
    # never changes what she says, how many bubbles, or now/later/silent.
    qq_c2c_followup_composition_pacing_enabled: bool = Field(
        default=True,
        alias="QQ_C2C_FOLLOWUP_COMPOSITION_PACING_ENABLED",
    )
    qq_c2c_barge_in_probe_ms: int = Field(
        default=240,
        alias="QQ_C2C_BARGE_IN_PROBE_MS",
        ge=100,
        le=1_000,
    )
    world_v2_text_endpoint_enabled: bool = Field(
        # Requires the explicitly enabled local inference deployment below;
        # production opts in via environment rather than silently claiming an
        # endpoint model exists when only fixed fallback pacing is available.
        default=False,
        alias="WORLD_V2_TEXT_ENDPOINT_ENABLED",
    )
    world_v2_text_endpoint_timeout_seconds: float = Field(
        default=2.0,
        alias="WORLD_V2_TEXT_ENDPOINT_TIMEOUT_SECONDS",
        ge=0.01,
        le=3.0,
    )
    # Interactive reply timing posture.  These are the cancellation ceilings of
    # one user-visible turn, not a target: the compact fast lane answers in
    # ~1.5-2.0 s (measured p50 2.08 s end-to-end on 8 real turns, 2026-09-12),
    # so the ceiling only decides when the host gives up and defers, and when a
    # speculative second candidate is started.  They are environment-tunable so
    # a 3 s deployment can tighten the posture without a code change.
    world_v2_interactive_turn_budget_seconds: float = Field(
        default=12.0,
        gt=0,
        allow_inf_nan=False,
        alias="WORLD_V2_INTERACTIVE_TURN_BUDGET_SECONDS",
    )
    world_v2_interactive_hedge_after_seconds: float = Field(
        default=6.5,
        gt=0,
        allow_inf_nan=False,
        alias="WORLD_V2_INTERACTIVE_HEDGE_AFTER_SECONDS",
        description=(
            "Seconds after turn start when a slow primary may be hedged. Must "
            "stay below the turn budget minus the acceptance/dispatch reserve."
        ),
    )
    # A speculative second candidate is a second *physical* author invocation
    # of the same pinned ModelInput: the first validated result wins and the
    # loser is audit evidence only.  It buys tail latency with money and
    # provider capacity, so the threshold above never starts a second call on
    # its own; a deployment has to accept both explicitly.
    world_v2_interactive_hedge_enabled: bool = Field(
        default=False,
        alias="WORLD_V2_INTERACTIVE_HEDGE_ENABLED",
        description=(
            "Enable the speculative second candidate on the interactive reply "
            "lane.  Off keeps exactly one physical author call per turn."
        ),
    )

    @model_validator(mode="after")
    def reject_removed_semantic_model_configuration(self) -> "Settings":
        removed = (
            (
                "DEEPSEEK_REPLY_MODEL",
                self.removed_deepseek_reply_model,
                "DEEPSEEK_MODEL",
            ),
            (
                "DEEPSEEK_EXPRESSIVE_MODEL",
                self.removed_deepseek_expressive_model,
                "DEEPSEEK_MODEL",
            ),
            (
                "DEEPSEEK_EXPRESSIVE_THINKING_ENABLED",
                self.removed_deepseek_expressive_thinking_enabled,
                "DEEPSEEK_CHARACTER_THINKING_ENABLED",
            ),
            (
                "DEEPSEEK_EXPRESSIVE_REASONING_EFFORT",
                self.removed_deepseek_expressive_reasoning_effort,
                "DEEPSEEK_CHARACTER_THINKING_REASONING_EFFORT",
            ),
            (
                "DEEPSEEK_THINKING_ENABLED",
                self.removed_deepseek_thinking_enabled,
                "DEEPSEEK_CHARACTER_THINKING_ENABLED",
            ),
            (
                "DEEPSEEK_REASONING_EFFORT",
                self.removed_deepseek_reasoning_effort,
                "DEEPSEEK_CHARACTER_THINKING_REASONING_EFFORT",
            ),
            (
                "DEEPSEEK_DEEP_APPRAISAL_MODEL",
                self.removed_deepseek_deep_appraisal_model,
                "DEEPSEEK_CHARACTER_THINKING_MODEL",
            ),
            (
                "DEEPSEEK_DEEP_APPRAISAL_THINKING_ENABLED",
                self.removed_deepseek_deep_appraisal_thinking_enabled,
                "DEEPSEEK_CHARACTER_THINKING_ENABLED",
            ),
            (
                "DEEPSEEK_DEEP_APPRAISAL_REASONING_EFFORT",
                self.removed_deepseek_deep_appraisal_reasoning_effort,
                "DEEPSEEK_CHARACTER_THINKING_REASONING_EFFORT",
            ),
            (
                "LOCAL_APPRAISAL_ENABLED",
                self.removed_local_appraisal_enabled,
                "WORLD_V2_TEXT_ENDPOINT_ENABLED",
            ),
            (
                "LOCAL_APPRAISAL_BASE_URL",
                self.removed_local_appraisal_base_url,
                "WORLD_V2_TEXT_ENDPOINT_BASE_URL",
            ),
            (
                "LOCAL_APPRAISAL_MODEL",
                self.removed_local_appraisal_model,
                "WORLD_V2_TEXT_ENDPOINT_MODEL",
            ),
            (
                "LOCAL_APPRAISAL_API_KEY",
                self.removed_local_appraisal_api_key,
                "WORLD_V2_TEXT_ENDPOINT_API_KEY",
            ),
            (
                "WORLD_V2_ADVISORY_TIMEOUT_SECONDS",
                self.removed_world_v2_advisory_timeout_seconds,
                "WORLD_V2_TEXT_ENDPOINT_TIMEOUT_SECONDS",
            ),
        )
        for old_name, value, replacement in removed:
            if value is not None:
                raise ValueError(
                    f"removed configuration {old_name}; use {replacement} for its exact role"
                )
        return self

    # Origin of the QQ process that owns the private Dashboard snapshot.  The
    # typed daemon Adapter constrains this to loopback HTTP or HTTPS before it
    # sends the dedicated read-only credential.
    qq_c2c_adapter_url: str = Field(
        default="http://127.0.0.1:8787",
        alias="QQ_C2C_ADAPTER_URL",
    )
    # Least-privilege credential shared only by the daemon and the QQ owning
    # process for the read-only private Dashboard snapshot.
    world_v2_dashboard_operator_token: str | None = Field(
        default=None,
        alias="WORLD_V2_DASHBOARD_OPERATOR_TOKEN",
    )
    world_v2_dashboard_auth_enabled: bool = Field(
        default=True,
        alias="WORLD_V2_DASHBOARD_AUTH_ENABLED",
        description=(
            "Require the operator token session for the local Dashboard page "
            "and its read-only DTO routes.  Disabling it is a loopback-only "
            "convenience: write paths (tick/drain/internal) keep their own "
            "header token gate and are never affected."
        ),
    )
    onebot_api_url: str = Field(
        default="http://127.0.0.1:5700",
        validation_alias=AliasChoices("ONEBOT_API_URL", "SNOWLUMA_API_URL"),
    )
    onebot_access_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ONEBOT_ACCESS_TOKEN", "SNOWLUMA_ACCESS_TOKEN"),
    )
    onebot_proactive_user_id: str | None = Field(
        default=None,
        alias="ONEBOT_PROACTIVE_USER_ID",
    )
    conversation_core: str = Field(default="prompt", alias="CONVERSATION_CORE")
    sillytavern_base_url: str = Field(default="http://127.0.0.1:8000", alias="SILLYTAVERN_BASE_URL")
    database_path: Path = Path("data/companion.sqlite")
    # HTTP World-v2 is a standalone simulator/room authority.  Keeping its
    # ledger separate prevents an old HTTP fixture from poisoning the QQ
    # archive while preserving that archive for provenance and migration.
    world_v2_http_database_path: Path | None = Field(
        default=None, alias="WORLD_V2_HTTP_DATABASE_PATH"
    )
    world_v2_prehistory_package_path: Path | None = Field(
        default=None, alias="WORLD_V2_PREHISTORY_PACKAGE_PATH"
    )
    attachment_cache_path: Path = Field(
        default=Path("data/attachments"), alias="ATTACHMENT_CACHE_PATH"
    )
    # External reality is an independently retained sidecar.  Production is
    # fail-closed until an audited source registry is supplied; possessing a
    # chat credential does not authorize fetching, embedding, model exposure,
    # durable snapshots, or use of user location.
    world_v2_external_perception_mode: Literal["off", "shadow", "live"] = Field(
        default="off",
        alias="WORLD_V2_EXTERNAL_PERCEPTION_MODE",
    )
    world_v2_external_perception_sidecar_path: Path = Field(
        default=Path("data/external-world-perception.sqlite"),
        alias="WORLD_V2_EXTERNAL_PERCEPTION_SIDECAR_PATH",
    )
    world_v2_external_perception_source_registry_path: Path | None = Field(
        default=None,
        alias="WORLD_V2_EXTERNAL_PERCEPTION_SOURCE_REGISTRY_PATH",
    )
    world_v2_external_perception_user_location_enabled: Literal[False] = Field(
        default=False,
        alias="WORLD_V2_EXTERNAL_PERCEPTION_USER_LOCATION_ENABLED",
    )
    world_v2_external_perception_merge_wait_seconds: int = Field(
        default=600,
        ge=30,
        le=14_400,
        alias="WORLD_V2_EXTERNAL_PERCEPTION_MERGE_WAIT_SECONDS",
    )
    world_v2_external_perception_attempt_retention_seconds: int = Field(
        default=604_800,
        ge=3_600,
        le=7_776_000,
        alias="WORLD_V2_EXTERNAL_PERCEPTION_ATTEMPT_RETENTION_SECONDS",
    )
    world_seed_path: Path = Field(default=Path("configs/world_seed.yaml"), alias="WORLD_SEED_PATH")
    character_path: Path = Field(
        default=Path("configs/character.yaml"),
        validation_alias=AliasChoices("CHARACTER_PATH", "character_path"),
    )
    stickers_path: Path = Path("configs/stickers.yaml")
    primary_user_id: str = Field(default="geoff", alias="PRIMARY_USER_ID")
    local_timezone: str = Field(default="Asia/Shanghai", alias="LOCAL_TIMEZONE")
    host: str = "127.0.0.1"
    port: int = 8765
    qq_bot_app_id: str | None = Field(default=None, alias="QQ_BOT_APP_ID")
    qq_bot_secret: str | None = Field(default=None, alias="QQ_BOT_SECRET")
    qq_verify_signatures: bool = Field(default=True, alias="QQ_VERIFY_SIGNATURES")
    qq_message_batch_seconds: float = Field(default=2.5, alias="QQ_MESSAGE_BATCH_SECONDS")
    qq_turn_observation_path: Path | None = Field(
        default=None, alias="QQ_TURN_OBSERVATION_PATH"
    )
    delivery_reconciliation_token: str | None = Field(
        default=None, alias="DELIVERY_RECONCILIATION_TOKEN"
    )
    proactive_interval_seconds: float = Field(default=900, alias="PROACTIVE_INTERVAL_SECONDS")
    proactive_min_cooldown_minutes: int = Field(default=45, alias="PROACTIVE_MIN_COOLDOWN_MINUTES")
    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    openai_base_url: str = Field(default="https://api.openai.com/v1", alias="OPENAI_BASE_URL")
    openai_proxy_url: str | None = Field(default=None, alias="OPENAI_PROXY_URL")
    # Semantic lane for the rebuildable World-v2 Recall Index.  It is opt-in
    # because both automatic attention and character-chosen recall may send
    # source text to the configured embedding endpoint. A general chat
    # credential does not opt into that disclosure. The base/fallback index
    # remains local; the semantic endpoint may itself be a local service.
    world_v2_recall_semantic_enabled: bool = Field(
        default=False,
        alias="WORLD_V2_RECALL_SEMANTIC_ENABLED",
    )
    world_v2_life_outlook_enabled: bool = Field(
        default=False, alias="WORLD_V2_LIFE_OUTLOOK_ENABLED",
        description="Enable the isolated-qualified private rolling world outlook in Life Ecology.",
    )
    world_v2_recall_story_context: bool = Field(
        default=True, alias="WORLD_V2_RECALL_STORY_CONTEXT",
        description="Use bounded scene and episode reading consistently across user and test conversations.",
    )
    world_v2_prehistory_initialization_mode: Literal["direct", "character_select", "archive_only"] = Field(
        default="direct", alias="WORLD_V2_PREHISTORY_INITIALIZATION_MODE",
    )
    world_v2_recall_parent_context: bool = Field(
        default=True,
        alias="WORLD_V2_RECALL_PARENT_CONTEXT",
        description="Complete selected verified prehistory windows within existing reading and receipt budgets.",
    )
    world_v2_recall_situational_resonance: bool = Field(
        default=True,
        alias="WORLD_V2_RECALL_SITUATIONAL_RESONANCE",
        description="Enrich RecallDocument.retrieval_text with source-bound situational/emotional cues and 20-line dialogue episodes.",
    )
    world_v2_recall_embedding_base_url: str | None = Field(
        default=None,
        alias="WORLD_V2_RECALL_EMBEDDING_BASE_URL",
        description=(
            "Optional OpenAI-compatible endpoint for semantic recall only. "
            "When unset, falls back to OPENAI_BASE_URL. Lets recall run on a "
            "local embedding service without moving other OpenAI lanes."
        ),
    )
    world_v2_recall_embedding_model: str = Field(
        default="text-embedding-3-small",
        alias="WORLD_V2_RECALL_EMBEDDING_MODEL",
    )
    world_v2_recall_embedding_dimensions: int = Field(
        default=512,
        ge=1,
        le=4096,
        alias="WORLD_V2_RECALL_EMBEDDING_DIMENSIONS",
    )
    world_v2_recall_embedding_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10.0,
        alias="WORLD_V2_RECALL_EMBEDDING_TIMEOUT_SECONDS",
    )
    world_v2_recall_embedding_failure_cooldown_seconds: float = Field(
        default=120.0,
        ge=0.0,
        le=3600.0,
        alias="WORLD_V2_RECALL_EMBEDDING_FAILURE_COOLDOWN_SECONDS",
    )
    world_v2_recall_embedding_daily_token_budget: int = Field(
        default=250_000,
        ge=1,
        alias="WORLD_V2_RECALL_EMBEDDING_DAILY_TOKEN_BUDGET",
    )
    world_v2_recall_embedding_monthly_token_budget: int = Field(
        default=2_000_000,
        ge=1,
        alias="WORLD_V2_RECALL_EMBEDDING_MONTHLY_TOKEN_BUDGET",
    )
    world_v2_recall_embedding_daily_budget_cny: float = Field(
        default=0.10,
        gt=0,
        alias="WORLD_V2_RECALL_EMBEDDING_DAILY_BUDGET_CNY",
    )
    world_v2_recall_embedding_monthly_budget_cny: float = Field(
        default=1.0,
        gt=0,
        alias="WORLD_V2_RECALL_EMBEDDING_MONTHLY_BUDGET_CNY",
    )
    world_v2_recall_embedding_usd_per_million_tokens: float = Field(
        default=0.02,
        gt=0,
        alias="WORLD_V2_RECALL_EMBEDDING_USD_PER_MILLION_TOKENS",
    )
    openrouter_api_key: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("OPENROUTER_API_KEY"),
        alias="OPENROUTER_API_KEY",
    )
    qwen_api_key: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("QWEN_API_KEY"),
        alias="QWEN_API_KEY",
    )
    qwen_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="QWEN_BASE_URL",
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )
    hermes_private_prompt_enabled: bool = Field(
        default=True, alias="HERMES_PRIVATE_PROMPT_ENABLED"
    )
    hermes_private_prompt_model: str = Field(
        default="nousresearch/hermes-4-405b", alias="HERMES_PRIVATE_PROMPT_MODEL"
    )
    world_v2_source_review_redundancy_enabled: bool = Field(
        default=False,
        alias="WORLD_V2_SOURCE_REVIEW_REDUNDANCY_ENABLED",
        description=(
            "Legacy compatibility input. It cannot install GPT/Qwen redundancy "
            "on visible chat; Life owns its independent review topology separately."
        ),
    )
    world_v2_ordinary_text_review_mode: Literal["blocking", "sampled"] = Field(
        default="blocking", alias="WORLD_V2_ORDINARY_TEXT_REVIEW_MODE",
        description="Explicit ordinary inbound text policy; sampled records provenance without a synchronous semantic verdict. Other actions retain review.",
    )
    world_v2_text_review_sample_every: int = Field(default=10, ge=1, le=1000, alias="WORLD_V2_TEXT_REVIEW_SAMPLE_EVERY")
    world_v2_native_slim_core: bool = Field(
        default=False, alias="WORLD_V2_NATIVE_SLIM_CORE",
        description="Opt-in typed required semantic fields with compact optional capabilities; requires the slim author transport.",
    )
    world_v2_inbound_context_window_enabled: bool = Field(
        default=False, alias="WORLD_V2_INBOUND_CONTEXT_WINDOW_ENABLED",
        description="Bound older own utterances, older appraisal rows and affect proof refs in the inbound provider view.",
    )
    world_v2_visible_expression_profile: Literal["compact", "whole_v3_review_v6", "whole_v3_review_v7", "whole_v3_review_v8", "experimental_independent_v21", "experimental_independent_v22", "experimental_independent_v23", "grounded_review_v24", "grounded_review_v25"] = Field(
        default="compact",
        alias="WORLD_V2_VISIBLE_EXPRESSION_PROFILE",
        description=(
            "Explicit QQ expression composition. whole_v3_review_v6/v7/v8 installs the "
            "whole author v3 and full source reviewer v6 with metered, owned providers; "
            "experimental_independent_v21/v22/v23 installs the corresponding independently "
            "metered readers/source route. grounded_review_v24 installs the historical one-call "
            "grounded review; grounded_review_v25 keeps its receipt history and removes direct "
            "personal-action authority from lifecycle-only fields. Reviewed profiles require "
            "expression episode mode off. Selection is not release qualification."
        ),
    )
    world_v2_visible_source_review_model: str = Field(
        default="deepseek-v4-pro", min_length=1,
        alias="WORLD_V2_VISIBLE_SOURCE_REVIEW_MODEL",
        description="Separate visible-source reviewer model for reviewed profiles; never changes the character author route.",
    )
    world_v2_life_candidate_review_enabled: bool = Field(
        default=False, alias="WORLD_V2_LIFE_CANDIDATE_REVIEW_ENABLED",
        description="Explicit experimental whole Character Life candidate gate; not World Author self-review or release qualification.",
    )
    world_v2_life_candidate_review_model: str = Field(
        default="deepseek-v4-flash", min_length=1,
        alias="WORLD_V2_LIFE_CANDIDATE_REVIEW_MODEL",
        description="Independent metered Character Life candidate reviewer; does not change the character or World Author route.",
    )
    world_v2_chat_source_review_enabled: bool = Field(
        default=True,
        alias="WORLD_V2_CHAT_SOURCE_REVIEW_ENABLED",
        description=(
            "Install the compact DeepSeek Flash source guard for visible CharacterInterior "
            "chat candidates. False is retained only for provider-free fixtures; a "
            "provider-backed production composition fails startup rather than selecting "
            "author-only or the retired independent full-review lane."
        ),
    )
    world_v2_selective_source_review_enabled: bool = Field(
        default=True,
        alias="WORLD_V2_SELECTIVE_SOURCE_REVIEW_ENABLED",
        description=(
            "Required production topology for visible chat: a separate DeepSeek Flash runtime "
            "implements the compact visible-source guard. It is the same semantic checkpoint "
            "as the Character author and is reported as correlated, not independent. False is "
            "retained only as a fail-closed legacy configuration value and cannot select the "
            "retired GPT/Qwen chat review route."
        ),
    )
    world_v2_selective_source_review_model: str = Field(
        default="deepseek-v4-flash",
        alias="WORLD_V2_SELECTIVE_SOURCE_REVIEW_MODEL",
        description=(
            "Exact DeepSeek Flash checkpoint audited for visible-beat-source-verdict.1. "
            "Production rejects a value different from DEEPSEEK_MODEL."
        ),
    )
    # Life Ecology source closure is a hard dependency of life_development
    # (fail-closed when the reviewer is absent), using its own isolated runtime
    # from the visible chat source boundary. Default on for the event machine.
    world_v2_life_source_review_enabled: bool = Field(
        default=True,
        alias="WORLD_V2_LIFE_SOURCE_REVIEW_ENABLED",
    )
    # Normally the Life reviewer must be a provider the World Author cannot be,
    # so a draft is never audited by its own author.  Enabling this trades that
    # boundary for cost and for keeping the event machine running at all; it is
    # off by default and reported through life_source_authority_health.
    world_v2_life_self_review_allowed: bool = Field(
        default=False,
        alias="WORLD_V2_LIFE_SELF_REVIEW_ALLOWED",
    )
    # 2026-10-21 operator decision: Life Development keeps its review lifecycle
    # (audit records, hashes, replay) but no longer asks a model to judge prose.
    # "structural" installs the provider-free reviewer in
    # life_structural_review.py; "model" restores the semantic reviewer
    # topology above (independent / self-review) for comparison runs.
    world_v2_life_review_mode: Literal["structural", "model"] = Field(
        default="structural",
        alias="WORLD_V2_LIFE_REVIEW_MODE",
    )
    world_v2_source_review_base_url: str | None = Field(
        default=None,
        alias="WORLD_V2_SOURCE_REVIEW_BASE_URL",
        description=(
            "Optional OpenAI-compatible endpoint for the independent Life-only "
            "source reviewer. Visible chat never consumes this route."
        ),
    )
    world_v2_source_review_local_model: str | None = Field(
        default=None,
        alias="WORLD_V2_SOURCE_REVIEW_LOCAL_MODEL",
        description=(
            "Life-only reviewer model used when WORLD_V2_SOURCE_REVIEW_BASE_URL is set."
        ),
    )
    world_v2_source_inventory_base_url: str | None = Field(
        default=None,
        alias="WORLD_V2_SOURCE_INVENTORY_BASE_URL",
        description=(
            "Retired visible-chat Inventory compatibility setting. Production "
            "semantic composition rejects Inventory injection."
        ),
    )
    world_v2_source_inventory_local_model: str | None = Field(
        default=None,
        alias="WORLD_V2_SOURCE_INVENTORY_LOCAL_MODEL",
        description="Retired Inventory compatibility model; not a production chat route.",
    )
    world_v2_source_inventory_enabled: bool = Field(
        # Retained only for configuration/replay compatibility. Production
        # semantic chat rejects Inventory and uses the compact exhaustive guard.
        default=True,
        alias="WORLD_V2_SOURCE_INVENTORY_ENABLED",
    )
    world_v2_source_inventory_timeout_seconds: float = Field(
        # Compatibility ceiling for the primary Inventory probe. Production
        # clamps it to three seconds and reserves eight seconds for the
        # independently qualified direct fallback, all inside the existing
        # 22-second Inventory boundary.
        default=10.0,
        ge=0.1,
        le=10.0,
        alias="WORLD_V2_SOURCE_INVENTORY_TIMEOUT_SECONDS",
    )
    world_v2_source_review_hedge_after_seconds: float = Field(
        # Historical setting name retained for deployment compatibility. It is
        # now the primary review attempt timeout; the reserve reviewer is not
        # started until that call has failed or been cancelled at this bound.
        # Six seconds remains inside the fixed 21.5-second authority window,
        # while covering the observed 4.0-5.1-second qualified Qwen RTT. A
        # dead primary still leaves a bounded reserve lane; this changes lane
        # allocation, not the enclosing caller deadline.
        default=6.0,
        ge=0.1,
        le=15.0,
        alias="WORLD_V2_SOURCE_REVIEW_HEDGE_AFTER_SECONDS",
    )
    world_v2_source_review_deadline_seconds: float = Field(
        # Compatibility-preserving requested ceiling. The expression
        # composition clamps it below its 22-second caller bound, retaining a
        # short reserve in which the authority can publish its own terminal
        # exhaustion instead of being cancelled and retried by the caller.
        default=30.0,
        ge=1.0,
        le=30.0,
        alias="WORLD_V2_SOURCE_REVIEW_DEADLINE_SECONDS",
    )
    # ``stream`` is the production fast-reply interface: one role-author
    # request is incrementally split into source-reviewed semantic units.
    # ``off`` retains the complete-response interface for a future explicit
    # delayed-attention capability (for example, the character was occupied
    # and did not answer immediately). It is not selected by production now.
    # The historical two-author ``on`` vocabulary remains only in immutable
    # event replay/codecs. It has no Settings or production-composition entry
    # because its provisional author can disagree with the full one.
    world_v2_expression_episode_mode: Literal["off", "shadow", "stream"] = Field(
        default="stream", alias="WORLD_V2_EXPRESSION_EPISODE_MODE"
    )
    world_v2_recorded_cadence_mode: Literal["off", "shadow", "on"] = Field(
        default="shadow", alias="WORLD_V2_RECORDED_CADENCE_MODE"
    )
    multimodal_provider: str = Field(default="auto", alias="MULTIMODAL_PROVIDER")
    vision_model: str = Field(default="qwen3-vl-flash", alias="VISION_MODEL")
    # World v2 QQ perception lane: the deployment's restrained analysis cap.
    # The value is both the perception budget account limit (frozen ledger
    # semantics: one full-limit reservation serializes in-flight analyses)
    # and the decision adapter's durable per-local-day dispatch ceiling.
    # ``0`` disables the lane; enabling additionally requires QWEN_API_KEY
    # and one run of scripts/provision_world_v2_perception_authority.py.
    # Once a world is bootstrapped, changing this value requires a matching
    # ledger budget account, so treat it as a deployment constant.
    world_v2_perception_budget_limit: int = Field(
        default=12, alias="PERCEPTION_BUDGET_LIMIT", ge=0
    )
    transcription_model: str = Field(default="gpt-4o-mini-transcribe", alias="TRANSCRIPTION_MODEL")
    voice_enabled: bool = Field(default=True, alias="VOICE_ENABLED")
    voice_tts_model: str = Field(default="cosyvoice-v3-plus", alias="VOICE_TTS_MODEL")
    voice_tts_voice: str = Field(
        default="longanhuan",
        alias="VOICE_TTS_VOICE",
    )
    doubao_speech_api_key: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("DOUBAO_SPEECH_API_KEY"),
        validation_alias=AliasChoices("DOUBAO_SPEECH_API_KEY", "VOLC_SPEECH_API_KEY"),
    )
    doubao_speech_app_id: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("DOUBAO_SPEECH_APP_ID"),
        validation_alias=AliasChoices("DOUBAO_SPEECH_APP_ID", "VOLC_SPEECH_APP_ID"),
    )
    doubao_speech_resource_id: str = Field(
        default="volc.seedicl.default",
        alias="DOUBAO_SPEECH_RESOURCE_ID",
    )
    doubao_speech_voice: str = Field(
        default="S_jvguO05k2",
        alias="DOUBAO_SPEECH_VOICE",
    )
    voice_phone_mic_realism: bool = Field(default=True, alias="VOICE_PHONE_MIC_REALISM")
    voice_asr_model: str = Field(default="qwen3-omni-flash", alias="VOICE_ASR_MODEL")
    image_model: str = Field(default="gpt-image-2", alias="IMAGE_MODEL")
    ark_api_key: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("ARK_API_KEY"),
        validation_alias=AliasChoices("ARK_API_KEY", "VOLCENGINE_ARK_API_KEY"),
    )
    ark_base_url: str = Field(
        default="https://ark.cn-beijing.volces.com/api/v3", alias="ARK_BASE_URL"
    )
    ark_image_model: str = Field(
        default="doubao-seedream-4-0-250828", alias="ARK_IMAGE_MODEL"
    )
    ark_image_size: str = Field(default="2K", alias="ARK_IMAGE_SIZE")
    civitai_api_key: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("CIVITAI_API_KEY"),
        alias="CIVITAI_API_KEY",
    )
    civitai_base_url: str = Field(
        default="https://orchestration.civitai.com/v2/consumer",
        alias="CIVITAI_BASE_URL",
    )
    civitai_proxy_url: str | None = Field(
        default_factory=lambda: _macos_launchctl_env("CIVITAI_PROXY_URL"),
        alias="CIVITAI_PROXY_URL",
    )
    civitai_suggestive_image_model: str | None = Field(
        default=None,
        alias="CIVITAI_SUGGESTIVE_IMAGE_MODEL",
    )
    # Generic Civitai imageGen profile used by Krea2 LoRAs.  The raw
    # safetensors file stays local/account-scoped; only resolved AIR resource
    # identifiers are accepted by the cloud renderer.  Defaults on so the
    # adult P3 route can install; composition still requires CIVITAI_API_KEY
    # and the reviewed template, never falls back to OpenAI, and leaves the
    # ordinary life lane running if this route stays fail-closed.
    civitai_krea2_enabled: bool = Field(default=True, alias="CIVITAI_KREA2_ENABLED")
    civitai_krea2_template_path: Path | None = Field(
        default=DEFAULT_CIVITAI_KREA2_TEMPLATE_PATH,
        alias="CIVITAI_KREA2_TEMPLATE_PATH",
    )
    civitai_krea2_model: str = Field(default="turbo", alias="CIVITAI_KREA2_MODEL")
    civitai_krea2_capability_lora: str | None = Field(
        default=None, alias="CIVITAI_KREA2_CAPABILITY_LORA"
    )
    civitai_krea2_identity_lora: str | None = Field(
        default=None, alias="CIVITAI_KREA2_IDENTITY_LORA"
    )
    civitai_krea2_realism_lora: str | None = Field(
        default=None, alias="CIVITAI_KREA2_REALISM_LORA"
    )
    civitai_krea2_capability_weight: float = Field(
        default=1.0, alias="CIVITAI_KREA2_CAPABILITY_WEIGHT"
    )
    civitai_krea2_identity_weight: float = Field(
        default=1.0, alias="CIVITAI_KREA2_IDENTITY_WEIGHT"
    )
    civitai_krea2_realism_weight: float = Field(
        default=0.1, alias="CIVITAI_KREA2_REALISM_WEIGHT"
    )
    image_backend: Literal["auto", "openai", "comfyui", "ark"] = Field(
        default="auto", alias="IMAGE_BACKEND"
    )
    comfyui_base_url: str = Field(default="http://127.0.0.1:8188", alias="COMFYUI_BASE_URL")
    comfyui_workflow_path: Path | None = Field(default=None, alias="COMFYUI_WORKFLOW_PATH")
    comfyui_lora_path: str | None = Field(default=None, alias="COMFYUI_LORA_PATH")
    image_quality_gate_enabled: bool = Field(default=True, alias="IMAGE_QUALITY_GATE_ENABLED")
    visual_identity_path: Path = Field(
        default=Path("configs/visual_identity.yaml"),
        alias="VISUAL_IDENTITY_PATH",
    )
    world_v2_monthly_cost_target_cny: float = Field(
        default=100.0, gt=0, allow_inf_nan=False, alias="WORLD_V2_MONTHLY_COST_TARGET_CNY",
        description="Instance API cost design target for forecasts, distinct from hard spend caps.",
    )
    world_v2_reference_wire_enabled: bool = Field(
        default=False, alias="WORLD_V2_REFERENCE_WIRE_ENABLED",
        description="Lossless dictionary for repeated opaque background-role references.",
    )
    monthly_budget_cny: float = Field(default=80.0, alias="MONTHLY_BUDGET_CNY")
    daily_budget_cny: float = Field(default=3.0, alias="DAILY_BUDGET_CNY")
    soft_daily_budget_cny: float = Field(default=2.0, alias="SOFT_DAILY_BUDGET_CNY")
    # One explicit master switch for every model spend ceiling.  It exists
    # because three of those ceilings are plain floats with no documented "off"
    # value: setting them to zero would deny every call rather than lift the
    # cap, so there was no honest way to disable the mechanism.  Turning this on
    # lifts them together instead of asking an operator to write a fake large
    # number into each one.  Visible and background lanes are both released.
    world_v2_model_usage_budget_disabled: bool = Field(
        default=False,
        alias="WORLD_V2_MODEL_USAGE_BUDGET_DISABLED",
        description=(
            "Lift every World V2 model spend ceiling at once; the monthly cost "
            "target stays a forecast input only."
        ),
    )
    # One daily ceiling for background World V2 work only (life ecology, NPC,
    # appraisal, private impression, retention, proactive consideration).  It
    # is what keeps a honeymoon-phase chat month inside the monthly target:
    # 3000 chat turns at the compact fast lane cost roughly CNY 35, so the
    # event machine must stay near CNY 1.5/day.  Visible turns are never
    # denied by this envelope -- they keep their own monthly/daily hard caps.
    # Zero disables the ceiling (legacy shared-envelope behaviour).
    world_v2_background_daily_budget_cny: float = Field(
        default=1.5,
        ge=0,
        allow_inf_nan=False,
        alias="WORLD_V2_BACKGROUND_DAILY_BUDGET_CNY",
        description=(
            "Daily CNY ceiling for non-visible World V2 lanes; 0 disables it. "
            "Visible inbound turns are exempt and keep their own hard caps."
        ),
    )
    monthly_image_limit: int = Field(default=20, alias="MONTHLY_IMAGE_LIMIT")
    monthly_vision_limit: int = Field(default=120, alias="MONTHLY_VISION_LIMIT")
    monthly_audio_limit: int = Field(default=60, alias="MONTHLY_AUDIO_LIMIT")
    allow_auto_image_generation: bool = Field(default=True, alias="ALLOW_AUTO_IMAGE_GENERATION")
    allow_auto_vision: bool = Field(default=True, alias="ALLOW_AUTO_VISION")
    allow_auto_transcription: bool = Field(default=True, alias="ALLOW_AUTO_TRANSCRIPTION")
    # World v2 media lane.  Defaults on so lived-world photos can dispatch;
    # composition still requires DeepSeek + OpenAI credentials and a
    # provisioned media enforcement grant chain, and disables itself with
    # one log line when a prerequisite is missing.
    world_v2_media_preview_enabled: bool = Field(
        default=True, alias="WORLD_V2_MEDIA_PREVIEW_ENABLED"
    )
    # Adult P3 intensity.  Default off: relationship stage never implies an
    # adult lane.  Production also needs the ledger CapabilityGranted /
    # ConsentGranted pair written by the adult-media provisioner.  The
    # character still chooses whether to take or send a photo.
    world_v2_adult_media_enabled: bool = Field(
        default=False, alias="WORLD_V2_ADULT_MEDIA_ENABLED"
    )
    # Planner model for the image machine's one bounded planning call.
    # Defaults to the flash chat model when unset.
    world_v2_media_planner_model: str | None = Field(
        default=None, alias="WORLD_V2_MEDIA_PLANNER_MODEL"
    )
    # Visual acceptance model for the media lane (at most a few calls per
    # day).  This is deliberately separate from the chat VISION_MODEL: the
    # v7 inspection contract needs the stronger model, and the smaller one
    # was observed to fail-close most honest life shots.
    world_v2_media_inspection_model: str = Field(
        default="gpt-4o", alias="WORLD_V2_MEDIA_INSPECTION_MODEL"
    )
    # Independent private-impression farm ("she thinks of him when he is
    # quiet").  The cap counts ledger farm asks per local calendar day
    # (TriggerProcessCompleted with a model outcome), not accepted impressions
    # and not HTTP reselections of the same ask.  She may still choose
    # no_change.  Zero disables the farm; inbound hitch is separate.
    world_v2_private_impression_daily_model_call_limit: int = Field(
        default=1,
        validation_alias=AliasChoices(
            "WORLD_V2_PRIVATE_IMPRESSION_DAILY_MODEL_CALL_LIMIT",
            "world_v2_private_impression_daily_model_call_limit",
        ),
        ge=0,
        le=24,
    )
    world_v2_private_impression_min_interval_seconds: int = Field(
        default=43_200,
        validation_alias=AliasChoices(
            "WORLD_V2_PRIVATE_IMPRESSION_MIN_INTERVAL_SECONDS",
            "world_v2_private_impression_min_interval_seconds",
        ),
        ge=0,
        le=86_400,
    )
    world_v2_private_impression_idle_after_user_seconds: int = Field(
        default=1_800,
        validation_alias=AliasChoices(
            "WORLD_V2_PRIVATE_IMPRESSION_IDLE_AFTER_USER_SECONDS",
            "world_v2_private_impression_idle_after_user_seconds",
        ),
        ge=0,
        le=86_400,
    )
    world_v2_outlook_min_refresh_interval_seconds: int = Field(
        default=28_800,
        validation_alias=AliasChoices(
            "WORLD_V2_OUTLOOK_MIN_REFRESH_INTERVAL_SECONDS",
            "world_v2_outlook_min_refresh_interval_seconds",
        ),
        ge=0,
    )
    world_v2_life_development_min_interval_seconds: int = Field(
        default=21_600,
        validation_alias=AliasChoices(
            "WORLD_V2_LIFE_DEVELOPMENT_MIN_INTERVAL_SECONDS",
            "world_v2_life_development_min_interval_seconds",
        ),
        ge=0,
    )
    world_v2_memory_consolidation_min_interval_seconds: int = Field(
        default=28_800,
        validation_alias=AliasChoices(
            "WORLD_V2_MEMORY_CONSOLIDATION_MIN_INTERVAL_SECONDS",
            "world_v2_memory_consolidation_min_interval_seconds",
        ),
        ge=0,
    )
    world_v2_activity_min_interval_seconds: int = Field(
        default=7_200,
        validation_alias=AliasChoices(
            "WORLD_V2_ACTIVITY_MIN_INTERVAL_SECONDS",
            "world_v2_activity_min_interval_seconds",
        ),
        ge=0,
    )
    world_v2_ordinary_text_observation_mode: str = Field(
        default="off",
        validation_alias=AliasChoices(
            "WORLD_V2_ORDINARY_TEXT_OBSERVATION_MODE",
            "world_v2_ordinary_text_observation_mode",
        ),
    )
    world_v2_bilibili_vision_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORLD_V2_BILIBILI_VISION_ENABLED",
            "world_v2_bilibili_vision_enabled",
        ),
    )
    world_v2_bilibili_vision_max_per_poll: int = Field(
        default=2,
        ge=0,
        le=12,
        validation_alias=AliasChoices(
            "WORLD_V2_BILIBILI_VISION_MAX_PER_POLL",
            "world_v2_bilibili_vision_max_per_poll",
        ),
    )
    world_v2_bilibili_vision_daily_limit: int = Field(
        default=20,
        ge=0,
        le=500,
        validation_alias=AliasChoices(
            "WORLD_V2_BILIBILI_VISION_DAILY_LIMIT",
            "world_v2_bilibili_vision_daily_limit",
        ),
    )
    world_v2_bilibili_cache_db_path: str = Field(
        default="data/attachments/bilibili-vision-cache.sqlite",
        validation_alias=AliasChoices(
            "WORLD_V2_BILIBILI_CACHE_DB_PATH",
            "world_v2_bilibili_cache_db_path",
        ),
    )
    world_v2_qwen_presence_penalty: float | None = Field(
        default=0.3,
        ge=-2.0,
        le=2.0,
        validation_alias=AliasChoices(
            "WORLD_V2_QWEN_PRESENCE_PENALTY",
            "world_v2_qwen_presence_penalty",
        ),
    )
    world_v2_reply_splitter_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORLD_V2_REPLY_SPLITTER_ENABLED",
            "world_v2_reply_splitter_enabled",
        ),
    )
    world_v2_decoupled_replyer_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORLD_V2_DECOUPLED_REPLYER_ENABLED",
            "world_v2_decoupled_replyer_enabled",
        ),
    )

    @field_validator("world_v2_qwen_presence_penalty", mode="before")
    @classmethod
    def _empty_presence_penalty_is_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().lower() in {"", "none", "null", "off"}:
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
