"""Mobile Photo 3-Layer Performance Language (M6) for World V2 Media.

Grounded in ``docs/research/mobile-photo-selfie-expression-language.md`` and the
canonical vocabularies of ``configs/media_photographic_authenticity_templates.yaml``
and ``configs/media_facial_performance_templates.yaml``.

Design boundaries (ADR-0010 & Four-Dilemma Discipline):
- Exposes high-generality photography vocabulary and physically/privacy-legal
  framing options ONLY; NEVER scripts which strategy the character must choose,
  NEVER maps moods/events deterministically to one expression, and NEVER embeds
  specific dialogue examples or plastic commercial glamour defaults.
- Supports BOTH non-face rear-camera / POV / partial-frame / avoiding-lens
  captures AND natural face-visible selfies on an equal footing.
"""

from __future__ import annotations

from typing import Literal, Mapping, Sequence


# Layer 1: Authenticity / Posed Spectrum (M6 §3.3)
PerformanceAuthorship = Literal[
    "unperformed_capture",
    "responsive_candid",
    "selfie_micro_pose",
    "playfully_performed",
    "polished_portrait_performance",
    "private_recipient_performance",
]

# Layer 2: Viewer-Oriented Social Display Strategy (M6 §5.2 + rear/partial lens)
SocialDisplayStrategy = Literal[
    "casual_snap",
    "avoiding_lens",
    "showing_off",
    "perfunctory_checkin",
    "warm_share",
    "playful_tease",
    "asking_opinion",
    "low_energy_access",
]

# Layer 3: Natural Smartphone Framing & Imperfection Cues (M6 §5.1 / §5.3)
CaptureImperfection = Literal[
    "clean",
    "off_center",
    "partial_crop",
    "minor_motion",
    "focus_transition",
    "reflection_layer",
    "foreground_interrupt",
]

SceneOrderliness = Literal[
    "lived_in",
    "ordinary",
    "lightly_arranged",
    "display_ready",
]

AestheticIntent = Literal[
    "documentary",
    "pleasant_share",
    "atmospheric",
]

ShotPerspective = Literal[
    "rear_scene_no_face",
    "rear_or_front_flexible",
    "partial_detail_no_face",
    "mirror_shot",
    "front_selfie",
    "helper_or_companion_shot",
]

ORDINARY_AUTHORSHIPS: tuple[PerformanceAuthorship, ...] = (
    "unperformed_capture",
    "responsive_candid",
    "selfie_micro_pose",
    "playfully_performed",
    "polished_portrait_performance",
)

NON_FACE_AUTHORSHIPS: tuple[PerformanceAuthorship, ...] = (
    "unperformed_capture",
    "responsive_candid",
)

ALL_SOCIAL_DISPLAY_STRATEGIES: tuple[SocialDisplayStrategy, ...] = (
    "casual_snap",
    "avoiding_lens",
    "showing_off",
    "perfunctory_checkin",
    "warm_share",
    "playful_tease",
    "asking_opinion",
    "low_energy_access",
)

NON_FACE_DISPLAY_STRATEGIES: tuple[SocialDisplayStrategy, ...] = (
    "casual_snap",
    "avoiding_lens",
    "showing_off",
    "perfunctory_checkin",
    "warm_share",
    "asking_opinion",
    "low_energy_access",
)

CAPTURE_IMPERFECTIONS: tuple[CaptureImperfection, ...] = (
    "clean",
    "off_center",
    "partial_crop",
    "minor_motion",
    "focus_transition",
    "reflection_layer",
    "foreground_interrupt",
)

SCENE_ORDERLINESS_OPTIONS: tuple[SceneOrderliness, ...] = (
    "lived_in",
    "ordinary",
    "lightly_arranged",
    "display_ready",
)

AESTHETIC_INTENT_OPTIONS: tuple[AestheticIntent, ...] = (
    "documentary",
    "pleasant_share",
    "atmospheric",
)

# Maps viewer-oriented social display strategy -> legal M6 FacialDisplayStrategy families
# (when face is visible; non-face shots cleanly use neutral_evidence / absent).
STRATEGY_TO_M6_FACIAL_FAMILIES: dict[str, tuple[str, ...]] = {
    "casual_snap": ("present_and_available", "neutral_evidence"),
    "avoiding_lens": ("tired_access", "neutral_evidence", "embarrassed_repair"),
    "showing_off": ("proud_display", "amusement_leaking"),
    "perfunctory_checkin": ("present_and_available", "frustrated_complaint", "tired_access"),
    "warm_share": ("warm_connection", "tender_private", "present_and_available"),
    "playful_tease": ("mock_defiance", "deliberate_cuteness", "comic_self_exposure", "amusement_leaking"),
    "asking_opinion": ("consultative_check", "neutral_evidence"),
    "low_energy_access": ("tired_access", "vulnerable_disclosure"),
}

_PERSPECTIVE_LABELS_ZH: dict[str, str] = {
    "rear_scene_no_face": "后摄随手拍现场/物件（不露脸）",
    "rear_or_front_flexible": "可后摄拍现场/局部（不露脸），也可前摄随手自拍",
    "partial_detail_no_face": "局部细节/背影/手持视角（不露脸）",
    "mirror_shot": "镜前随手拍（可露脸也可避开正脸）",
    "front_selfie": "前摄自拍",
    "helper_or_companion_shot": "他拍或同行视角现场照",
}

_SOCIAL_STRATEGY_LABELS_ZH: dict[str, str] = {
    "casual_snap": "随手一拍",
    "avoiding_lens": "避开镜头/不露正脸",
    "showing_off": "小得意展示",
    "perfunctory_checkin": "顺手打个卡",
    "warm_share": "温和分享此刻",
    "playful_tease": "带点逗趣/傲娇",
    "asking_opinion": "拍给对方看想听意见",
    "low_energy_access": "没收拾好的真实低能量状态",
}


def shot_perspective_for_candidate(candidate: object) -> ShotPerspective:
    """Derive canonical camera/face perspective from a ``PhotoCandidate``."""
    family = getattr(candidate, "family", "life_share")
    contract = getattr(candidate, "character_media_contract", None)
    if family != "character_media" or contract is None:
        return "rear_scene_no_face"
    kind = getattr(contract, "kind", None)
    modes = set(getattr(contract, "allowed_capture_modes", ()) or ())
    vis = set(getattr(contract, "allowed_character_visibility", ()) or ())
    if kind == "pov_scene":
        return "rear_scene_no_face"
    if kind in {"body_detail", "candid_partial"} or vis <= {"body_detail", "trace_only", "none"}:
        return "partial_detail_no_face"
    if kind == "mirror":
        return "mirror_shot"
    if kind in {"public_checkin", "companion_shot"}:
        return "helper_or_companion_shot"
    if "character_rear_camera" in modes and "character_front_camera" in modes:
        return "rear_or_front_flexible"
    if "character_rear_camera" in modes and "character_front_camera" not in modes:
        return "rear_scene_no_face"
    return "front_selfie"


def shot_perspective_label_zh(perspective: str) -> str:
    return _PERSPECTIVE_LABELS_ZH.get(perspective, "随手拍生活照")


def candidate_capture_modes_and_visibility(
    candidate: object,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return canonical ``(capture_modes, character_visibility)`` aligned with ``event_media``."""
    contract = getattr(candidate, "character_media_contract", None)
    if contract is not None:
        modes = tuple(getattr(contract, "allowed_capture_modes", ()) or ())
        vis = tuple(getattr(contract, "allowed_character_visibility", ()) or ())
        return modes, vis
    # Canonical life_share visibility matches event_media.py (none / trace_only)
    return ("character_rear_camera",), ("none", "trace_only")


def grounded_imperfection_options(
    *,
    perspective: ShotPerspective,
    environment: Mapping[str, object] | None = None,
) -> tuple[CaptureImperfection, ...]:
    """Return natural smartphone framing traits suitable for the camera mode."""
    if perspective in {"rear_scene_no_face", "partial_detail_no_face"}:
        base: list[CaptureImperfection] = [
            "off_center",
            "partial_crop",
            "clean",
            "minor_motion",
            "foreground_interrupt",
        ]
    elif perspective == "mirror_shot":
        base = ["reflection_layer", "off_center", "partial_crop", "clean"]
    else:
        base = ["off_center", "partial_crop", "clean", "minor_motion", "focus_transition"]
    if isinstance(environment, Mapping):
        light_txt = str(environment.get("light") or "")
        if any(tok in light_txt for tok in ("窗", "玻璃", "镜", "雨")):
            if "reflection_layer" not in base:
                base.append("reflection_layer")
    return tuple(base[:5])


def legal_performance_options_for_candidate(
    candidate: object,
    *,
    environment: Mapping[str, object] | None = None,
    is_private_recipient: bool = False,
) -> dict[str, object]:
    """Compile the compact 3-layer M6 photography option space for a candidate.

    Purely defines legal photography options; never pushes a specific mood or
    forces the character to select a photo.
    """
    perspective = shot_perspective_for_candidate(candidate)
    modes, visibilities = candidate_capture_modes_and_visibility(candidate)
    face_possible = "identifiable" in visibilities
    no_face_possible = bool(set(visibilities) & {"none", "trace_only", "body_detail"})

    if not face_possible:
        authorships: tuple[PerformanceAuthorship, ...] = NON_FACE_AUTHORSHIPS
        strategies: tuple[SocialDisplayStrategy, ...] = NON_FACE_DISPLAY_STRATEGIES
    elif is_private_recipient:
        authorships = (*ORDINARY_AUTHORSHIPS, "private_recipient_performance")
        strategies = ALL_SOCIAL_DISPLAY_STRATEGIES
    else:
        authorships = ORDINARY_AUTHORSHIPS
        strategies = ALL_SOCIAL_DISPLAY_STRATEGIES

    orderliness: tuple[SceneOrderliness, ...] = (
        ("lived_in", "ordinary", "lightly_arranged")
        if getattr(candidate, "family", "life_share") == "life_share"
        else SCENE_ORDERLINESS_OPTIONS
    )

    return {
        "schema": "mobile-photo-performance-language.v1",
        "shot_perspective": perspective,
        "shot_perspective_zh": shot_perspective_label_zh(perspective),
        "face_optional": no_face_possible,
        "capture_modes": list(modes),
        "authenticity_spectrum": list(authorships),
        "social_display_strategies": list(strategies),
        "social_display_labels_zh": {
            key: _SOCIAL_STRATEGY_LABELS_ZH[key] for key in strategies
        },
        "imperfect_framing_options": list(
            grounded_imperfection_options(perspective=perspective, environment=environment)
        ),
        "scene_orderliness_options": list(orderliness),
        "aesthetic_intent_options": list(AESTHETIC_INTENT_OPTIONS),
    }


def validate_performance_language_for_candidate(
    raw: Mapping[str, object],
    *,
    candidate: object,
    is_private_recipient: bool = False,
) -> dict[str, object]:
    """Validate an optional character-supplied M6 framing choice against candidate legality."""
    if not isinstance(raw, Mapping):
        raise ValueError("performance_language must be an object")
    options = legal_performance_options_for_candidate(
        candidate, is_private_recipient=is_private_recipient
    )
    allowed_auth = set(options["authenticity_spectrum"])  # type: ignore[arg-type]
    allowed_strat = set(options["social_display_strategies"])  # type: ignore[arg-type]
    allowed_modes = set(options["capture_modes"])  # type: ignore[arg-type]
    allowed_imperf = set(CAPTURE_IMPERFECTIONS)
    allowed_order = set(options["scene_orderliness_options"])  # type: ignore[arg-type]
    allowed_intent = set(AESTHETIC_INTENT_OPTIONS)

    authorship = raw.get("performance_authorship")
    strategy = raw.get("social_display_strategy")
    if authorship not in allowed_auth:
        raise ValueError("performance_authorship is not legal for this candidate")
    if strategy not in allowed_strat:
        raise ValueError("social_display_strategy is not legal for this candidate")

    normalized: dict[str, object] = {
        "performance_authorship": authorship,
        "social_display_strategy": strategy,
    }
    preferred_mode = raw.get("preferred_capture_mode")
    if preferred_mode is not None:
        if preferred_mode not in allowed_modes:
            raise ValueError("preferred_capture_mode is not legal for this candidate")
        normalized["preferred_capture_mode"] = preferred_mode

    avoid_face = raw.get("avoid_face")
    if avoid_face is not None:
        if not isinstance(avoid_face, bool):
            raise ValueError("avoid_face must be boolean")
        if avoid_face and not options["face_optional"]:
            raise ValueError("avoid_face requires a candidate allowing non-face framing")
        normalized["avoid_face"] = avoid_face

    imperfection = raw.get("capture_imperfection")
    if imperfection is not None:
        if imperfection not in allowed_imperf:
            raise ValueError("capture_imperfection is invalid")
        normalized["capture_imperfection"] = imperfection

    orderliness = raw.get("scene_orderliness")
    if orderliness is not None:
        if orderliness not in allowed_order:
            raise ValueError("scene_orderliness is not legal for this candidate")
        normalized["scene_orderliness"] = orderliness

    intent = raw.get("aesthetic_intent")
    if intent is not None:
        if intent not in allowed_intent:
            raise ValueError("aesthetic_intent is invalid")
        normalized["aesthetic_intent"] = intent

    facial_family = raw.get("facial_display_family")
    if facial_family is not None:
        legal_families = STRATEGY_TO_M6_FACIAL_FAMILIES.get(str(strategy), ())
        if facial_family not in legal_families:
            raise ValueError("facial_display_family is incompatible with social_display_strategy")
        normalized["facial_display_family"] = facial_family

    micro_cue = raw.get("micro_expression_cue")
    if micro_cue is not None:
        if not isinstance(micro_cue, str) or not micro_cue.strip() or len(micro_cue.strip()) > 120:
            raise ValueError("micro_expression_cue must be a concise non-empty string")
        normalized["micro_expression_cue"] = " ".join(micro_cue.split()).strip()

    return normalized


__all__ = [
    "AESTHETIC_INTENT_OPTIONS",
    "ALL_SOCIAL_DISPLAY_STRATEGIES",
    "AestheticIntent",
    "CAPTURE_IMPERFECTIONS",
    "CaptureImperfection",
    "NON_FACE_AUTHORSHIPS",
    "NON_FACE_DISPLAY_STRATEGIES",
    "ORDINARY_AUTHORSHIPS",
    "PerformanceAuthorship",
    "SCENE_ORDERLINESS_OPTIONS",
    "STRATEGY_TO_M6_FACIAL_FAMILIES",
    "SceneOrderliness",
    "ShotPerspective",
    "SocialDisplayStrategy",
    "candidate_capture_modes_and_visibility",
    "grounded_imperfection_options",
    "legal_performance_options_for_candidate",
    "shot_perspective_for_candidate",
    "shot_perspective_label_zh",
    "validate_performance_language_for_candidate",
]
