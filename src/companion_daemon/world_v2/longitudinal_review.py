from __future__ import annotations
from bisect import bisect_left, bisect_right
from collections import Counter
from copy import deepcopy
import hashlib
import json
from typing import Any
REVIEW_DIMENSIONS = {
    "personality_continuity": (
        "人格连续性",
        "跨情境检查身份、价值与边界；区分有来源的成长和无解释的矛盾，不要求语气恒定。",
    ),
    "memory": (
        "记忆",
        "分别核对入库、召回、实际模型可见、准确使用与更正；未主动提起不等于遗忘。",
    ),
    "topic_repetition": (
        "话题重复",
        "顺序查看同题的新进展、主动回忆和未获回应的催问；字面重复只能提供待审候选。",
    ),
    "event_change": (
        "事件带来的变化",
        "追踪事件到记忆、Appraisal、生活状态、后续上下文和角色选择；仅先后发生不证明因果。",
    ),
    "event_richness": (
        "事件丰富度",
        "结合实际开放的机会核对已结算经历、参与者和后果；提案数不等于经历丰富度。",
    ),
    "choice_diversity": (
        "选择多样性",
        "在可用机会下观察角色如何表达、等待、沉默和使用能力；不规定比例或要求每次有动作。",
    ),
}
_MANIFEST_FIELDS = (
    "synthetic",
    "completed",
    "requested_virtual_days",
    "elapsed_virtual_seconds",
    "elapsed_logical_seconds",
    "final_logical_time",
    "wall_seconds",
    "turns_consumed",
    "turns_requested",
    "restarts",
    "replay",
    "stop_reason",
    "usage",
    "safety",
    "exclusions",
    "model_failures",
    "provider_usage_evidence",
    "profile_differences",
    "life_source_review",
    "quiet_tail_seconds",
    "model_input_capture",
)
_PROVENANCE_FIELDS = {
    "version",
    "variant",
    "variant_id",
    "git_revision",
    "git_commit",
    "commit",
    "branch",
    "model",
    "model_id",
    "model_name",
    "provider",
    "provider_id",
    "provider_name",
    "world_id",
    "trace_id",
    "correlation_id",
    "idempotency_key",
}
def _hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
def _terminal_outcome(row: dict) -> str:
    declared = row.get("terminal_outcome", "unknown")
    failed = bool(row.get("errors")) or row.get("status") in {
        "technical_failure",
        "failed",
        "error",
    }
    if failed and declared == "character_silent":
        return "conflicting_evidence"
    if failed and declared == "unknown":
        return "technical_failure"
    return declared
def context_evidence_visibility(value: Any) -> str:
    if isinstance(value, dict) and isinstance(value.get("requests"), list):
        requests = value["requests"]
        captured = 0
        for request in requests:
            raw = request.get("model_content_json")
            if raw is None and request.get("model_facing") is False:
                continue
            if (
                request.get("kind") != "request"
                or not isinstance(raw, str)
                or hashlib.sha256(raw.encode("utf-8")).hexdigest() != request.get("content_hash")
            ):
                raise ValueError("client request body hash mismatch")
            captured += 1
        if not captured:
            return "unverified"
        return (
            "captured_client_requests"
            if captured == len(requests)
            else "partially_captured_client_requests"
        )
    if not isinstance(value, dict) or value.get("model_facing") is not True:
        return "unverified"
    raw = value.get("model_content_json")
    if not isinstance(raw, str) or not raw:
        return "unverified"
    if hashlib.sha256(raw.encode("utf-8")).hexdigest() != value.get("content_hash"):
        raise ValueError("model-facing context hash mismatch")
    return "supplied"
def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
