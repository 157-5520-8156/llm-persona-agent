"""NL-First Two-Pass Inbound Wire (`character_interior/nl_first_wire.py`).

Pass 1 (Character Mind & QQ Voice):
- Runs the character model in pure natural-language mode (`tools=None`, `json_object=False`)
  at full `WORLD_V2_CHARACTER_TEMPERATURE=1.3` (no JSON-in-JSON double escaping, no tool
  form-filling rigidity).
- Preserves Iceberg Inversion (`【第一反应】` / `【水下心思】` / `【QQ发出】` / optional `【顺带打算】`),
  full character rhythm agency (send now / `later` / silence / `[回忆查询:...]`), and QQ
  multimodal capabilities (`[语音]`, `[表情:id]`, `[贴表情:id]`, `[戳一戳]`, `[撤回:id]`, `[发图]`).
- Deterministic parser extracts Pass 1 verbatim without modifying a single authored character.

Pass 2 (Silent Zero-Temp Structural Extractor & Strict Entailment Auditor):
- Runs at `temperature=0.0` (`json_object=True`) over compact grounding slices to bind
  `world_claims` (exact `Sxx` refs & scopes), detect ungrounded external fabrications or
  subject misattributions (`ungrounded_claims` -> triggers constrained re-selection by the
  SAME Pass 1 character model), and map explicit `【顺带打算】` into typed `slim4` protocol
  coordinates before handing off to canonical `expand_atomic_slim_payload(...)`.
- Pure silent turns (`messages=[]`, no `intent_notes`, no `photo`) skip Pass 2 completely.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import logging
import re

from ..private_cognition_scope import INSTRUCTION as PRIVATE_COGNITION_INSTRUCTION
from .inbound_prompt import _CONVERSATION_AUTHORITY

logger = logging.getLogger(__name__)

NL_FIRST_PROMPT_VERSION = "character-inbound-prompt.14-nl-first"

_OLD_AUTHORITY_WORLD_CLAIMS_LINE = (
    '• world_claims 声明可见表达中具体的 World 事实，包括生活、个人习惯、共同经历和已完成通信；'
    '每项格式为 {"claim_text":"...","scope":"...","source_refs":["<Sxx或完整ref>"]}，'
    '与真实表达及 expression_hard_boundaries 中的匹配来源对应。'
    '材料中的记忆、见闻或经历（如 `context_window.core_life_atlas`、`recent_self_experiences`、`perception`、`lived_moment`、`remembered_material` 与 `automatic_prefetch`）'
    '是你脑海里的真实生活脉络与过往画面：开口时先经由 `my_state` 与水下分寸 `my_stance` 自然折射出 `messages`'
    '（脑海里的见闻、视频与往事在日常口语里只是凭印象顺口带出的大意或某个戳中自己的细节，不是照本宣科背诵全标题、简介或数字参数；'
    '对方尚不知情的私下经历与双方已聊过的旧话题在共同背景上天然不同，无需把已聊过的旧事当新事重讲），'
    '随后只为 `messages` 中实际说出口的那一点具体事实在 `world_claims` 中附上对应 `Sxx` 引用；'
    'claim_text 只声明实际说出的事实部分，无需覆盖来源全文。对当前消息的原意承接、纯当前感受和不绑定具体 World 事实的一般表达不需声明。'
    '短别名或完整 ref 原样复制；注意力 ref、生平父 ref 不能替代具体事实或时间字段的权限。遵守来源的对象、时间、状态与隐私；user_channel_limited 不进入当前对话。'
)

_NL_FIRST_GROUNDING_LINE = (
    "• 事实诚实与当下锚定：材料中的记忆、见闻、过往对话与生活记录（如 `context_window.core_life_atlas`、"
    "`recent_self_experiences`、`perception`、`lived_moment`、`remembered_material` 与 `automatic_prefetch`）"
    "是你脑海里的真实生活脉络与过往画面。开口时先经由水下第一反应与心思自然折射出实际说出的话"
    "（脑海里的见闻、视频与往事在日常口语里只是凭印象顺口带出的大意或某个戳中自己的细节，不是照本宣科背诵全标题、简介或数字参数；"
    "对方尚不知情的私下经历与双方已聊过的旧话题在共同背景上天然不同，无需把已聊过的旧事当新事重讲）。"
    "你此刻真实所处的位置、天气体感与手头正在做的事严格以 `current_trigger_message.current_inner_moment` 及已有生活记录为准："
    "绝不要为了聊天有画面感随口给自己添当下没在吃的食物、没在去的地点或昨晚没记录的动作；"
    "凡标有『【对方本人自述】』或『【对方说过】』的记录都是对方本人的经历与话，切勿张冠李戴成“你朋友”或“你室友”。"
    "遵守来源的对象、时间、状态与隐私；`user_channel_limited` 不进入当前对话。"
)


class NlFirstFormatError(ValueError):
    """Raised when Pass 1 natural-language output cannot be parsed into valid turn sections."""


class NlFirstUngroundedClaimError(ValueError):
    """Raised when Pass 2 strict entailment audit flags fabricated/unbacked visible claims."""

    def __init__(self, ungrounded_claims: tuple[str, ...]) -> None:
        self.ungrounded_claims = ungrounded_claims
        joined = "；".join(ungrounded_claims[:4])
        super().__init__(
            f"以下说法在当前记录中缺少事实依据或主客体有误（{joined}）。"
            "请仅基于当前 `current_inner_moment` 与已有记录诚实表达，不要编造当下未记录的食物、地点、动作或张冠李戴他人身份，重新回复。"
        )


@dataclass(frozen=True, slots=True)
class ParsedNlFirstResponse:
    kind: str  # "decision" | "recall" | "web_search"
    my_state: str
    my_stance: str
    messages: tuple[object, ...]
    photo: bool | str
    intent_notes: str
    recall_query: str | None = None
    web_search_query: str | None = None
    invalid_media_tags: tuple[str, ...] = ()


def conversation_nl_first_system_prompt(
    *,
    identity_instruction: str,
    recall_available: bool,
    private_cognition_scope: bool = False,
    media_request_available: bool = False,
    web_search_available: bool = False,
) -> str:
    """Build Pass 1 pure natural-language character system prompt (zero JSON/tool bureaucracy)."""
    authority = _CONVERSATION_AUTHORITY
    if _OLD_AUTHORITY_WORLD_CLAIMS_LINE in authority:
        authority = authority.replace(_OLD_AUTHORITY_WORLD_CLAIMS_LINE, _NL_FIRST_GROUNDING_LINE)
    elif re.search(r"• world_claims [^\n]+", authority):
        authority = re.sub(r"• world_claims [^\n]+", _NL_FIRST_GROUNDING_LINE, authority, count=1)
    else:
        authority = authority.rstrip() + "\n" + _NL_FIRST_GROUNDING_LINE + "\n"
    authority = authority.replace(
        "不能靠模糊语气或 world_claims=[] 豁免",
        "不能靠模糊语气蒙混过去",
    )

    clean_identity = identity_instruction.replace(
        '仅在 my_stance 暗想而未说出口的往事切勿写入 world_claims；若要讲出未在本轮 citable_memory_shortcuts 出现的往事，先用 result_kind="recall" 检索以获取 [Sxx] 引用：',
        "平时聊天时按当下心境自然流露即可，不编造超出真实记录的细节：",
    )

    private_scope = (
        PRIVATE_COGNITION_INSTRUCTION
        if private_cognition_scope
        else (
            "当前第一人称感受、想法、注意、愿望、自我评价和这些私密状态的即时回顾连续性，"
            "由你在本轮形成和表达，无需外部事实证明；其中承担的外部事件与经历仍需独立来源。"
        )
    )

    media_line = (
        "  - 发图：如本轮确实想附发照片（现有可分享照片或当前可拍场景），另起一行写 `[发图]`（不可在文字里用“发了张图”冒充已送达；若要选定特定存货可写 `[发图:<来源ref>]`）。"
        if media_request_available
        else "  - 本轮无发图能力，不要用文字或占位符冒充已发送的图片。"
    )
    recall_line = (
        "\n• 主动回想往事（本轮可用）：如果聊起深层记忆树里仅有标题的往事或对方提起的旧事、你想先翻出具体细节再开口，"
        "可在【QQ发出】里**只写一行** `[回忆查询:<你想查的关键词或句子>]`（不写其他气泡），系统检索出记忆后再由你决定怎么回。"
        if recall_available
        else ""
    )
    web_search_line = (
        "\n• 主动联网搜索（本轮可用）：只有当你**确实不知道**某个外界公开信息（如新闻、电影、地点、常识冷知识、实时资讯）且真的想用手机查一下时才用；绝不要把刚搜到的结果说成自己本来就知道的。两种自然方式任你按此刻心情选：\n"
        "  1) 先查再回：在【QQ发出】里**只写一行** `[上网查:<搜索关键词>]`（不写其他气泡），系统搜完把新资料交给你后，你再自然像刚查完手机那样回复；\n"
        "  2) 先说一声再去查：在【QQ发出】正常写你眼下想先发的气泡（如“这个我还真不太清楚，等我顺手搜一下”），同时另起一行写 `[上网查:<搜索关键词>]`（或在【顺带打算】写明待会儿查什么词），眼下这句会立刻发出去，后台搜完过十几秒再把新资料交给你另发一轮。"
        if web_search_available
        else ""
    )

    output_guide = f"""输出格式（纯中文自然文本，不要输出 JSON，不要加代码块标记）：
请按以下段落标记自然写出你的内心与本轮 QQ 回复：

【第一反应】
（对应 my_state，详略随境：看着对方刚发来的话，脑子里第一秒冒出的真实反应、笑点、违和感或记忆闪回，直白口语，不写网文旁白标签、不写环境镜头、不复述对方原话。）

【水下心思】
（对应 my_stance，详略随境：轻松闲聊或对上电波时短短一句即可，不必硬分析；遇到面子拉扯、空气落差、微妙试探或现实两难时，充分结合脑海里被唤醒的过往亲历得失与人际分寸想透；不写番剧式独白，也不写成“X先不提、Y随口说”的台词提纲。）

【QQ发出】
（实际发到手机 QQ 私聊里的消息，**一行一个气泡**，最多 8 条；若本轮暂不接话或等对方说完，这一段直接留空。）
• 节奏完全由你自主决定：结合 `current_trigger_message.inbound_bubbles`、`turn_attention_advisory`、`current_inner_moment` 与此刻心境，自由选择**立刻发出**、**留空沉默**（暂不接话时也可在【顺带打算】写明过多久再回来想想或补一句），或在【顺带打算】写明**延后多久再发**（如先晾两分钟、或等下课/忙完后再发；延后回复同样支持文字、语音和表情包）。
• 保持二十岁大学女生平时跟熟人打字的普通日常口语（语句通顺自然，用“你”或省主语）；单泡长短、条数、是否只接对方话里的一个小点、是否顺手吐槽接梗、是否留白，全随此刻心情和精力，不必每轮工整凑三条或末尾硬加反问。
• 引用单条消息时在气泡开头写 `[CQ:reply,id=<消息ID>] 回复内容`。
• 非文字气泡（按需单独占一行，可与文字混排；**标签后面不要附带括号解释**，精确复制 `expression_capabilities` 中的 ID）：
  - 发语音：`[语音]（平实自然的说话状态或语气）口语台词`（像真人按着语音键边想边说，拒绝播音腔）
  - 发表情包：`[表情:<sticker_options中的精确ID>]`
  - 给对方消息贴表情：`[贴表情:<reaction_options中的精确ID>]`
  - 戳一戳：`[戳一戳]`
  - 撤回本人近2分钟已发消息：`[撤回:<recallable_own_messages中的精确ID>]`
  - 输入中提示：`[输入中]`（后面必须紧跟可见气泡）
{media_line}{recall_line}{web_search_line}

【顺带打算】
（完全可选，没有额外打算就整段省略，不要写“无”：仅当你明确要做以下某项时，用一两句大白话写清具体时间和内容——例如：①把上面气泡延后发送（如“先晾 90 秒再发”，支持文字/语音/表情包）；②发完后或本轮沉默后隔一阵主动回来补一句/另起话头/再想想；③确实想等对方回复并设到点唤醒；④开启/更新/收尾一段持续情绪波动；⑤留下一条值得长期记在心里的新印象或关系新感受；⑥待会儿线下打算自主去做什么活动；⑦想主动联系身边某个熟人/NPC（写明 `protagonist_npc_relationships` 里的对象及打算聊/问什么）。）"""

    return (
        f"{NL_FIRST_PROMPT_VERSION}\n"
        + authority
        + "\n角色身份材料：\n"
        + clean_identity
        + "\n\n"
        + private_scope
        + "\n\n"
        + output_guide
    )


def append_nl_first_correction(
    messages: list[dict[str, str]],
    correction: Mapping[str, object],
) -> None:
    """Attach a bounded natural-language correction trailer into messages[1] (preserving 2-message audit)."""
    user = json.loads(messages[1]["content"])
    if not isinstance(user, dict):
        raise ValueError("nl_first user payload must be a JSON object")
    snapshot = user.get("inner_life_snapshot")
    coordinate = (
        snapshot.pop("role_result_correction", correction)
        if isinstance(snapshot, dict)
        else correction
    )
    detail = ""
    if isinstance(coordinate, Mapping):
        detail = str(
            coordinate.get("failure_detail")
            or coordinate.get("violation")
            or coordinate.get("reason")
            or ""
        ).strip()
    user["role_result_correction"] = {
        "instruction": (
            "你上一版回复未通过系统边界核验"
            + (f"：{detail}" if detail else "。")
            + "请仅基于同一世界情境与已有真实记录，仍使用纯中文【第一反应】/【水下心思】/【QQ发出】格式重新回复"
            "（不要输出 JSON，不要编造无记录的当下食物、地点、动作或张冠李戴他人身份）。"
        ),
        "coordinate": coordinate,
    }
    messages[1] = {
        "role": "user",
        "content": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }


_SILENT_QQ_SENTINELS = frozenset({
    "[沉默]", "（沉默）", "(沉默)", "沉默",
    "[留空]", "（留空）", "(留空)", "留空",
    "[不回]", "（不回）", "(不回)",
    "[不回复]", "（不回复）", "(不回复)",
    "[暂不回复]", "（暂不回复）", "(暂不回复)",
    "[暂不接话]", "（暂不接话）", "(暂不接话)",
    "（无）", "(无)", "（空）", "(空)",
})
_SECTION_HEADER_RE = re.compile(
    r"【\s*(第一反应|水下心思|QQ发出|顺带打算)(?:[^】]{0,20})】\s*"
)
_TRAILING_NOTE_RE = re.compile(r"\s*(?:（[^）]{0,60}）|\([^)]{0,60}\))\s*$")
_STICKER_TAG_RE = re.compile(r"^\[表情[:：]\s*([^\]]+?)\s*\](.*)$")
_REACTION_TAG_RE = re.compile(r"^\[贴表情[:：]\s*([^\]]+?)\s*\](.*)$")
_RECALL_MSG_TAG_RE = re.compile(r"^\[撤回[:：]\s*([^\]]+?)\s*\](.*)$")
_PHOTO_TAG_RE = re.compile(r"^\[(?:发图|照片)(?:[:：]\s*([^\]]+?)\s*)?\](.*)$")
_VOICE_TAG_RE = re.compile(r"^\[语音\]\s*(.+)$")
_MEMORY_RECALL_RE = re.compile(r"^\[回忆查询[:：]\s*([^\]]+?)\s*\]$")
_WEB_SEARCH_RE = re.compile(r"^\[(?:上网查|联网搜索|搜一下)[:：]\s*([^\]]+?)\s*\]$")
_NPC_REF_RE = re.compile(r"\bnpc:[A-Za-z0-9._:-]+")


def _extract_valid_option_ids(
    packet: Mapping[str, object],
) -> tuple[set[str], set[str], set[str]]:
    caps = packet.get("expression_capabilities")
    valid_stickers: set[str] = set()
    valid_reactions: set[str] = set()
    if isinstance(caps, Mapping):
        raw_stickers = caps.get("sticker_options")
        if isinstance(raw_stickers, Mapping):
            for oid in raw_stickers:
                if isinstance(oid, str) and oid.strip():
                    valid_stickers.add(oid.strip())
        elif isinstance(raw_stickers, list):
            for s in raw_stickers:
                if isinstance(s, Mapping):
                    oid = str(s.get("option_id") or s.get("id") or "").strip()
                    if oid:
                        valid_stickers.add(oid)
        raw_reactions = caps.get("reaction_options")
        if isinstance(raw_reactions, Mapping):
            for oid in raw_reactions:
                if isinstance(oid, str) and oid.strip():
                    valid_reactions.add(oid.strip())
        elif isinstance(raw_reactions, list):
            for r in raw_reactions:
                if isinstance(r, Mapping):
                    oid = str(r.get("option_id") or r.get("id") or "").strip()
                    if oid:
                        valid_reactions.add(oid)
    valid_recallable: set[str] = set()
    cw = packet.get("context_window")
    if isinstance(cw, Mapping):
        for item in cw.get("recallable_own_messages") or ():
            if isinstance(item, Mapping):
                mid = str(item.get("message_id") or item.get("platform_message_id") or "").strip()
                if mid:
                    valid_recallable.add(mid)
            elif isinstance(item, str) and item.strip():
                valid_recallable.add(item.strip())
    return valid_stickers, valid_reactions, valid_recallable


def _resolve_option_id(raw_id: str, valid_ids: set[str]) -> str | None:
    cleaned = raw_id.strip().strip('"').strip("'").strip("<>")
    if cleaned in valid_ids:
        return cleaned
    matched = [vid for vid in valid_ids if vid.endswith(cleaned) or (cleaned and cleaned in vid)]
    if len(matched) == 1:
        return matched[0]
    return None


def parse_nl_first_response(
    raw_text: str,
    *,
    packet: Mapping[str, object],
    recall_available: bool,
    media_request_available: bool,
    web_search_available: bool = False,
    max_beats: int = 8,
) -> ParsedNlFirstResponse:
    """Deterministically parse Pass 1 plain-text output without altering any authored wording."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise NlFirstFormatError("模型返回为空，请按【第一反应】【水下心思】【QQ发出】格式回复。")
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()

    matches = list(_SECTION_HEADER_RE.finditer(text))
    if not matches:
        raise NlFirstFormatError(
            "未检测到【第一反应】/【水下心思】/【QQ发出】段落标记，请按规定纯中文分段格式重新回复。"
        )
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        key = match.group(1)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections[key] = text[start:end].strip()

    if "QQ发出" not in sections:
        raise NlFirstFormatError("缺少【QQ发出】段落，请补全【第一反应】【水下心思】【QQ发出】。")

    my_state = " ".join(sections.get("第一反应", "").splitlines()).strip()
    my_stance = " ".join(sections.get("水下心思", "").splitlines()).strip()
    if not my_state:
        raise NlFirstFormatError("【第一反应】不能为空，请写出迎面第一反应。")
    if not my_stance:
        my_stance = my_state

    qq_raw = sections.get("QQ发出", "").strip()
    intent_notes = sections.get("顺带打算", "").strip()
    if intent_notes in {"无", "无。", "没有", "没有。", "（无）", "(无)", "省略", "略"}:
        intent_notes = ""

    valid_stickers, valid_reactions, valid_recallable = _extract_valid_option_ids(packet)

    # Check recall-first or web-search-first directive inside 【QQ发出】
    non_empty_lines = [ln.strip() for ln in qq_raw.splitlines() if ln.strip()]
    if len(non_empty_lines) == 1:
        m_recall = _MEMORY_RECALL_RE.match(non_empty_lines[0])
        if m_recall:
            if not recall_available:
                raise NlFirstFormatError("本轮不可用回忆查询，请直接写出本轮 QQ 回复或留空沉默。")
            query_txt = m_recall.group(1).strip()
            if not query_txt:
                raise NlFirstFormatError("回忆查询关键词不能为空。")
            return ParsedNlFirstResponse(
                kind="recall",
                my_state=my_state,
                my_stance=my_stance,
                messages=(),
                photo=False,
                intent_notes="",
                recall_query=query_txt,
            )
        m_web_only = _WEB_SEARCH_RE.match(non_empty_lines[0])
        if m_web_only:
            if not web_search_available:
                raise NlFirstFormatError("本轮不可用联网搜索，请直接写出本轮 QQ 回复或留空沉默。")
            query_txt = m_web_only.group(1).strip()
            if not query_txt:
                raise NlFirstFormatError("联网搜索关键词不能为空。")
            return ParsedNlFirstResponse(
                kind="web_search",
                my_state=my_state,
                my_stance=my_stance,
                messages=(),
                photo=False,
                intent_notes="",
                web_search_query=query_txt,
            )

    messages: list[object] = []
    photo_choice: bool | str = False
    inline_web_search_query: str | None = None
    invalid_media_tags: list[str] = []

    if qq_raw and qq_raw not in _SILENT_QQ_SENTINELS:
        for raw_line in qq_raw.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("- ") and not line.startswith("--"):
                line = line[2:].strip()
            if line in _SILENT_QQ_SENTINELS:
                continue

            m_web_inline = _WEB_SEARCH_RE.match(line)
            if m_web_inline:
                query_txt = m_web_inline.group(1).strip()
                if web_search_available and query_txt and inline_web_search_query is None:
                    inline_web_search_query = query_txt
                continue

            m_photo = _PHOTO_TAG_RE.match(line)
            if m_photo:
                rest = _TRAILING_NOTE_RE.sub("", m_photo.group(2) or "").strip()
                if not rest:
                    if media_request_available:
                        ref_arg = (m_photo.group(1) or "").strip()
                        photo_choice = ref_arg if ref_arg else True
                    continue

            if line == "[戳一戳]" or _TRAILING_NOTE_RE.sub("", line).strip() == "[戳一戳]":
                messages.append({"poke": True})
                continue
            if line.startswith("[戳一戳]"):
                messages.append({"poke": True})
                tail_text = line[len("[戳一戳]"):].strip()
                if tail_text:
                    messages.append(tail_text)
                continue

            if line == "[输入中]" or _TRAILING_NOTE_RE.sub("", line).strip() == "[输入中]":
                messages.append({"typing": True})
                continue

            m_sticker = _STICKER_TAG_RE.match(line)
            if m_sticker:
                rest = _TRAILING_NOTE_RE.sub("", m_sticker.group(2) or "").strip()
                if not rest:
                    resolved = _resolve_option_id(m_sticker.group(1), valid_stickers)
                    if resolved is not None:
                        messages.append({"sticker_id": resolved})
                    else:
                        invalid_media_tags.append(line)
                    continue

            m_react = _REACTION_TAG_RE.match(line)
            if m_react:
                rest = _TRAILING_NOTE_RE.sub("", m_react.group(2) or "").strip()
                if not rest:
                    resolved = _resolve_option_id(m_react.group(1), valid_reactions)
                    if resolved is not None:
                        messages.append({"reaction_id": resolved})
                    else:
                        invalid_media_tags.append(line)
                    continue

            m_recall_msg = _RECALL_MSG_TAG_RE.match(line)
            if m_recall_msg:
                rest = _TRAILING_NOTE_RE.sub("", m_recall_msg.group(2) or "").strip()
                if not rest:
                    resolved = _resolve_option_id(m_recall_msg.group(1), valid_recallable)
                    if resolved is not None:
                        messages.append({"recall_message_id": resolved})
                    else:
                        invalid_media_tags.append(line)
                    continue

            m_voice = _VOICE_TAG_RE.match(line)
            if m_voice:
                voice_body = m_voice.group(1).strip()
                if voice_body:
                    messages.append({"voice": voice_body})
                continue

            messages.append(line)

    if len(messages) > max_beats:
        raise NlFirstFormatError(
            f"本轮 QQ 气泡条数超过上限（{len(messages)} > {max_beats}），请精简至 {max_beats} 条以内。"
        )
    if not messages and invalid_media_tags:
        raise NlFirstFormatError(
            f"选用了不在可用列表中的非文字标签：{'；'.join(invalid_media_tags[:3])}。"
            "请从 expression_capabilities 精确复制 ID 或改用纯文字。"
        )
    if messages and isinstance(messages[-1], dict) and messages[-1].get("typing") is True:
        # Remove dangling trailing typing marker without altering authored text
        messages.pop()

    return ParsedNlFirstResponse(
        kind="decision",
        my_state=my_state,
        my_stance=my_stance,
        messages=tuple(messages),
        photo=photo_choice,
        intent_notes=intent_notes,
        web_search_query=inline_web_search_query,
        invalid_media_tags=tuple(invalid_media_tags),
    )


PASS2_EXTRACTOR_SYSTEM_PROMPT = """你是静默结构化提取与严格事实来源审计器（Strict Entailment Extractor），负责把角色本尊刚写好的纯中文草稿映射到 World V2 协议字段。
核心铁律：
1. 你绝不改写、删改或重写角色的 my_state、my_stance 或 messages 文本。
2. 仅核查可见发出的 messages（不包括未说出口的 my_state / my_stance）：
   - 纯感受、主观态度、玩笑假设、一般常识，以及对对方当前这一条消息原意的自然承接，不需要 world_claims（写 []）；**绝对不要输出 `scope="subjective_or_hypothetical"`**，主观感受或假设不放进 world_claims。
   - 若 messages 确实陈述了具体的外部事实、**当下所处物理位置/排队/天气/正在吃的食物/手头物件/眼前看到的人或牌子**、近期生活事件、过往经历或对方历史，必须逐句在给定材料中寻找**明确蕴含该具体事实**的来源：
     * 找到明确支持的来源时，加入 world_claims：{"claim_text":"<实际说出的具体事实>","scope":"<合法scope>","source_refs":["<精确复制world_claim_source_refs中存在的Sxx或ref>"]}。
     * scope 只能选：current_world / past_world / counterpart_history / shared_history / stable_identity（**严禁使用 subjective_or_hypothetical**），且 source_refs 必须严格属于 `world_claim_source_refs` 中该 scope 允许的引用。
     * **严格反当下位置/动作脑补**：核对 `current_trigger_message.current_inner_moment`（特别是『眼前环境余光』）。如果眼前环境是宿舍且并无记录表明她此刻已在食堂/队列里/手里拿着空餐盘或书/眼前看到某菜单牌子或几个人排队，哪怕顺着对方提问回答，只要 messages 把这些当成此刻正在发生的事实说出，必须全部记入 `ungrounded_claims`！
     * **严格反张冠李戴与乱引用**：严禁拿对方发来的消息（`observation:qq:...`）去背书对方从未说过的事实；严禁拿年度总日程/泛背景（如《华东师大校园学期日常安排》《嘉兴家里书店经营季安排》）去背书具体的当下动作、食物、地点或昨晚发生的事！
     * **严格主客体核查**：凡标有『【对方本人自述】』或 `subject_ref` 为对方的记录，说的是**对方本人**（不是他的室友或朋友）；若 messages 把对方本人的事实张冠李戴说成“你朋友”或“你室友”，必须记入 ungrounded_claims！
     * 所有在给定材料中都找不到明确依据的具体外部事实陈述，记入 ungrounded_claims（简洁中文字符串数组）；全部有依据或纯主观闲聊时写 []。若本轮刚提供了『你刚用手机搜到的新资料』，仅转述搜到的公域公开信息不计入 ungrounded_claims（也不必强填 world_claims，写 []），但编造搜索结果里未出现的细节仍须记入 ungrounded_claims。
3. 仅当 intent_notes（角色本尊写的【顺带打算】）非空且明确表达了对应意图时，才填写以下可选顶层字段，否则一律省略：
   - later: <5..86400整数秒>（仅当 intent_notes 明确要把上面气泡延后发送，且 messages 全为非空文字/语音/表情包、未发图时填写）
   - come_back: {"thought":"...","after_seconds":<5..604800整数秒>}（正常回复或本轮留空沉默后皆可填）
   - waiting_for (非空字符串) + wait: {"after_seconds":<5..86400>,"pressure_bp":<0..10000>,"importance_bp":<0..10000>}
   - affect: "open"|"update"|"resolve"|"supersede"（active_affect_heads 为空时只能 open 且不写 episode_id/component_id；update/resolve/supersede 须复制 active_affect_heads 中已有 episode_id；components 含合法 dimension[joy/warmth/relief/curiosity/anxiety/anger/resentment/hurt/sadness/loneliness/guilt/jealousy/embarrassment/boredom] 与 target_intensity_bp[500..10000]；resolve 须带非空 resolution_summary）
   - keep_impression: true + stuck_with_me (非空，不照抄 my_state) + matters_bp (1..10000)
   - about_us (非空) + why_us (非空) + us_deltas（trust_bp/closeness_bp/respect_bp/reliability_bp/mutuality_bp/repair_confidence_bp 各在 -500..500）
   - how_it_landed: "fulfilled"|"superseded"|"still_pending"|"uncertain"（仅当 advisories 存在 response_expectation 时按需填）
   - life_intent: {"execution_scope":"self_directed","intention":"...","start_after_seconds":<非负整数>,"duration_seconds":<整数>,"importance_bp":<0..10000>}
   - plan_response: {"operation":"continue"|"revise"|"end","plan_id":"<exact offered ID>"}（仅当 plan_management 存在且 intent_notes 明确说明时）
   - web_search_followup: {"query":"<要上网搜的关键词>","after_seconds":<5..180整数秒>}（仅当 intent_notes 明确说要顺手上网搜一下稍后回来告诉对方时填写）
   - contact_npc: {"npc_ref":"<protagonist_npc_relationships中存在的精确npc:...>","intent":"<主动联系该熟人/NPC做什么或聊什么>"}（仅当 intent_notes 明确打算主动联系某个具名 NPC 时填写）
4. 输出且仅输出一个合法 JSON 对象，至少包含 "world_claims" 和 "ungrounded_claims" 两个键。"""


def _build_pass2_compact_payload(
    packet: Mapping[str, object],
    parsed: ParsedNlFirstResponse,
) -> dict[str, object]:
    snap = packet.get("inner_life_snapshot")
    mats = snap.get("materials") if isinstance(snap, Mapping) else {}
    if not isinstance(mats, Mapping):
        mats = {}
    cw = packet.get("context_window")
    if not isinstance(cw, Mapping):
        cw = {}
    ehb = packet.get("expression_hard_boundaries")
    if not isinstance(ehb, Mapping):
        ehb = {}
    ahb = packet.get("appraisal_affect_hard_boundaries")
    if not isinstance(ahb, Mapping):
        ahb = {}
    payload: dict[str, object] = {
        "authored_pass1": {
            "my_state": parsed.my_state,
            "my_stance": parsed.my_stance,
            "messages": list(parsed.messages),
            "photo": parsed.photo,
            "intent_notes": parsed.intent_notes,
        },
        "current_trigger_message": packet.get("current_trigger_message"),
        "lived_moment": mats.get("lived_moment"),
        "citable_memory_shortcuts": cw.get("citable_memory_shortcuts"),
        "core_life_atlas": cw.get("core_life_atlas"),
        "recent_self_experiences": mats.get("recent_self_experiences"),
        "relevant_facts": mats.get("relevant_facts"),
        "source_ref_aliases": ehb.get("source_ref_aliases"),
        "world_claim_source_refs": ehb.get("world_claim_source_refs"),
        "active_affect_heads": ahb.get("active_affect_heads"),
    }
    if mats.get("advisories"):
        payload["advisories"] = mats.get("advisories")
    if packet.get("plan_management"):
        payload["plan_management"] = packet.get("plan_management")
    return payload


_VALID_SCOPES = frozenset(
    {
        "current_world",
        "past_world",
        "counterpart_history",
        "shared_history",
        "stable_identity",
    }
)
_VALID_AFFECT_DIMENSIONS = frozenset(
    {
        "joy",
        "warmth",
        "relief",
        "curiosity",
        "anxiety",
        "anger",
        "resentment",
        "hurt",
        "sadness",
        "loneliness",
        "guilt",
        "jealousy",
        "embarrassment",
        "boredom",
    }
)
_OPTIONAL_PROTOCOL_KEYS = (
    "come_back",
    "waiting_for",
    "wait",
    "later",
    "affect",
    "episode_id",
    "components",
    "resolution_summary",
    "keep_impression",
    "stuck_with_me",
    "matters_bp",
    "about_us",
    "why_us",
    "us_deltas",
    "how_it_landed",
    "life_intent",
    "plan_response",
)


def _allowed_source_refs_by_scope(
    packet: Mapping[str, object],
) -> tuple[dict[str, set[str]], set[str]]:
    by_scope: dict[str, set[str]] = {}
    all_allowed: set[str] = set()
    ehb = packet.get("expression_hard_boundaries")
    if isinstance(ehb, Mapping):
        wcsr = ehb.get("world_claim_source_refs")
        if isinstance(wcsr, Mapping):
            for scope, refs in wcsr.items():
                if isinstance(scope, str) and isinstance(refs, list):
                    s_set = by_scope.setdefault(scope, set())
                    for ref in refs:
                        if isinstance(ref, str) and ref:
                            s_set.add(ref)
                            all_allowed.add(ref)
        aliases = ehb.get("source_ref_aliases")
        if isinstance(aliases, Mapping) and not by_scope:
            for alias, canonical in aliases.items():
                if isinstance(alias, str) and alias:
                    all_allowed.add(alias)
                if isinstance(canonical, str) and canonical:
                    all_allowed.add(canonical)
    return by_scope, all_allowed


def _sanitize_world_claims(
    raw_claims: object,
    packet: Mapping[str, object],
) -> list[dict[str, object]]:
    if not isinstance(raw_claims, list):
        return []
    by_scope, all_allowed = _allowed_source_refs_by_scope(packet)
    cleaned: list[dict[str, object]] = []
    for item in raw_claims:
        if not isinstance(item, Mapping):
            continue
        claim_text = str(item.get("claim_text") or "").strip()
        scope = str(item.get("scope") or "").strip()
        raw_refs = item.get("source_refs")
        if not claim_text or scope not in _VALID_SCOPES:
            continue
        refs: list[str] = []
        if isinstance(raw_refs, list):
            for r in raw_refs:
                if isinstance(r, str) and r.strip():
                    rs = r.strip()
                    scope_allowed = by_scope.get(scope)
                    if (scope_allowed is not None and rs in scope_allowed) or (
                        not by_scope and rs in all_allowed
                    ):
                        if rs not in refs:
                            refs.append(rs)
                    elif rs in all_allowed and rs not in refs:
                        matched_scope = next(
                            (sc for sc, sc_refs in by_scope.items() if rs in sc_refs and sc in _VALID_SCOPES),
                            None,
                        )
                        if matched_scope is not None:
                            scope = matched_scope
                            refs.append(rs)
        if refs:
            cleaned.append({"claim_text": claim_text, "scope": scope, "source_refs": refs})
    return cleaned


def _sanitize_optional_fields(
    extracted: Mapping[str, object],
    parsed: ParsedNlFirstResponse,
    packet: Mapping[str, object],
) -> dict[str, object]:
    """Keep only well-formed optional protocol coordinates derived from Pass 1 intent_notes."""
    out: dict[str, object] = {}
    if not parsed.intent_notes:
        # Even without intent_notes, allow how_it_landed if advisories require response expectation assessment
        hil = extracted.get("how_it_landed")
        if hil in {"fulfilled", "superseded", "still_pending", "uncertain"}:
            out["how_it_landed"] = hil
        return out

    # later: valid for non-empty text / voice / sticker beats with photo=False
    later_val = extracted.get("later")
    if (
        isinstance(later_val, int)
        and not isinstance(later_val, bool)
        and 5 <= later_val <= 86400
        and parsed.messages
        and all(
            isinstance(m, str)
            or (
                isinstance(m, Mapping)
                and (
                    (isinstance(m.get("voice"), str) and bool(m["voice"].strip()))
                    or (isinstance(m.get("sticker_id"), str) and bool(m["sticker_id"].strip()))
                )
            )
            for m in parsed.messages
        )
        and parsed.photo is False
    ):
        out["later"] = later_val

    # come_back
    cb = extracted.get("come_back")
    if (
        isinstance(cb, Mapping)
        and isinstance(cb.get("thought"), str)
        and cb["thought"].strip()
        and isinstance(cb.get("after_seconds"), int)
        and not isinstance(cb.get("after_seconds"), bool)
        and 5 <= cb["after_seconds"] <= 604800
    ):
        out["come_back"] = {
            "thought": cb["thought"].strip(),
            "after_seconds": cb["after_seconds"],
        }

    # waiting_for + wait
    wf = extracted.get("waiting_for")
    wt = extracted.get("wait")
    if isinstance(wf, str) and wf.strip():
        out["waiting_for"] = wf.strip()
        if isinstance(wt, Mapping):
            asec = wt.get("after_seconds")
            pbp = wt.get("pressure_bp", 4500)
            ibp = wt.get("importance_bp", 5500)
            if (
                isinstance(asec, int)
                and not isinstance(asec, bool)
                and 5 <= asec <= 86400
                and isinstance(pbp, int)
                and 0 <= pbp <= 10000
                and isinstance(ibp, int)
                and 0 <= ibp <= 10000
            ):
                out["wait"] = {
                    "after_seconds": asec,
                    "pressure_bp": pbp,
                    "importance_bp": ibp,
                }

    # affect (strictly validate against active_affect_heads)
    aff = extracted.get("affect")
    ahb = packet.get("appraisal_affect_hard_boundaries")
    heads = (
        ahb.get("active_affect_heads")
        if isinstance(ahb, Mapping) and isinstance(ahb.get("active_affect_heads"), list)
        else []
    )
    head_ids = {
        str(h.get("episode_id"))
        for h in heads
        if isinstance(h, Mapping) and isinstance(h.get("episode_id"), str)
    }
    if aff in {"open", "update", "resolve", "supersede"}:
        if aff == "open":
            comps = _sanitize_affect_components(extracted.get("components"), allow_component_id=False)
            if comps:
                out["affect"] = "open"
                out["components"] = comps
        elif aff == "resolve":
            ep_id = extracted.get("episode_id")
            rsum = extracted.get("resolution_summary")
            if (
                isinstance(ep_id, str)
                and ep_id in head_ids
                and isinstance(rsum, str)
                and rsum.strip()
            ):
                out["affect"] = "resolve"
                out["episode_id"] = ep_id
                out["resolution_summary"] = rsum.strip()
        elif aff in {"update", "supersede"}:
            ep_id = extracted.get("episode_id")
            comps = _sanitize_affect_components(
                extracted.get("components"), allow_component_id=(aff == "update")
            )
            if isinstance(ep_id, str) and ep_id in head_ids and comps:
                out["affect"] = aff
                out["episode_id"] = ep_id
                out["components"] = comps

    # keep_impression + stuck_with_me
    if extracted.get("keep_impression") is True:
        swm = extracted.get("stuck_with_me")
        if isinstance(swm, str) and swm.strip() and swm.strip() != parsed.my_state:
            out["keep_impression"] = True
            out["stuck_with_me"] = swm.strip()
            mbp = extracted.get("matters_bp")
            if isinstance(mbp, int) and not isinstance(mbp, bool) and 1 <= mbp <= 10000:
                out["matters_bp"] = mbp

    # relationship deltas (only complete triad)
    about_us = extracted.get("about_us")
    why_us = extracted.get("why_us")
    us_deltas = extracted.get("us_deltas")
    if isinstance(about_us, str) and about_us.strip() and isinstance(why_us, str) and why_us.strip():
        out["about_us"] = about_us.strip()
        out["why_us"] = why_us.strip()
        if isinstance(us_deltas, Mapping):
            valid_axes = {
                "trust_bp",
                "closeness_bp",
                "respect_bp",
                "reliability_bp",
                "mutuality_bp",
                "repair_confidence_bp",
            }
            clean_deltas = {
                k: max(-500, min(500, int(v)))
                for k, v in us_deltas.items()
                if k in valid_axes and isinstance(v, int) and not isinstance(v, bool)
            }
            if clean_deltas:
                out["us_deltas"] = clean_deltas

    hil = extracted.get("how_it_landed")
    if hil in {"fulfilled", "superseded", "still_pending", "uncertain"}:
        out["how_it_landed"] = hil

    li = extracted.get("life_intent")
    if (
        isinstance(li, Mapping)
        and isinstance(li.get("intention"), str)
        and li["intention"].strip()
        and isinstance(li.get("start_after_seconds"), int)
        and li["start_after_seconds"] >= 0
        and isinstance(li.get("duration_seconds"), int)
        and li["duration_seconds"] > 0
    ):
        clean_li: dict[str, object] = {
            "execution_scope": "self_directed",
            "intention": li["intention"].strip(),
            "start_after_seconds": li["start_after_seconds"],
            "duration_seconds": li["duration_seconds"],
            "importance_bp": (
                li["importance_bp"]
                if isinstance(li.get("importance_bp"), int) and 0 <= li["importance_bp"] <= 10000
                else 6000
            ),
        }
        if isinstance(li.get("location_ref"), str) and li["location_ref"].strip():
            clean_li["location_ref"] = li["location_ref"].strip()
        out["life_intent"] = clean_li

    pr = extracted.get("plan_response")
    if (
        isinstance(pr, Mapping)
        and pr.get("operation") in {"continue", "revise", "end"}
        and isinstance(pr.get("plan_id"), str)
        and pr["plan_id"].strip()
    ):
        out["plan_response"] = dict(pr)

    return out


def _sanitize_affect_components(
    raw_comps: object, *, allow_component_id: bool
) -> list[dict[str, object]]:
    if not isinstance(raw_comps, list):
        return []
    out: list[dict[str, object]] = []
    for item in raw_comps:
        if not isinstance(item, Mapping):
            continue
        dim = item.get("dimension")
        tbp = item.get("target_intensity_bp")
        if (
            dim in _VALID_AFFECT_DIMENSIONS
            and isinstance(tbp, int)
            and not isinstance(tbp, bool)
            and 500 <= tbp <= 10000
        ):
            comp: dict[str, object] = {"dimension": dim, "target_intensity_bp": tbp}
            cid = item.get("component_id")
            if allow_component_id and isinstance(cid, str) and cid.strip():
                comp["component_id"] = cid.strip()
            out.append(comp)
    return out


def _extract_allowed_npc_refs(packet: Mapping[str, object]) -> set[str]:
    allowed: set[str] = set()
    snap = packet.get("inner_life_snapshot")
    mats = snap.get("materials") if isinstance(snap, Mapping) else None
    if not isinstance(mats, Mapping):
        return allowed
    npc_entries = mats.get("protagonist_npc_relationships")
    if isinstance(npc_entries, list):
        for item in npc_entries:
            if isinstance(item, str):
                allowed.update(_NPC_REF_RE.findall(item))
            elif isinstance(item, Mapping):
                for key in ("subject_ref", "npc_ref"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip().startswith("npc:"):
                        allowed.add(val.strip())
    att_entries = mats.get("npc_observable_attitudes")
    if isinstance(att_entries, list):
        for item in att_entries:
            if isinstance(item, Mapping):
                val = item.get("npc_ref")
                if isinstance(val, str) and val.strip().startswith("npc:"):
                    allowed.add(val.strip())
    return allowed


def _sanitize_sidecar_intents(
    extracted: Mapping[str, object],
    parsed: ParsedNlFirstResponse,
    packet: Mapping[str, object],
    *,
    web_search_available: bool,
) -> dict[str, object]:
    sidecar: dict[str, object] = {}
    if web_search_available:
        # Mode B Way 1 (inline [上网查:...] tag alongside normal reply bubbles)
        if isinstance(parsed.web_search_query, str) and parsed.web_search_query.strip():
            sidecar["web_search_followup"] = {
                "query": parsed.web_search_query.strip()[:120],
                "after_seconds": 12,
            }
        # Mode B Way 2 (natural language in 【顺带打算】 extracted by Pass 2)
        elif parsed.intent_notes:
            ws = extracted.get("web_search_followup")
            if (
                isinstance(ws, Mapping)
                and isinstance(ws.get("query"), str)
                and ws["query"].strip()
            ):
                raw_sec = ws.get("after_seconds", 12)
                after_sec = (
                    max(5, min(180, raw_sec))
                    if isinstance(raw_sec, int) and not isinstance(raw_sec, bool)
                    else 12
                )
                sidecar["web_search_followup"] = {
                    "query": ws["query"].strip()[:120],
                    "after_seconds": after_sec,
                }
    if parsed.intent_notes:
        cn = extracted.get("contact_npc")
        if (
            isinstance(cn, Mapping)
            and isinstance(cn.get("npc_ref"), str)
            and isinstance(cn.get("intent"), str)
            and cn["intent"].strip()
        ):
            npc_ref = cn["npc_ref"].strip()
            allowed_npcs = _extract_allowed_npc_refs(packet)
            if npc_ref in allowed_npcs:
                sidecar["contact_npc"] = {
                    "npc_ref": npc_ref,
                    "intent": " ".join(cn["intent"].split()).strip()[:240],
                }
    return sidecar


_SAME_PREFIX_PASS2_EXTRACT_INSTRUCTION = (
    "【协议提取（静默结构化绑定，不改写上一条回复任何字）】\n"
    "请仅依据上文已提供的 `expression_hard_boundaries`、`citable_memory_shortcuts`、`appraisal_affect_hard_boundaries` 和上一条回复里的【QQ发出】与【顺带打算】，输出一个合法 JSON 对象：\n"
    '1. "world_claims": 数组。仅当【QQ发出】实际说出了具体外部事实、生活记录、个人习惯、共同经历或已完成通信时，为每条写出 {"claim_text":"<实际说出的具体事实>","scope":"<current_world|past_world|counterpart_history|shared_history|stable_identity>","source_refs":["<精确复制允许的Sxx或完整ref>"]}；纯感受、态度、公域文化常识、刚用手机联网搜到的公域新资料、玩笑戏仿或承接对方本轮消息原意一律写 []（严禁使用 subjective_or_hypothetical）。\n'
    '2. "ungrounded_claims": []。\n'
    "3. 仅当上一条回复存在非空【顺带打算】且明确表达了对应意图时，按需补充以下顶层可选字段（无则省略）：\n"
    "   - later (5..86400整数秒)\n"
    '   - come_back ({"thought":"...","after_seconds":5..604800})\n'
    '   - waiting_for (非空字符串) + wait ({"after_seconds":5..86400,"pressure_bp":0..10000,"importance_bp":0..10000})\n'
    '   - affect ("open"|"update"|"resolve"|"supersede") + 所需 episode_id / components / resolution_summary\n'
    "   - keep_impression (true) + stuck_with_me + matters_bp (1..10000)\n"
    "   - about_us + why_us + us_deltas (每轴 -500..500)\n"
    '   - how_it_landed ("fulfilled"|"superseded"|"still_pending"|"uncertain")\n'
    '   - life_intent ({"execution_scope":"self_directed","intention":"...","start_after_seconds":整数,"duration_seconds":整数,"importance_bp":0..10000})\n'
    '   - plan_response ({"operation":"continue"|"revise"|"end","plan_id":"..."})\n'
    '   - web_search_followup ({"query":"<待会儿要上网搜的词>","after_seconds":5..180})\n'
    '   - contact_npc ({"npc_ref":"<protagonist_npc_relationships中存在的精确npc:...>","intent":"<主动联系该NPC做什么>"})\n'
    "只输出这一个合法 JSON 对象，不要输出任何额外解释。"
)


async def extract_nl_first_slim_envelope(
    *,
    provider: object,
    parsed: ParsedNlFirstResponse,
    packet: Mapping[str, object],
    media_request_available: bool,
    strict_entailment: bool = True,
    same_prefix_messages: list[dict[str, str]] | None = None,
    raw_pass1: str | None = None,
    web_search_available: bool = False,
    sidecar_out: dict[str, object] | None = None,
) -> tuple[str, dict[str, object] | None]:
    """Run Pass 2 silent zero-temp extraction and wrap verbatim Pass 1 into slim4 outer JSON.

    Returns `(wrapped_outer_json_str, pass2_usage_raw_or_none)`.
    Never alters a single character of Pass 1's authored `my_state`, `my_stance`, or `messages`.
    """
    if parsed.kind == "recall":
        recall_inner = {
            "private_turn_state": {
                "contract": "private-turn-state.1",
                "inner_state_summary": (parsed.my_state or parsed.my_stance or "回忆核对中")[:480],
                "attended_source_refs": [],
            },
            "recall_request": {"query_text": parsed.recall_query or ""},
        }
        return (
            json.dumps(
                {
                    "result_kind": "recall",
                    "payload_json": json.dumps(
                        recall_inner, ensure_ascii=False, separators=(",", ":")
                    ),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            None,
        )

    # Zero-cost fast path for pure silent turns without extra intentions or photo
    advisories = (
        (packet.get("inner_life_snapshot") or {}).get("materials", {}).get("advisories")
        if isinstance(packet.get("inner_life_snapshot"), Mapping)
        else None
    )
    has_expectation_advisory = bool(advisories)
    if (
        not parsed.messages
        and not parsed.intent_notes
        and not parsed.web_search_query
        and parsed.photo is False
        and not has_expectation_advisory
    ):
        silent_inner: dict[str, object] = {
            "my_state": parsed.my_state,
            "my_stance": parsed.my_stance,
            "messages": [],
            "world_claims": [],
        }
        if media_request_available:
            silent_inner["photo"] = False
        return (
            json.dumps(
                {
                    "result_kind": "decision",
                    "payload_json": json.dumps(
                        silent_inner, ensure_ascii=False, separators=(",", ":")
                    ),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            None,
        )

    # Pass 2: zero-temp JSON extractor. When same_prefix_messages + raw_pass1 are supplied,
    # append directly to the exact same system + 28k user prefix for ~99% KV Cache reuse.
    if (
        isinstance(same_prefix_messages, list)
        and len(same_prefix_messages) >= 2
        and isinstance(raw_pass1, str)
        and raw_pass1.strip()
    ):
        p2_messages = [
            *same_prefix_messages,
            {"role": "assistant", "content": raw_pass1},
            {"role": "user", "content": _SAME_PREFIX_PASS2_EXTRACT_INSTRUCTION},
        ]
    else:
        compact_input = _build_pass2_compact_payload(packet, parsed)
        p2_messages = [
            {"role": "system", "content": PASS2_EXTRACTOR_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(compact_input, ensure_ascii=False, separators=(",", ":")),
            },
        ]

    p2_usage: dict[str, object] | None = None
    metered_json = getattr(provider, "complete_json_with_usage", None)
    if callable(metered_json):
        p2_raw, p2_usage_raw = await metered_json(p2_messages, temperature=0.0)
        if isinstance(p2_usage_raw, Mapping):
            p2_usage = dict(p2_usage_raw)
        elif hasattr(p2_usage_raw, "model_dump"):
            p2_usage = p2_usage_raw.model_dump(mode="json")
    else:
        complete_json = getattr(provider, "complete_json", None)
        p2_raw = await (
            complete_json(p2_messages, temperature=0.0)
            if callable(complete_json)
            else provider.complete(p2_messages, temperature=0.0)
        )

    cleaned_raw = p2_raw.strip() if isinstance(p2_raw, str) else ""
    if cleaned_raw.startswith("```"):
        lines = cleaned_raw.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            cleaned_raw = "\n".join(lines[1:-1]).strip()
    try:
        extracted = json.loads(cleaned_raw)
    except (TypeError, json.JSONDecodeError) as exc:
        logger.warning("nl_first pass2 extractor returned invalid JSON: %s", exc)
        extracted = {}
    if not isinstance(extracted, Mapping):
        extracted = {}

    raw_ungrounded = extracted.get("ungrounded_claims")
    ungrounded: tuple[str, ...] = tuple(
        str(item).strip()
        for item in (raw_ungrounded if isinstance(raw_ungrounded, list) else ())
        if isinstance(item, str) and item.strip()
    )
    if strict_entailment and ungrounded:
        raise NlFirstUngroundedClaimError(ungrounded)

    world_claims = _sanitize_world_claims(extracted.get("world_claims"), packet)
    optional_fields = _sanitize_optional_fields(extracted, parsed, packet)
    if sidecar_out is not None:
        sidecar_out.update(
            _sanitize_sidecar_intents(
                extracted,
                parsed,
                packet,
                web_search_available=web_search_available,
            )
        )

    merged_inner: dict[str, object] = {
        "my_state": parsed.my_state,
        "my_stance": parsed.my_stance,
        "messages": list(parsed.messages),
        "world_claims": world_claims,
        **optional_fields,
    }
    if media_request_available:
        merged_inner["photo"] = parsed.photo

    return (
        json.dumps(
            {
                "result_kind": "decision",
                "payload_json": json.dumps(
                    merged_inner, ensure_ascii=False, separators=(",", ":")
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        p2_usage,
    )


__all__ = [
    "NL_FIRST_PROMPT_VERSION",
    "NlFirstFormatError",
    "NlFirstUngroundedClaimError",
    "PASS2_EXTRACTOR_SYSTEM_PROMPT",
    "ParsedNlFirstResponse",
    "append_nl_first_correction",
    "conversation_nl_first_system_prompt",
    "extract_nl_first_slim_envelope",
    "parse_nl_first_response",
]
