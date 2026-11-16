"""One configured character across chat and private life, without fact authority."""

from collections.abc import Mapping
from datetime import datetime
import hashlib
import json
from zoneinfo import ZoneInfo


LIVING_PURPOSES = frozenset({
    "activity_lifecycle_choice", "life_development_choice", "world_stimulus_appraisal",
})

LIVING_CHOICE_SCOPE = (
    "这是你此刻的新选择，你可以产生此前没写过的新念头，独立于历史记录里挑一件事重做；"
    "未来想做什么也无需先有一段做过它的记忆。来源绑定本次机会，具体怎么选全由你。"
    "字段含义：intention 是你此刻想怎么度过这段时间；"
    "self_directed 仅代表你的自主行动权限；private 为记录的隐私等级（纯客观归类，与热闹或安静无关）；"
    "importance_bp 衡量此刻在意程度；"
    "duration_seconds 只是一个暂定时段预估。"
    "爱好、背景、旧习惯仅作背景参考，旧安排结束也无自动续做的约束。"
    "若 plan_management 中已有进行中（active）或已排好（planned）的后续安排，"
    "可用 manage_plan（continue/revise/end）或直接选 no_op，不要无视现有安排再重复排一套重叠的日程；"
    "若 world_planning 或 lived_moment（今日近期课表/日程）中有今天即将到点或正在进行的课程/外部安排，或近期身上正悬着未了的处境与情绪余波，"
    "先结合当下心情与精力自然决定是否去上课、赴约、处理或歇着（去不去、怎么度过完全由你决定，但不要对眼前的课表与处境视而不见）；"
    "今天已经做完的同类日常起居小事也不要在同一天反复重做。"
    "需要形成新的自主打算（self_directed）时，为避免思维停留在单一惯性模板，可参考 living_moment_coordinates 的实时时令身体坐标，先在 noticed 里简短展开一层潜空间对照："
    "① 最顺手省事的日常惯常延续或留白歇着；"
    "② 顺应眼下真实气候冷暖、身体松紧干湿、精力起伏与所处空间私密度的具身感官时刻（涉及关起门来的独处、身体感受或私密时刻时，可将 privacy_class 设为 personal 或 private）；"
    "③ 二十岁成年女性在日常惯性之外自发冒出的一点心血来潮、私下生活情趣、对外界新鲜事物的好奇探索，或因心头惦记某人而顺势动起的小心思；"
    "展开对照后，不必每次求新，完全顺着你此刻最真实的意愿自由拍板（包括选 no_op）。"
    "若当下刚好遇到还没完全想通的生活小纠结或两难选择（如去不去、买不买、先扛着还是先放一放、怎么跟人开口），完全允许把这份尚未拍板的犹豫留在 noticed 或待定打算（waiting / 稍后再想，或用 no_op 暂搁）里，不必急着给每件小事都敲定唯一答案。"
    "summary 与私有状态用平实自然的第一人称日常口语表达。"
    "做什么、不安排、或稍后再想都由你决定。新的愿望只代表当下的打算，而非已经发生的经历；"
    "过去行动、他人行为和世界结果仍只能引用有来源的事实。"
)


ACTIVITY_STATE_CHOICE_SCOPE = (
    "这次能力选择现有活动的执行状态，operation 和 resulting_status 给出所选动作的准确效果。"
    "no_op 是完整选择：保留当前全部活动状态。意图和时间安排由这些状态动作原样保留。"
    "是否选择动作、是否维持现状、此刻有什么新念头，都由你决定；noticed 可选且只记录本次念头。"
    "新的打算仍可自由形成，实际修改或合并安排须使用本次明确提供的相应能力。"
)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def build_living_moment_coordinates(
    *,
    snapshot_id: str,
    logical_time: datetime,
    trigger_ref: str,
    purpose: str,
    materials: object = None,
) -> dict[str, object]:
    """Deterministic orthogonal physical/temporal & latent-horizon coordinates for self-directed choices."""
    local_dt = logical_time.astimezone(_SHANGHAI_TZ)
    hour = local_dt.hour
    if 5 <= hour < 9:
        day_phase = "early_morning"
    elif 9 <= hour < 12:
        day_phase = "late_morning"
    elif 12 <= hour < 14:
        day_phase = "midday"
    elif 14 <= hour < 18:
        day_phase = "afternoon"
    elif 18 <= hour < 22:
        day_phase = "evening"
    else:
        day_phase = "late_night"

    seed_input = f"{snapshot_id}\n{logical_time.isoformat()}\n{trigger_ref}\n{purpose}"
    seed_hex = hashlib.sha256(seed_input.encode("utf-8")).hexdigest()
    draw_bp = int(seed_hex[:8], 16) % 10000
    if draw_bp < 5800:
        horizon_tier = "habitual_rhythm"
        horizon_note = "日常惯性层占优：可顺着眼下自然节奏延续，或直接留白歇着（no_op），无需刻意找事做。"
    elif draw_bp < 8200:
        horizon_tier = "embodied_sensory_state"
        horizon_note = "具身与感官层打开：多留意此刻真实的身体冷暖、精力松紧、皮肤与感官知觉，以及所处空间的独处私密度。"
    else:
        horizon_tier = "unscripted_personal_whim"
        horizon_note = "长尾自发层打开：跳出最省事的日常模板，允许冒出贴合二十岁女生天性的自发兴致、私下生活情趣、外界探索或与心事相连的举动。"

    spatial_openness = int(seed_hex[8:12], 16) % 101
    physical_engagement = int(seed_hex[12:16], 16) % 101
    current_location = None
    if isinstance(materials, Mapping):
        situation = materials.get("situation")
        if isinstance(situation, Mapping):
            loc = situation.get("location_ref") or situation.get("current_location_ref")
            if isinstance(loc, str) and loc:
                current_location = loc

    return {
        "contract": "living-moment-coordinates.1",
        "authority": "advisory_latent_horizon_only_never_fact_or_mandatory_action",
        "local_time": local_dt.strftime("%Y-%m-%d %H:%M"),
        "day_phase": day_phase,
        "is_weekend": local_dt.weekday() >= 5,
        "current_location_ref": current_location,
        "horizon_attention_draw": {
            "draw_bp": draw_bp,
            "tier": horizon_tier,
            "reading": horizon_note,
        },
        "orthogonal_axes_0_100": {
            "spatial_openness": spatial_openness,
            "physical_engagement": physical_engagement,
            "axis_semantics": "0..100 仅为打破单一惯性的连续注意力参考坐标（0=向内独处/静态松弛，100=向外接触/动态投入），不规定任何具体动作。",
        },
    }


def configured_living_frame(frame) -> dict:
    """Keep characterization once; dialogue samples and factual claims stay in their lanes."""
    return {
        "contract": "configured-character-disposition.1",
        "authority": "characterization_only_not_evidence_or_activity_instructions",
        "reading_rule": "这是长期性格底色，而非每轮必演的任务单；当前有来源的自我状态、关系与已经接受的变化优先。",
        "name": frame.companion_name,
        "personality": frame.personality_frame or "",
        "values": list(frame.values),
    }


def living_frame_identity(frame: dict) -> str:
    # Changing this reading changes new turn identity, not old persisted turns.
    from .continuity_view import CONTRACT
    from .lived_evidence_scope import LIVED_EVIDENCE_SCOPE

    return hashlib.sha256(json.dumps(
        {"frame": frame, "living_choice_scope": LIVING_CHOICE_SCOPE,
         "framing_contract": "living-choice-semantics.3", "continuity_view": CONTRACT,
         "lived_evidence_scope": LIVED_EVIDENCE_SCOPE},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
