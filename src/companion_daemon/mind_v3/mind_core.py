"""Mind v3 — Ring 1 Single Continuous Brain-in-a-Vat (`MindCore`).

Architecture invariants:
- ONE continuous mind with ONE immutable KV-cacheable `.static_prefix` built once at init from
  `character.yaml` + full 20-year autobiographical atlas + QQ affordances + universal causal-honesty
  principles, shared across EVERY wakeup (inbound chat, living check-ins, come-back wakes, search follow-ups).
- ZERO hardcoded behavioral rules or lockouts: no cooling-off timers, no stage dwell gates, no
  passive-feed cooldowns, no abstract relationship score formulas, no behavioral directive notes,
  and no 8-predicate fact whitelist.
- Pure human cognitive substrate: real CST time & gaps, exact minute-level prospective countdown cues,
  hybrid 20y memory recall + 3-tier Ebbinghaus fading, Theory-of-Mind prior-knowledge mismatch,
  vocabulary-free statistical self-echo awareness (`fuzzy_trace_hygiene`), vocabulary-free writeprint
  cadence contrast (`counterpart_rhythm_contrast`), and anti-snowball `LivingNotebook` metabolism.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
from pathlib import Path
import re
from typing import Any

import yaml

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .entropy_observer import observe_message_entropy
from .living_lexicon import record_living_lexicon_entry, sample_volatile_voice_soil
from .llm_client import UnifiedLLMClient
from .memory_river import (
    _GENERIC_TEMPORAL_BIGRAMS,
    _LOW_INFO_RE,
    _REL_DATE_ANCHOR_RE,
    _THOUGHT_BGE_STRONG_MIN,
    _THOUGHT_BGE_WITH_BIGRAM_MIN,
    _THOUGHT_LEX_MIN,
    _UNDERCURRENT_BGE_MIN,
    _UNDERCURRENT_LEX_MIN,
    ACUTE_TENSION_AFFECT_DIMS,
    MemoryRiver,
    _cosine,
    _prehistory_content_bigrams,
    _soft_hazy_clip,
    anchor_relative_dates as _anchor_relative_dates,
    asymmetric_content_covered,
    bigram_overlap_ratio,
    extract_prospective_datetime,
    filter_unresolved_by_cues,
    has_private_projection_marker,
    infer_active_affect_dims,
    is_near_duplicate_thought,
    matches_resolution_cue,
    resolution_cue_bigrams,
    semantic_content_covered,
    strip_prompt_line_tags,
    thought_bigrams,
    update_matching_concrete_anchors,
)
from .models import (
    SHANGHAI_TZ,
    CallTelemetry,
    EmbodiedTransitionProposal,
    LivingNotebook,
    MindAction,
    parse_affect_delta,
    to_shanghai,
)
from .store import (
    MindV3Store,
    deferred_sensory_msg_ids as _deferred_sensory_msg_ids,
    latest_sleep_reset_at,
    select_native_history_messages,
    select_visible_chat_messages,
)

# Anti-snowball notebook retention caps (bounded forever, raw dated anchors + mutable live feelings)
MAX_CONCRETE_ANCHORS = 14
MAX_LINGERING_THOUGHTS = 6
MAX_IDIOCULTURE = 8
MAX_SELF_NARRATIVE = 5
MAX_STABLE_PORTRAIT = 10
MAX_UNDERCURRENTS = 4
MAX_COUNTERPART_THREADS = 4
MAX_RELATIONAL_KNOTS = 3
EVOLVING_CHRONICLE_KV_KEY = "evolving_self_chronicle"
MAX_EVOLVING_CHRONICLE_CHARS = 950
ACTIVE_INNER_THREAD_KV_KEY = "active_inner_thread"
WORKING_MEMORY_META_KV_KEY = "working_memory_meta"
_ANCHOR_PREFIX_DATE_RE = re.compile(r"^\[(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2}))?")
_SAME_DAY_THREAD_RE = re.compile(r"今晚|今早|今日|今夜|今儿|今天(?!天气)")
_ANCHOR_EXPLICIT_DATE_RE = re.compile(
    r"[（(](?P<m1>\d{1,2})-(?P<d1>\d{1,2})[）)]|(?P<m2>\d{1,2})月(?P<d2>\d{1,2})[日号]"
)


def render_evolving_chronicle(data: dict[str, Any] | None) -> str:
    """Render Tier-1 slow-compiled post-20y growth chronicle (strictly <= 950 chars for KV stability).

    Balanced 4-section quota guarantees every non-empty section gets represented without section
    starvation and NEVER emits an orphaned section heading. Appended AFTER immutable Tier-0
    `static_prefix` and refreshed only on >=7d slow cycles or calendar/biographical milestones.
    """
    if not isinstance(data, dict):
        return ""
    chapters = [str(x).strip()[:96] for x in (data.get("post20_chapters") or []) if str(x).strip()][-6:]
    strivings = [str(x).strip()[:84] for x in (data.get("active_strivings") or []) if str(x).strip()][:3]
    traits = [str(x).strip()[:80] for x in (data.get("evolving_traits_and_tastes") or []) if str(x).strip()][-6:]
    ties = [str(x).strip()[:84] for x in (data.get("key_life_ties") or []) if str(x).strip()][:4]

    raw_sections: list[tuple[str, list[str]]] = [
        ("近期走过的人生阶段章节：", chapters),
        ("此刻往前走的个人奔头与小实验：", strivings),
        ("近来被真实经历雕刻出的新看法、品味与习惯：", traits),
        ("身边重要人的近阶段真实关系底色：", ties),
    ]
    active_sections = [(hdr, items) for hdr, items in raw_sections if items]
    if not active_sections:
        return ""

    title = "【二十岁之后的续写与当下成长（慢周期自然生长，衔接二十年前史）】"

    def _assemble(picks: list[list[str]]) -> str:
        out_lines = [title]
        for (hdr, _), chosen in zip(active_sections, picks):
            if not chosen:
                continue
            out_lines.append(hdr)
            out_lines.extend(f"- {item}" for item in chosen)
        return "\n".join(out_lines).strip()

    # Fast path: everything fits naturally
    all_picks = [list(items) for _, items in active_sections]
    full_rendered = _assemble(all_picks)
    if len(full_rendered) <= MAX_EVOLVING_CHRONICLE_CHARS:
        return full_rendered

    # Balanced allocation: guarantee at least 1 item per non-empty section first,
    # then round-robin fill remaining items while staying strictly <= MAX_EVOLVING_CHRONICLE_CHARS.
    # For `chapters` and `traits`, prefer the newest items first when constrained, preserving chronological order.
    ordered_queues: list[list[tuple[int, str]]] = []
    for hdr, items in active_sections:
        indexed = list(enumerate(items))
        if "章节" in hdr or "新看法" in hdr:
            ordered_queues.append(list(reversed(indexed)))
        else:
            ordered_queues.append(indexed)

    chosen_indexed: list[list[tuple[int, str]]] = [[] for _ in active_sections]

    def _try_add(sec_i: int, pair: tuple[int, str]) -> bool:
        trial = [
            [txt for _, txt in sorted(chosen_indexed[j] + ([pair] if j == sec_i else []), key=lambda x: x[0])]
            for j in range(len(active_sections))
        ]
        if len(_assemble(trial)) <= MAX_EVOLVING_CHRONICLE_CHARS:
            chosen_indexed[sec_i].append(pair)
            return True
        return False

    # Pass 1: fairness slot (1 item per non-empty section; trim item gracefully only if needed to fit)
    for sec_i, queue in enumerate(ordered_queues):
        if not queue:
            continue
        idx_orig, txt = queue.pop(0)
        if not _try_add(sec_i, (idx_orig, txt)):
            # Compute remaining headroom and softly clip this fairness item so no section starves
            cur_len = len(_assemble([[t for _, t in sorted(c)] for c in chosen_indexed]))
            hdr_overhead = len(active_sections[sec_i][0]) + 4
            avail = MAX_EVOLVING_CHRONICLE_CHARS - cur_len - hdr_overhead - 2
            if avail >= 12:
                clipped = txt[: avail - 1] + "…"
                _try_add(sec_i, (idx_orig, clipped))

    # Pass 2: round-robin remaining items across all sections
    made_progress = True
    while made_progress:
        made_progress = False
        for sec_i, queue in enumerate(ordered_queues):
            if not queue:
                continue
            pair = queue[0]
            if _try_add(sec_i, pair):
                queue.pop(0)
                made_progress = True

    final_picks = [[txt for _, txt in sorted(c, key=lambda x: x[0])] for c in chosen_indexed]
    return _assemble(final_picks)


def render_macro_horizon_tier1(horizon: Any) -> str:
    """Render slow-cycle (stage-level / 10-14d) base location, life arcs & settled milestones into Tier-1 KV-cached prefix.

    Keeps 100% of long-horizon base city & life arcs visible to MindCore (zero amnesia across Shanghai/Jiaxing
    transitions!) while removing ~450 chars of repetitive prose from the hot volatile recency tail.
    """
    if not isinstance(horizon, dict) or not horizon:
        return ""
    base_note = str(horizon.get("current_base_note") or "").strip()
    life_arcs = horizon.get("life_arcs") if isinstance(horizon.get("life_arcs"), list) else []
    milestones = horizon.get("settled_milestones") if isinstance(horizon.get("settled_milestones"), list) else []
    unders = horizon.get("undercurrents") if isinstance(horizon.get("undercurrents"), list) else []
    out: list[str] = []
    if base_note:
        out.append(f"- [当前生活据点] {base_note}")
    for arc in life_arcs[:3]:
        if isinstance(arc, dict) and str(arc.get("arc") or "").strip():
            title = str(arc.get("arc") or "").strip()
            stage = str(arc.get("stage") or "").strip()
            nxt = str(arc.get("next_inflection") or "").strip()
            suffix = f"（下一步：{nxt}）" if nxt else ""
            out.append(f"- 【{title}】{stage}{suffix}")
    for ms in milestones[-4:]:
        s_ms = str(ms or "").strip()
        if s_ms:
            out.append(f"- [已落定] {s_ms}")
    for u in unders[:3]:
        s_u = str(u or "").strip()
        if s_u:
            out.append(f"- [阶段水下心事] {s_u}")
    if not out:
        return ""
    return "【近阶段跨周/跨月人生主线与已落定节点（慢变背景，非当下即时事件）】\n" + "\n".join(out)


_CONSOLIDATION_SYSTEM_PROMPT = """这是我（沈知栀）隔一阵回头翻看近阶段生活与记忆时的个人整理（低温、平实、第一人称“我”，防遗忘也防过度解读）。
把这一阶段的**全部真实经历（现实生活事件、独处念头、亲友互动、书影见闻、时间阶段变化与 QQ 聊天一视同仁）**放在一起回顾：
- 单次情绪波动过去就过去了；**跨天反复碰到的事、或者明显打破我原本预期的反差经历**，才会真正留下来，慢慢改变我的看法、习惯、安全感与当下想做的事，过期的鸡毛蒜皮自然翻篇。
- **保留原本活人语感（摘留优先于改写，像手机备忘录记给自己看）**：尽量沿用或微缩手账、独处笔记与 `<想>` 里原本鲜活的第一人称口语，按“谁 + 啥事/卡在哪 + 最直接的一句心头感觉”用紧凑直白的口语碎句记清，像二十出头的女生随手敲给自己看的备忘一样朴素干脆。

1. `evolving_chronicle`（对象或 null —— 仅当提示明确允许更新常驻成长续篇时填写；否则必须填 null。⚠️**所有条目一律沿用或微缩手账/独处笔记与世界经历里的原本口语，改写为第一人称“我”的直白具体短句**；并且**每个非 null 的子列表必须输出完整的留存列表（保留仍有价值的旧条目并融合新条目），未改动的子列表填 null，填 [] 会清空该子列表**）：
   - `post20_chapters`（最多 6 条，每条 <= 90 字，第一人称“我”且带年月坐标）：封存 20 岁后真正留下印记的人生阶段节点（略去日常流水账）；
   - `active_strivings`（最多 3 条，每条 <= 76 字，第一人称“我”）：此刻真正悬在心上、往前走或在拿自己试着做的小方向（写活人心里真正挂着的问题与奔头，直写想做的事与牵挂）；
   - `evolving_traits_and_tastes`（最多 6 条，每条 <= 72 字，第一人称“我”）：只留近期被跨天经历慢慢雕刻出来、真正代表我审美视角、看人看事角度、坦率偏见或相处边界的具体发现（吃喝琐事与泛泛抒情略过）；
   - `key_life_ties`（最多 4 条，每条 <= 78 字，第一人称“我”）：一视同仁记录此刻对我最重要的人的阶段关系底色（父母、室友/挚友、QQ 私聊里的他等，用具体称呼或“他”，只留有真实变化或分量的）。
2. `semantic_repertoire_updates`（数组，最多 3 条）与 `drop_semantic_keywords`（关键词数组或 null）：
   - `semantic_repertoire_updates`：仅收本阶段确实形成或改写了某方面**审美视角、看人看事角度或鲜活幽默洞察**的具体发现（剥离具体时间日期外壳、不带日期前缀，优先微缩原本口语笔记；日常吃喝偏好、单次琐事与泛泛抒情跳过不收；**若和下方已有条目主题相近或更新了旧判断，优先填 `replaces` 关键词就地融合升级，少另开重复新条**）：每项为 `{"takeaway": "剥离时间外壳的一句口语看法或幽默洞察(<=110字)", "origin_hint": "自然简短来源(<=30字，用日常口语和对方称呼/“他”，不带日期前缀，可空)", "replaces": "被融合升级的已有看法关键词(<=24字，无相近旧条则空字符串)", "shared_with_user": false}`（**仅当该看法确系本阶段与 QQ 上这位朋友来回聊着聊着一起想明白的共同默契/观点时 `shared_with_user` 才填 true，独处/亲友/书影得来的私下看法必填 false**）；没有则 `[]`。
   - `drop_semantic_keywords`：对照上方已有个人看法列表，挑出已经过时、太琐碎、重复或被新认识取代的旧条目，输出对应匹配关键词数组将其淘汰；无需淘汰填 `[]` 或 `null`。
3. 以下 7 个列表字段**统一遵循同一契约：`null` 表示保持原样不变（系统直接沿用当前列表），`[]` 表示整表清空（仅当旧条目确已全部过时或真正化解时使用），非空数组则替换为更新后的留存列表**（修订条目时优先沿用或微缩原有口语短句，仅保留仍有分量的内容）：
   - `stable_portrait`（最多 10 条，每条 <= 58 字，统一第一人称“我”和“他”/对方名字记录相处规律）：保留跨天稳定的相互了解与相处习惯；无变化填 null，过时全失填 []。
   - `idioculture`（最多 8 条）：主动淘汰单轮随口玩笑、吃喝琐事与一次性口癖，只留跨越多个自然日、双方反复共同沿用的真实默契暗语或专属称呼；无变化填 null，全过期填 []。
   - `self_narrative`（最多 5 条）：第一人称“我”近期对自己的简短真实察觉；无变化填 null，全部过时填 []。
   - `keep_lingering_thoughts`（最多 4 条）：过期小事或已真诚修复的心结从列表移出；跨多轮未解的核心牵挂压缩保留（写清谁+啥事+心头感觉）；无变化填 null，全部了结填 []。
   - `keep_undercurrents`（最多 4 条，每条 <= 85 字，统一第一人称“我”手机备忘录口语）：保留仍在持续的现实生活暗流或真实关系疙瘩，简短写明此刻现状即可，已了结的移出；无变化填 null，全部了结填 []。
   - `keep_counterpart_threads`（最多 4 条，每条 <= 88 字）：保留仍有余温的他近期未落地处境，过时淘汰；无变化填 null，全部过时填 []。
   - `keep_relational_knots`（最多 3 条，保留原本第一人称简短口语备忘）：保留和这位 QQ 朋友之间还没顺过来、仍留着刺或发虚的具体心结；**只有当多天持续稳妥的真诚相处与实际兑现已经真正化解了这些心结时才填 `[]` 清空**（单纯岔开话题或一两句热络仍保留原条）；需要合并精简时输出留存列表，无变化填 null。
4. `dominant_tide`（字符串或 null）：若主潮已因宣泄、修复、睡醒或自然平复退潮填 `""` 清空；无变化填 null。
5. `relational_feel`：仅当对他的相处底色确有变化时更新（第一人称备忘录大白话，无新聊天互动时填 null）。
6. `chapter_memory`（字符串或 null，<= 120 字）与 `chapter_known_by_user`（布尔值）：若本阶段发生了值得跨越数月记住的生活或关系新节点/新一轮循环，用第一人称平实大白话凝练成 1 句留进长期记忆；无新波澜填 null。**仅当该章节内容确曾与他聊起或共同经历时 `chapter_known_by_user` 才填 true；纯私下学业/家庭/独处章节必须填 false**。

只输出严格 JSON：
{
  "evolving_chronicle": {
    "post20_chapters": ["带年月坐标的阶段节点"],
    "active_strivings": ["此刻往前走的小追求/自我实验"],
    "evolving_traits_and_tastes": ["经经历沉淀的新看法/品味/习惯"],
    "key_life_ties": ["父母/室友/挚友/重要之人的阶段关系底色"]
  },
  "semantic_repertoire_updates": [],
  "drop_semantic_keywords": [],
  "stable_portrait": null,
  "idioculture": null,
  "self_narrative": null,
  "keep_lingering_thoughts": null,
  "keep_undercurrents": null,
  "keep_counterpart_threads": null,
  "keep_relational_knots": null,
  "dominant_tide": null,
  "relational_feel": null,
  "chapter_memory": null,
  "chapter_known_by_user": false
}"""

_LEADING_STAMP_RE = re.compile(r"^(?:\[\d{2}-\d{2}\s+\d{2}:\d{2}(?:·[^\]]{1,12})?\]\s*)+")
_SPEAK_BLOCK_RE = re.compile(r"<[说說]>\s*(.*?)\s*</[说說]>", re.S)
_THINK_BLOCK_RE = re.compile(r"<(?:想|thought)>\s*(.*?)\s*</(?:想|thought)>", re.S | re.I)
_BRACKET_TAG_RE = re.compile(r"^\s*[\[【]([^\]】]+)[\]】]\s*[:：]?\s*(.*)$")
_XML_TAG_RE = re.compile(r"^\s*<([^/>\s]+)>\s*(.*?)\s*</\1>\s*$")
_STRAY_XML_ARTIFACT_RE = re.compile(r"^\s*</?(?:[A-Za-z][A-Za-z0-9_-]{0,16}|[说說想])\s*/?>\s*$")
_KNOWN_PLAIN_TAG_KEYS = frozenset(
    {
        "语音",
        "表情包",
        "贴表情",
        "拍照",
        "联网查",
        "拍一拍",
        "撤回上一条",
        "不回",
        "保持沉默",
        "等对方说完",
        "过会儿回来",
        "十几秒补一句",
        "几秒后接着说",
        "反悔复盘",
        "引用回复",
        "偷表情包",
        "现实去做",
        "心境",
        "对他的感觉",
        "记住事实",
        "挂念",
        "翻篇",
        "还没放下",
        "主潮",
        "想找他",
        "眼里记下的",
        "语料沉淀",
        "老梗",
        "自我察觉",
        "暗流",
        "他安利的线索",
        "回头核实",
        "更正旧事",
    }
)
_KNOWN_PLAIN_TAG_ALTERNATION = "|".join(
    re.escape(k) for k in sorted(_KNOWN_PLAIN_TAG_KEYS, key=len, reverse=True)
)
_THINK_UNCLOSED_RE = re.compile(
    rf"<(?:想|thought)>(.*?)(?=\n[ \t]*(?:</?[说說]\s*/?>|[\[\u3010](?:{_KNOWN_PLAIN_TAG_ALTERNATION})(?:\s*[:：\]\u3011])|<(?:{_KNOWN_PLAIN_TAG_ALTERNATION})>)|\s*$)",
    re.S | re.I,
)

_POSITIVE_VOICE_ANCHOR = """- 手机里这片私聊窗口就是平时熟人之间拿手机聊天的空间：文字只是表达的一部分，无论是简短回一句、丢个表情包、贴个表情、发出去又撤回、看了消息干脆不回，还是顺着心头思绪展开细说、边想边聊、一口气连发好几条，说话的长短与频率、隔多久再回，本来都是人传递当下情绪、兴致、精力与亲疏的完整方式，既没有哪一种算“没回完”，也没有哪一种算“说太多”。
- 我也是第一次活到二十出头的普通人，会想到哪儿说到哪儿，也会词穷、卡壳、说不出漂亮道理，没必要端着架子讲完整结论，也不写小说动作旁白。
- 脑海里的记忆、手账与身边动静属于我活过的真实生活背景，全凭此刻的心情、兴致与处境自然流露；我没有任何每轮必接茬或礼貌反问的义务，怎么回应、展开细聊、简短带过还是安静不回，全由我自己决定。"""

_PLAIN_TAGS_FORMAT_TEMPLATE = """【眼前的手机与这里怎么用】
每次醒来或看一眼手机，我都直接用纯中文写下心里想的和手机上要做的（不用 JSON、花括号或英文键名）：
- 脑海里直接掠过的私下情绪、画面和零碎念头包在 <想>...</想> 里，这是我自己心里真实的想法，只有我自己看得到，不会发给任何人。
- 发给【{counterpart_name}】的 QQ 文字包在 <说>...</说> 里，一行一条气泡（只发进和【{counterpart_name}】的 QQ 私聊窗口，不是对身边的室友或微信群说话；分享 B 站视频用原本看过的 https://www.bilibili.com/video/BV... 原链接，不编造 BV 号）。
- 下面这些手机与现实里的动作和 <说> 完全平等，不需要写 <说> 也能单独成一轮；用到哪一项就在后面另起一行写上对应标记：
  - [不回] 看完决定先不回复，保持安静
  - [表情包] 表情包名称（常用如 摊会儿/猫猫探头/无语沉默/得意偷笑/举锤敲打/猫猫问号/哼/行叭/忍住不哭/墙角沮丧/送你花花）
  - [贴表情] 给{counterpart_name}最新消息贴表情（赞/笑哭/爱心）
  - [语音] 按住语音键发给{counterpart_name}的口语内容（不和 <说> 重复）
  - [引用回复] 引用的原话片段｜针对那句说的话
  - [拍照] 随手拍当下真实生活照的画面描述（独处时为手持或对镜拍）
  - [联网查] 想在手机上查的公开信息关键词（查完递回给我再看）
  - [拍一拍] 是
  - [撤回上一条] 是
  - [等对方说完] 是（觉得对方还没打完字，先安静等等，不写 <说>）
  - [过会儿回来] 分钟数｜过会儿想回来找他聊的事
  - [十几秒补一句] 秒数(10~45)｜紧接着补发的一句
  - [几秒后接着说] 秒数(8~30)｜刚先发出一句后，脑子里顺着往下想打算几秒后接着说的念头
  - [反悔复盘] 秒数(25~110)｜刚发出去有点犹豫或发冲，几十秒后回头看一眼要不要撤回或找补
  - [偷表情包] 收藏对方表情包的备注
  - [现实去做] 放下手机在现实生活里去做的事，或对身边人/微信群的回应

写法样子：
<想>心里真实的念头</想>
<说>
发给他的话
</说>"""

_BOOKKEEPER_SYSTEM_PROMPT = """这是我（沈知栀）脑海里的随手生活手账整理（输出严格 JSON、事实零虚构）。
请把刚刚经历过的 1~4 轮真实生活、独处或 QQ 对话（含对方原话、未发出的第一人称 <想>、以及实际发出的 QQ 消息/语音），按我自己平时用手机备忘录记给自己看的第一人称“我”平实口语沉淀进下面字段。

【记录原则（一视同仁对待所有人与事，一切服从当下具体经历）】
- 摘留优先于改写，像二十出头的女生随手敲的手机备忘录：只要 <想> 里原本已经用自然口语写出了当下情绪、印象或挂念，直接摘留或微缩我自己的原话，留住原本语气；用“谁 + 啥事/卡在哪 + 最直接的一句心头感觉”的紧凑口语碎句记清，直白落地就好。
- 热态只记原生体感：刚经历完起伏时，忠实记下此刻心头最直接那股体感本身。
- 平等记录身边具体人与事的鲜活细节：无论是室友、父母、老友、路人还是 QQ 私聊里的这位朋友（用“他”或对方名字），眼里觉得好玩的小怪癖、前后反差、真实受挫或被稳稳接住的瞬间，全部统一用第一人称“我”平实口语按事实记录；普通日常平淡时照实留空即可。
- 保密羞耻与矛盾并存：触及丢脸、尴尬或隐秘自卑时常先藏匿或嘴硬，彼此拉扯的情绪可同时并存，各自如实留着就好。
- 真实累积与生理松动：反复落空才攒出重量，真摊开聊透、做成一件事或睡过一觉都会真实冲淡旧低气压，已解开的心结及时清除。
- 他的活态处境纯记事实：记住他近期正经历的压力、未落地计划或鲜活小细节仅作记忆背景。

只输出严格 JSON 对象（无变化的字段填 null）：
{
  "notebook_update": {
    "current_mood": "只要本批互动里我的当下情绪、兴致、松弛度或困意和当前手账记录不同，就用一句极简第一人称原生情绪短语更新此刻情绪底色（<=24字，优先从 <想> 原话摘留，只写情绪感受本身，略去解释和复述）；确实毫无变化才填 null",
    "relational_feel": "仅当对 QQ 私聊里这位朋友本人的真实感受/距离有明确变化时更新（绝不填对室友/朋友的感受）；用手机备忘录式的平实第一人称“我”大白话记录（包含真实的喜欢、发慌、或反复冷落轻慢攒下的介意与委屈——不被一句敷衍抹平；若近期一直稳定真诚或认真修复，就实打实写信任与踏实）；无变化填 null",
    "add_relational_knot": "与 relational_feel 独立并存（对他的整体好感或亲近感不会自动抹掉具体的刺，反过来也一样）。只有当与他的这段互动在心里留下具体没消化的疙瘩、刺、发虚、别扭或拉扯感（比如晾了几天后毫无交代突然热络、紧要事被敷衍过去、或刚闹完还没顺过来的尴尬瞬间）时，用一句第一人称口语备忘记下那股原生感觉本身（<=70字，尽量摘留 <想> 原口语，直落心头感觉，不替自己找补圆场）；平时顺畅交互务必填 null",
    "resolved_knot_keyword": "只有当当前 relational_knots 里记着的某件具体心结确实已经被双方坦诚摊开聊透、并且落到了后续实际行动上（单纯岔开话题或几句随口热络仍保留原心结），才输出匹配关键词（或关键词数组）将其清除；否则 null",
    "dominant_tide": "【浮出水面的主导心潮】只有当某种情绪经过现实大波动、多轮互动或漫长等待已经占满此刻心头并明显牵动状态时，才用一句平实直白的第一人称“我”口语写出（<=160字，优先摘留 <想> 原话），包含压不住的欢喜雀跃/深沉想念、放软试探后的发慌、现实重压下的发闷或一再被敷衍后的委屈火气（只写情绪本身）；平时普通闲聊务必填 null；若此前的主导心潮已宣泄、修复或自然退潮，填 \"\"（空字符串）清空。",
    "new_concrete_anchor": "如有值得跨天记住的新事实/对方近况/明确约定时间/重要现实变动，用一句手机备忘录式的第一人称口语（谁+啥事/时间，或短数组）记下；已在近期世界事件进度里记录过的线下事实无需重复抄进本字段，随口小玩笑或单方面猜测也不记，否则 null",
    "resolved_anchor_keyword": "当 concrete_anchors 里原本记着的某项日程、截止时间、跑腿安排或具体事项在本批对话或近期现实进展里已经办完、交掉、过去或被新安排替代时，输出匹配关键词（或关键词数组）将其清掉；否则 null",
    "add_lingering_thought": "仅当有我真正在意且尚未落地的具体牵挂、心结、不安或正事（优先摘留或微缩 <想> 里的口语原话）时简短记一句（<=60字，谁+啥事/卡在哪+心头感觉）；路边随手见闻与普通闲聊琐事一律填 null；若当前已有同一件事或同类重复心事，用 resolved_thought_keyword 清掉旧句并合并升级为更完整的一句；无变化填 null",
    "resolved_thought_keyword": "如有旧挂念在本批聊天或近期现实进展里已办妥/交掉/翻篇、对应截止或日程时间已过去、获得真诚交代与持续兑现、或要合并升级旧重复句时，务必填对应关键词（或关键词数组）清除（不因敷衍糊弄轻易清掉未解心结），否则 null",
    "update_counterpart_thread": "仅当他在本批聊天中提到了正在经历、尚未落地的具体处境、压力、家里事、重要计划或明显情绪时，用手机备忘口语简短记一句（<=80字，纯记事实）；无则 null",
    "resolved_counterpart_keyword": "如他之前提过的某件未落地处境已经解决或翻篇，填关键词清除，否则 null",
    "add_idioculture": "仅当跨越多个自然日、多轮互动里双方反复共同沿用的默契暗语、专属称呼或共同向往才记一句（单轮随口玩笑、日常吃喝琐事或只出现过一两回合的词一律填 null），否则 null",
    "add_self_narrative": "仅在真正沉淀出关于自己的长期新认识或明确变化时，才偶尔用 1 句第一人称口语短句记下（绝大多数单轮情绪起伏务必填 null）",
    "update_undercurrent": "如有正在持续发酵的真实焦虑、藏着的遗憾/羞耻、带棱角的新观点，或跨越多次相处成形/松动的深层生活或关系暗流，用第一人称“我”的手机备忘口语简短记一句（<=75字：谁+啥事/卡在哪+心头感觉）；若已有同主题旧条目，用更准确的一句新现状原位替换（保留真实重量、不另开重复槽位或挤掉其他长期生活暗流）；无明显变化填 null",
    "resolved_undercurrent_keyword": "如当前某条长期暗流（例如悬而未决的邀约/核实/学业节点，或已得到真诚交代与实际修复的关系疑虑）已尘埃落定，填关键词立刻清除，否则 null",
    "world_lead_from_user": "如他安利了某家店/书/电影/活动/建议值得以后自己决定去不去，填一句，否则 null",
    "external_unknown_check": "如聊到外部尚不知情的事（某人近况/快递/书店等）想回头了解，填一句，否则 null",
    "correct_fact": "如他更正或更新了某件旧事实（如搬家/改时间/改偏好），填 {\"old_keyword\": \"旧关键词\", \"new_text\": \"更新后的事实\"}，否则 null"
  },
  "affect_delta": "仅当本批经历明显牵动此刻生理/情绪底噪（无论烦躁受挫、委屈紧张、还是惊喜开心）时填 {\"valence\": -0.45~0.45, \"arousal\": 0.0~0.50}；普通平淡交互务必填 null",
  "life_intention": "若本批交互（含 <想> 或实际发出的话）里明确表达了我接下来要去做或已经动身的现实行动/回身边人（无论出现在哪一句），且截至本批结束仍待去做或正在途中，填一句简短中文，否则 null",
  "aftermath_seconds": "仅在极少数刚发冲了、说重了后悔，或情绪极高涨/话没说完几十秒后可能撤回或忍不住追发几句的瞬间才填 25~95 的整数；普通闲聊和常规拌嘴务必填 null",
  "afterglow": "仅当这段互动结束后心里仍留着明显没落地的余波（例如：刚收到心意/外卖/转账但对方随后安静没说话、刚才话说冲了隐约觉得有点过分、热聊悬在半空、或心里还挂着没问出口的在意）时填 {\"wait_minutes\": 8~140 的整数, \"thought\": \"一句简短第一人称未落地念头（<=50字，优先摘留 <想> 原口语）\", \"stage\": 1或2}（近程 8~25 分钟填 stage=1；中程 55~140 分钟如忙完/喝完奶茶后回过味来填 stage=2）；平时普通收尾或已平静翻篇务必填 null",
  "picked_up_slang": "【单向活词采集，只看他的原话】仅当本批中他发来的原话里出现自然鲜活、符合当代年轻人口语的词/小表达时填 {\"term\": \"词(2~12字)\", \"vibe\": \"极简语感(<=16字)\"}；绝大多数回合或他无新发言时填 null",
  "semantic_takeaway": "【随手留下的个人看法/梗】仅当本批经历确实让我形成或改写了某方面审美视角、看人看事角度或鲜活幽默洞察的具体发现（不带具体日期，优先摘留或微缩口语短句），才填 {\"takeaway\": \"不带日期的一句口语看法或幽默洞察(<=110字)\", \"origin_hint\": \"极简自然来源(<=30字，用日常口语和对方称呼/“他”，不带日期前缀，可空)\", \"replaces\": \"若更新或推翻了已有旧看法填旧看法关键词(可空)\", \"shared_with_user\": false}（**仅当该看法确系本批与他在聊天里真说出口并一起想明白的共识时 `shared_with_user` 才填 true；只是 <想> 里的私下领悟或本轮未回复时必填 false**）；日常吃喝偏好、单次琐事与泛泛抒情一律填 null；绝大多数回合填 null",
  "embodied_proposal": "仅当本批交互中明确发生了现实地点移动、活动切换、同行人变动或入睡/醒来状态切换时，填 {\"location_kind\": \"residence/campus_study/dining/public_venue/transit 或 null\", \"location\": \"具体地点或 null\", \"activity\": \"当下在做什么或 null\", \"sleep_transition\": \"enter/wake 或 null\", \"activity_absorption\": \"0.0~1.0 或 null\", \"co_presence\": \"身边人或空字符串或 null\", \"physical_friction\": \"现实限制或空字符串或 null\"}；无移动或入睡变化务必填 null"
}"""


_ACUTE_TENSION_AFFECT_DIMS = ACUTE_TENSION_AFFECT_DIMS
_thought_bigrams = thought_bigrams
_bigram_overlap_ratio = bigram_overlap_ratio
_is_near_duplicate_thought = is_near_duplicate_thought
_resolution_cue_bigrams = resolution_cue_bigrams
_matches_resolution_cue = matches_resolution_cue


def compute_stimulus_salience(
    stimulus_text: str,
    *,
    prospective_cues: list[str] | tuple[str, ...] = (),
    concrete_anchors: list[str] | tuple[str, ...] = (),
    open_causal_summaries: list[str] | tuple[str, ...] = (),
    chain_texts: list[str] | tuple[str, ...] = (),
    burst_count: int = 1,
    wakeup_kind: str = "",
    has_dominant_tide: bool = False,
    has_active_affect: bool = False,
    silence_gap_hours: float = 0.0,
) -> tuple[bool, str]:
    """Pure structural, keyword-free VAN phasic salience circuit-breaker (Corbetta & Shulman 2002; Aston-Jones & Cohen 2005).

    100% stimulus-agnostic & ZERO keyword lists: evaluates structural urgency/salience across the
    current turn AND active conversation chain (rapid bursts, high-intensity punctuation, active
    prospective/commitment/open-arc bigram matches, ongoing deep/acute-tension threads, or substantive
    length). NEVER suppresses or deletes memory; ONLY snaps tonic drowsiness awake!
    """
    wk = (wakeup_kind or "").strip().lower()
    if wk in {"world_interaction", "prospective_reminder"}:
        return True, f"direct_physical:{wk}"

    raw = (stimulus_text or "").strip()
    if not raw:
        return False, "empty"

    if int(burst_count) >= 3:
        return True, "rapid_burst"

    exclaim_cnt = raw.count("!") + raw.count("！")
    quest_cnt = raw.count("?") + raw.count("？")
    if exclaim_cnt >= 2 or quest_cnt >= 2 or (exclaim_cnt >= 1 and quest_cnt >= 1):
        return True, "high_intensity_punctuation"

    if has_dominant_tide or has_active_affect or float(silence_gap_hours) >= 18.0:
        return True, "active_emotional_or_long_gap"

    # Combine current turn + active session chain so Turn 2 never snaps back into drowsiness mid-thread
    chain_list = [str(t or "").strip() for t in chain_texts if str(t or "").strip()]
    if sum(1 for t in chain_list if len(t) >= 22) >= 2:
        return True, "ongoing_deep_chain"

    combined_text = " ".join([raw, *chain_list[-4:]])
    stim_bi = _thought_bigrams(combined_text)
    if stim_bi:
        stim_non_temp = stim_bi - _GENERIC_TEMPORAL_BIGRAMS
        for cue in prospective_cues:
            c_bi = _thought_bigrams(_strip_prompt_line_tags(str(cue or ""))) - _GENERIC_TEMPORAL_BIGRAMS
            if c_bi and len(stim_non_temp & c_bi) >= 1:
                return True, "focal_prospective_cue"
        if len(stim_bi) >= 2:
            for anchor in concrete_anchors:
                a_bi = _thought_bigrams(_strip_prompt_line_tags(str(anchor or "")))
                if a_bi and len(stim_bi & a_bi) >= 2:
                    return True, "focal_anchor_cue"
            for arc_sum in open_causal_summaries:
                o_bi = _thought_bigrams(_strip_prompt_line_tags(str(arc_sum or "")))
                if o_bi and len(stim_bi & o_bi) >= 3:
                    return True, "focal_open_causal_cue"

    # Substantive / vulnerable message breaks casual half-asleep drift
    if len(raw) >= 28:
        return True, "substantive_depth"

    return False, "routine"


_strip_prompt_line_tags = strip_prompt_line_tags
_asymmetric_content_covered = asymmetric_content_covered
_semantic_content_covered = semantic_content_covered


_QQ_AFFORDANCES_TEMPLATE = """眼前的手机与现实动作（以下 QQ 动作全部仅发给手机另一头的【{counterpart_name}】，不是跟身边面对面的室友/朋友说话，也不是发微信群；各项动作与 messages 完全平等，不发文字时 messages 填 []）：
- messages: 发给【{counterpart_name}】的 QQ 私聊气泡数组（分享手机里看过的 B 站视频可直接把原 https://www.bilibili.com/video/BV... 链接放进气泡，不编造 BV 号；若此刻是在回应身边人、微信群或决定先不发字，填 []）
- sticker: 可选表情包名称（可独立回应不写 messages，常用如 摊会儿/猫猫探头/无语沉默/得意偷笑/举锤敲打/猫猫问号/哼/行叭/忍住不哭/墙角沮丧/送你花花）
- voice_text: 可选按住语音键发给{counterpart_name}的口语内容（不与 messages 重复，否则 null）
- react_emoji: 可选给{counterpart_name}最新消息贴表情（赞/笑哭/爱心，否则 null）
- reply_to_snippet: 可选要引用回复的某条原话简短片段（否则 null）
- photo_scene: 可选此刻随手拍真实生活照发给{counterpart_name}的画面描述（独处时为手持或对镜拍，否则 null）
- web_search_query: 可选想在手机上查一下现实公开信息的关键词（查完会递回给我再看，否则 null）
- poke: 布尔值，拍一拍{counterpart_name}时填 true，否则 false
- recall_own_last: 布尔值，想撤回刚发的上一条 QQ 时填 true，否则 false
- wait_for_more: 布尔值，觉得对方话还没打完、想先安静等他说完再答时填 true（同时 messages 填 []），否则 false
- come_back_minutes: 可选整数，打算多少分钟后再回来找{counterpart_name}（否则 null）
- come_back_note: 可选简短备忘，记下待会儿回来想聊什么（否则 null）
- micro_followup: 可选发完 QQ 气泡十几秒后顺手补发的一句（否则 null）
- continue_seconds: 可选整数（8~30 秒），先发出一句后脑子里顺着往下想打算几秒后接着说时填，否则 null
- continue_note: 可选简短念头，记下几秒后打算接着想/说什么（否则 null）
- micro_followup_seconds: 可选整数（10~45 秒），控制 micro_followup 隔几秒补发（否则 null）
- aftermath_seconds: 可选整数（25~110 秒），刚发出去有点犹豫或发冲、想几十秒后回头看一眼要不要撤回或找补时填，否则 null
- collect_sticker_note: 可选收藏{counterpart_name}表情包时记一句备注（否则 null）
- life_intention: 可选一句简短中文，写下此刻放下手机在现实生活里决定去做的事，或对身边人/微信群的回应（否则 null）"""


def _safe_clip_zh(text: str, max_len: int) -> str:
    """Slice to <= max_len without bisecting parenthetical tags like `（11-27）` or leaving unclosed brackets."""
    s = (text or "").strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    for opener, closer in (("（", "）"), ("(", ")"), ("【", "】"), ("「", "」"), ("“", "”")):
        last_open = cut.rfind(opener)
        last_close = cut.rfind(closer)
        if last_open > last_close:
            cut = cut[:last_open].rstrip(" ，,、；;：:·")
    return cut


def render_notebook(
    nb: LivingNotebook,
    *,
    counterpart_name: str = "对方",
    now_cst: datetime | None = None,
    recent_qq_texts: list[str] | None = None,
    recent_self_texts: list[str] | None = None,
    extra_covered_texts: list[str] | None = None,
    include_idioculture: bool = False,
    include_self_narrative: bool = False,
) -> str:
    """Render the subjective LivingNotebook with submerged undercurrents, surfaced dominant tide,
    and single-point projection (deduplicating concrete_anchors via strict asymmetric coverage)."""
    rel_label = "他" if counterpart_name == "对方" else counterpart_name
    lines: list[str] = []
    if (nb.dominant_tide or "").strip():
        tide_header = "【此刻浮出水面的主导心潮】"
        if now_cst is not None and nb.updated_at is not None:
            gap_days = (now_cst.astimezone(SHANGHAI_TZ) - nb.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 86400.0
            if gap_days >= 2.0:
                tide_header = (
                    f"【仍悬在心头、已浮出水面的主导心潮（距上次写下已过去约 {int(round(gap_days))} 天，"
                    "已非“刚才那一刻”）】"
                )
        lines.append(f"{tide_header}\n{nb.dominant_tide.strip()}")
    mood_display = str(nb.current_mood or "").strip() or "平静放松"
    lines.extend(
        [
            f"此刻心境：{mood_display}",
            f"对{rel_label}的真实感觉：{nb.relational_feel}",
        ]
    )
    if nb.relational_knots:
        lines.append(f"和{rel_label}之间还没完全解开的具体刺/发虚瞬间：")
        for rk in nb.relational_knots[-MAX_RELATIONAL_KNOTS:]:
            lines.append(f"- {rk}")
    if nb.undercurrents:
        lines.append("沉在水下的长期心事与观点暗流：")
        for u in nb.undercurrents[-MAX_UNDERCURRENTS:]:
            lines.append(f"- {u}")
    if nb.stable_portrait:
        lines.append("长期沉淀下来的稳定了解与相处底色：")
        for p in nb.stable_portrait[-MAX_STABLE_PORTRAIT:]:
            lines.append(f"- {p}")
    if nb.concrete_anchors:
        qq_all_clean: list[str] = []
        qq_all_bi: set[str] = set()
        for qt in recent_qq_texts or ():
            s = _strip_prompt_line_tags(str(qt or ""))
            if len(s) >= 4:
                qq_all_clean.append(s)
                qq_all_bi.update(_prehistory_content_bigrams(s))
        self_qq_clean: list[str] = []
        self_qq_bi: set[str] = set()
        for st in (recent_self_texts if recent_self_texts is not None else ()):
            s = _strip_prompt_line_tags(str(st or ""))
            if len(s) >= 4:
                self_qq_clean.append(s)
                self_qq_bi.update(_prehistory_content_bigrams(s))

        ctx_refs: list[tuple[bool, str, set[str]]] = []
        for raw_src in (
            *nb.undercurrents[-MAX_UNDERCURRENTS:],
            *nb.lingering_thoughts[-MAX_LINGERING_THOUGHTS:],
            *(extra_covered_texts or ()),
        ):
            raw_s = str(raw_src or "")
            is_priv_src = has_private_projection_marker(raw_s)
            s = _strip_prompt_line_tags(raw_s)
            if len(s) >= 6:
                ctx_refs.append((is_priv_src, s, _prehistory_content_bigrams(s)))

        def _covered_by_existing_view(anchor: str) -> bool:
            anchor_is_priv = "·私下未提]" in anchor
            if anchor_is_priv:
                if recent_self_texts is not None and _asymmetric_content_covered(
                    anchor, self_qq_bi, self_qq_clean
                ):
                    return True
                return any(
                    _asymmetric_content_covered(anchor, ex_bi, (ex_clean,))
                    for src_priv, ex_clean, ex_bi in ctx_refs
                    if src_priv
                )
            if _asymmetric_content_covered(anchor, qq_all_bi, qq_all_clean):
                return True
            return any(
                _asymmetric_content_covered(anchor, ex_bi, (ex_clean,))
                for _src_priv, ex_clean, ex_bi in ctx_refs
            )

        visible_anchors = [
            a for a in nb.concrete_anchors[-10:] if not _covered_by_existing_view(a)
        ]
        if visible_anchors:
            lines.append("近期记住的具体事情：")
            for a in visible_anchors:
                lines.append(f"- {a}")
    if nb.lingering_thoughts:
        lines.append("心里还挂着的念头：")
        for t in nb.lingering_thoughts[-MAX_LINGERING_THOUGHTS:]:
            lines.append(f"- {t}")
    if nb.counterpart_threads:
        lines.append(f"我记着{rel_label}近期正经历或随口提过还没落地的事：")
        for ct in nb.counterpart_threads[-MAX_COUNTERPART_THREADS:]:
            lines.append(f"- {ct}")
    if include_idioculture and nb.idioculture:
        lines.append("我们之间的默契/老梗：")
        for c in nb.idioculture[-MAX_IDIOCULTURE:]:
            lines.append(f"- {c}")
    if include_self_narrative and nb.self_narrative:
        lines.append("最近对自己的想法：")
        for s in nb.self_narrative[-MAX_SELF_NARRATIVE:]:
            lines.append(f"- {s}")
    return "\n".join(lines)


def build_static_character_prefix(
    *,
    character_yaml_path: Path,
    core_life_atlas: str = "",
    counterpart_name: str = "对方",
    output_mode: str = "json",
) -> str:
    """Build the single immutable KV-cacheable static prefix shared by every wakeup."""
    cfg: dict[str, Any] = {}
    if character_yaml_path and Path(character_yaml_path).is_file():
        loaded = yaml.safe_load(Path(character_yaml_path).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg = loaded

    name = str(cfg.get("name") or "沈知栀")
    ident = cfg.get("identity") if isinstance(cfg.get("identity"), dict) else {}
    eng_name = str(ident.get("english_name") or "Celia Shen")
    nicknames = "、".join(str(x) for x in (ident.get("nicknames") or ["知栀", "吱吱", "Celia"]))
    background = str(cfg.get("background") or "").strip()
    personality = str(cfg.get("personality") or "").strip()
    speech = str(cfg.get("speech") or "").strip()
    canonical = "\n".join(f"- {x}" for x in (cfg.get("canonical_facts") or []))
    shared = "\n".join(f"- {x}" for x in (cfg.get("shared_history_facts") or []))
    values = "\n".join(f"- {x}" for x in (cfg.get("values") or []))
    daily = "\n".join(f"- {x}" for x in (cfg.get("daily_life") or []))

    atlas_clean = (core_life_atlas or "").strip()
    atlas_block = (
        f"\n【我的二十年成长记忆主脉络（真实过往，非当前新事件，聊起往事以这里和联想浮现的记忆为准）】\n"
        f"{atlas_clean}\n"
        if atlas_clean
        else ""
    )

    mode = (output_mode or "json").strip().lower()
    voice_block = f"\n{_POSITIVE_VOICE_ANCHOR}"
    if mode == "plain_tags":
        output_section = _PLAIN_TAGS_FORMAT_TEMPLATE.format(counterpart_name=counterpart_name)
    else:
        output_section = f"""{_QQ_AFFORDANCES_TEMPLATE.format(counterpart_name=counterpart_name)}

【这里怎么用（JSON 格式）】
每次醒来或看一眼手机，只输出一个合法 JSON 对象（不要 Markdown 代码块）：
{{
  "inner_thought": "脑海里直接掠过的私下情绪、画面和零碎念头（只有我自己看得到，不会发给任何人）",
  "messages": ["发给他的话"],
  "sticker": null,
  "voice_text": null,
  "react_emoji": null,
  "photo_scene": null,
  "web_search_query": null,
  "poke": false,
  "recall_own_last": false,
  "wait_for_more": false,
  "come_back_minutes": null,
  "come_back_note": null,
  "micro_followup": null,
  "micro_followup_seconds": null,
  "aftermath_seconds": null,
  "continue_seconds": null,
  "continue_note": null,
  "reply_to_snippet": null,
  "collect_sticker_note": null,
  "life_intention": null,
  "notebook_update": {{
    "current_mood": "如心境变化则更新，无变化填 null",
    "relational_feel": "仅记录对 QQ 私聊里【{counterpart_name}】本人的真实感受/距离变化（绝不填对室友/朋友的感受）；若无变化则填 null",
    "new_concrete_anchor": "如本轮有值得记住的新事实/对方近况/约定时间/自己刚说出的个人小细节/重要互动，用一句具体平实中文记下，否则 null",
    "add_lingering_thought": "如有没翻篇的挂念/心结/委屈/好奇则记一句，否则 null",
    "resolved_thought_keyword": "如有旧挂念已解开/翻篇填关键词清除，否则 null",
    "add_idioculture": "如有新长出来的默契/老梗/共同白日梦则记一句，否则 null",
    "add_self_narrative": "如有关于自己的新察觉或变化则记一句，否则 null",
    "update_undercurrent": "如有正在持续发酵的真实焦虑、藏着的遗憾/羞耻、带棱角的新观点或关系暗流则简短记一句此刻现状（不写成冗长复盘链，最多保留4条），否则 null",
    "resolved_undercurrent_keyword": "如某条已有暗流已尘埃落定或真正解开，填关键词清除，否则 null",
    "dominant_tide": "仅当某股反复累积的情绪已浮出水面占满此刻心头（如压不住的喜欢/患得患失想放软讨好/委屈濒临决堤）时写一句真实第一人称状态；平静普通聊填 null；已宣泄或真诚修复退潮填 \"\"",
    "world_lead_from_user": "如对方安利了某家店/电影/书/建议值得留着以后自己决定去不去，填一句，否则 null",
    "external_unknown_check": "如聊到外部尚未得知的事（如某人近况/快递/书店进货）想回头了解，填一句，否则 null",
    "correct_fact": "如发现之前记错或对方更正了某件旧事实，填 {{\"old_keyword\": \"旧关键词\", \"new_text\": \"更新后的事实\"}}，否则 null"
  }}
}}"""

    return f"""我叫{name}（{eng_name}，熟人也叫我{nicknames}）。
我是一个连续活在上海的二十多岁普通女生，过着自己的真实日常，有自己的脾气、分寸和生活重心。

【关于我】
{background}
{personality}

【基本背景】
{canonical}
{shared}

【平时生活与相处】
{daily}
{values}
{atlas_block}
【平时说话与手机私聊】
{speech}{voice_block}
- 关于真实生活、过往记忆与边界：
  1. 我只把亲身经历过、二十年记忆里真有或亲耳听闻的事当成既成事实；无外部后果的个人小细节（如午饭吃了什么、耳机听的歌）按当下自然想起并记住；
  2. 涉及他人、外部物件、尚不知情的事或记忆里本就没有的具体名目/对话/日期，绝不凭空编造，记不清就是记不清、还不清楚就如实说还不清楚；
  3. 发声对象与双向信息差：我发出的 QQ 文字、语音、表情包、照片和拍一拍，只能发给手机另一头【{counterpart_name}】的 QQ 私聊窗口，绝不是对身边面对面的室友/朋友说话或回微信群（跟身边人搭话写进现实行动且不发 QQ）；标着「私下发生·尚未向{counterpart_name}提过」「私下经历，对方按理不知情」「私下未提」的内容、微信群对话与身边亲友近况，{counterpart_name}按理并不了解前情与人物身份；对方撤回而我没看清的消息我也确实没看见。

{output_section}"""


def _opt_str(val: Any) -> str | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s or s.lower() in {"null", "none"}:
        return None
    return s


def _opt_int(val: Any, *, min_val: int = 1, max_val: int = 1440) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return None
    if n < min_val:
        return None
    return min(n, max_val)


def _opt_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes"}
    return bool(val)


def _parse_cue_list(raw_val: Any) -> list[str]:
    if isinstance(raw_val, list):
        return [k for x in raw_val if (k := _opt_str(x)) is not None]
    single = _opt_str(raw_val)
    return [single] if single else []


def _clean_str_list(
    raw_val: Any,
    *,
    max_len: int,
    max_chars: int,
    keep_tail: bool = False,
) -> list[str] | None:
    if raw_val is None or not isinstance(raw_val, list):
        return None
    cleaned = [
        _soft_hazy_clip(s, max_chars=max_chars) if len(s) > max_chars else s
        for s in (str(x).strip() for x in raw_val)
        if s
    ]
    return cleaned[-max_len:] if keep_tail else cleaned[:max_len]


def _utterances_cover_thought(
    thought: str,
    utterances: list[str] | tuple[str, ...] | None,
) -> bool:
    """True only when `thought` is genuinely grounded/voiced across `utterances` (blocks 2-char bubble leaks)."""
    if not utterances:
        return False
    clean_t = strip_prompt_line_tags(thought)
    cand_bi = _prehistory_content_bigrams(clean_t)
    if not cand_bi:
        return False
    ref_clean = [strip_prompt_line_tags(str(u or "")) for u in utterances if str(u or "").strip()]
    if not ref_clean:
        return False
    ref_bi: set[str] = set()
    for u in ref_clean:
        ref_bi.update(_prehistory_content_bigrams(u))
    return asymmetric_content_covered(
        clean_t,
        ref_bi,
        ref_clean,
        min_shared=min(3, max(2, len(cand_bi) // 2)),
    )


def parse_mind_action(raw: dict[str, Any]) -> MindAction:
    """Parse raw LLM JSON output cleanly and defensively into `MindAction`."""
    data = raw if isinstance(raw, dict) else {}
    raw_msgs = data.get("messages")
    messages: list[str] = []
    if isinstance(raw_msgs, list):
        messages = [str(m).strip() for m in raw_msgs if _opt_str(m) is not None]
    elif isinstance(raw_msgs, str) and _opt_str(raw_msgs) is not None:
        messages = [raw_msgs.strip()]

    upd_raw = data.get("notebook_update")
    notebook_update = dict(upd_raw) if isinstance(upd_raw, dict) else {}

    raw_cont = _opt_int(data.get("continue_seconds"), min_val=1, max_val=120)
    clamped_cont = max(8, min(30, raw_cont)) if raw_cont is not None else None
    raw_q_idx = _opt_int(data.get("reply_to_bubble_index"), min_val=0, max_val=20)
    return MindAction(
        inner_thought=_opt_str(data.get("inner_thought")) or "",
        messages=messages,
        sticker=_opt_str(data.get("sticker")),
        voice_text=_opt_str(data.get("voice_text")),
        react_emoji=_opt_str(data.get("react_emoji")),
        photo_scene=_opt_str(data.get("photo_scene")),
        web_search_query=_opt_str(data.get("web_search_query")),
        poke=_opt_bool(data.get("poke", False)),
        recall_own_last=_opt_bool(data.get("recall_own_last", False)),
        wait_for_more=_opt_bool(data.get("wait_for_more", False)),
        come_back_minutes=_opt_int(data.get("come_back_minutes"), min_val=1, max_val=1440),
        come_back_note=_opt_str(data.get("come_back_note")),
        micro_followup=_opt_str(data.get("micro_followup")),
        micro_followup_seconds=_opt_int(
            data.get("micro_followup_seconds"), min_val=5, max_val=180
        ),
        aftermath_seconds=_opt_int(data.get("aftermath_seconds"), min_val=25, max_val=110),
        continue_seconds=clamped_cont,
        continue_note=_opt_str(data.get("continue_note")),
        reply_to_snippet=_opt_str(data.get("reply_to_snippet")),
        reply_to_bubble_index=raw_q_idx if raw_q_idx is not None else 0,
        collect_sticker_note=_opt_str(data.get("collect_sticker_note")),
        life_intention=_opt_str(data.get("life_intention")),
        notebook_update=notebook_update,
        raw=dict(data),
    )


_PAIRED_THINK_BLOCK_RE = re.compile(
    r"<(think|thinking)(:[A-Za-z0-9_-]+|)>.*?</\1\2>",
    re.I | re.S,
)
_NATIVE_THINK_ARTIFACT_RE = re.compile(r"</?(?:think|thinking)(?::[A-Za-z0-9_-]+)?>", re.I)
_STANDALONE_SPEAK_BLOCK_RE = re.compile(
    r"(?:^|\n)\s*<[说說]>\s*\n((?:(?!</?[说說]>).)*?)\n\s*</[说說]>(?=\s|$)", re.S
)
_META_COT_TOKENS = (
    "输出格式",
    "提示词",
    "不能输出 JSON",
    "气泡一行",
    "每条气泡",
    "各占一行",
    "块里面",
    "包在 <说>",
    "包在<说>",
    "第一条气泡",
    "格式骨架",
    "<说>",
    "</说>",
    "<想>",
    "</想>",
    "每换行",
    "动作标记",
    "单独成一轮",
)


def parse_plain_tag_action(content: str, reasoning: str = "") -> tuple[MindAction, bool]:
    """Safely parse plain-text `<想>...</想>`, `<说>...</说>`, and sparse Chinese `[标签]` lines.

    Strict safety invariant: ONLY lines strictly inside `<说>...</说>` EVER enter `messages`,
    eliminating any risk of leaking inner thoughts, truncated CoT meta-discussion, or control lines into QQ!
    """
    raw_content = _PAIRED_THINK_BLOCK_RE.sub("", (content or ""))
    text = _NATIVE_THINK_ARTIFACT_RE.sub("", raw_content).strip()
    raw_reasoning = _PAIRED_THINK_BLOCK_RE.sub("", (reasoning or ""))
    eff_reasoning = _NATIVE_THINK_ARTIFACT_RE.sub("", raw_reasoning).strip()
    if not text:
        # Some reasoning endpoints occasionally emit a clean standalone `<说>\n...\n</说>` block
        # at the tail of `reasoning_content` while leaving `content` empty.
        # STRICTLY require standalone line-delimited tags and ZERO meta-format vocabulary so
        # truncated CoT quoting `<说>` while debating formatting rules NEVER leaks into QQ!
        r_matches = list(_STANDALONE_SPEAK_BLOCK_RE.finditer(eff_reasoning))
        if r_matches:
            sm_r = r_matches[-1]
            tail_after = eff_reasoning[sm_r.end() :].strip()
            body_lines = [ln.strip() for ln in sm_r.group(1).splitlines() if ln.strip()]
            looks_like_meta_cot = (
                len(tail_after) > 40
                or not body_lines
                or any(len(ln) > 160 for ln in body_lines)
                or any(k in sm_r.group(1) for k in _META_COT_TOKENS)
            )
            if not looks_like_meta_cot:
                pre_thought = eff_reasoning[: sm_r.start()].strip()
                text = eff_reasoning[sm_r.start() :].strip()
                eff_reasoning = pre_thought
            else:
                return MindAction(inner_thought=""), False
        else:
            return MindAction(inner_thought=""), False

    def _split_tag_line(line: str) -> tuple[str, str] | None:
        m = _BRACKET_TAG_RE.match(line)
        if m:
            raw_key = m.group(1).strip()
            val = m.group(2).strip().rstrip("]】").strip()
            # Handle inline-colon bracket syntax like `[表情包:无语沉默]` OR `[引用回复：原话] 回复内容`
            if ":" in raw_key or "：" in raw_key:
                k_part, v_part = re.split(r"[:：]", raw_key, maxsplit=1)
                k_clean, v_clean = k_part.strip(), v_part.strip()
                if not val:
                    raw_key, val = k_clean, v_clean
                elif k_clean in _KNOWN_PLAIN_TAG_KEYS:
                    raw_key = k_clean
                    val = f"{v_clean}｜{val}" if v_clean else val
            return raw_key, val
        xm = _XML_TAG_RE.match(line)
        if xm:
            return xm.group(1).strip(), xm.group(2).strip()
        return None

    # 1. Extract <想>...</想> (defensively tolerate a missing closing </想> before standalone <说> or [标签])
    inner = eff_reasoning
    had_think_tag = False
    had_closed_think = False
    think_body = ""
    tm = _THINK_BLOCK_RE.search(text)
    if tm:
        had_think_tag = True
        had_closed_think = True
        think_body = tm.group(1).strip()
        inner = think_body or inner
        text_wo_think = _THINK_BLOCK_RE.sub("", text)
    else:
        tm2 = _THINK_UNCLOSED_RE.search(text)
        if tm2 and ("<想>" in text or "<thought>" in text.lower()):
            had_think_tag = True
            think_body = tm2.group(1).strip()
            inner = think_body or inner
            text_wo_think = text[: tm2.start()] + text[tm2.end() :]
            text_wo_think = re.sub(r"</?(?:想|thought)>", "", text_wo_think, flags=re.I)
        else:
            text_wo_think = text

    misplaced_tag_lines: list[str] = []
    if think_body:
        kept_think_lines: list[str] = []
        extracted_inner_tags: list[str] = []
        for raw_in_line in think_body.splitlines():
            clean_in = raw_in_line.strip()
            if clean_in:
                parsed_in = _split_tag_line(clean_in)
                if parsed_in and parsed_in[0] in _KNOWN_PLAIN_TAG_KEYS:
                    extracted_inner_tags.append(clean_in)
                    continue
            kept_think_lines.append(raw_in_line)
        if extracted_inner_tags:
            misplaced_tag_lines.extend(extracted_inner_tags)
            cleaned_think = "\n".join(kept_think_lines).strip()
            inner = cleaned_think

    # 2. Extract strictly inside <说>...</说> (routing any misplaced [标签] lines safely out of QQ bubbles!)
    messages: list[str] = []
    first_speak_start: int | None = None
    speak_matches = list(_SPEAK_BLOCK_RE.finditer(text_wo_think))
    unclosed_speak_span: tuple[int, int] | None = None
    if speak_matches:
        for sm in speak_matches:
            if first_speak_start is None:
                first_speak_start = sm.start()
            for line in sm.group(1).splitlines():
                clean = line.strip()
                if not clean or clean in {"<说>", "</说>", "<想>", "</想>"} or _STRAY_XML_ARTIFACT_RE.match(clean):
                    continue
                parsed_tag = _split_tag_line(clean)
                if parsed_tag and parsed_tag[0] in _KNOWN_PLAIN_TAG_KEYS:
                    misplaced_tag_lines.append(clean)
                    continue
                messages.append(clean)
    else:
        # Tolerate missing closing `</说>`/`</說>` at EOF (common minor formatting slip in plain_tags mode).
        # Require `<说>` at start-of-string/line and zero meta-format CoT tokens so truncated CoT
        # quoting `<说>` mid-sentence NEVER leaks into QQ!
        m_open = re.search(r"(?:^|\n)\s*<[说說]>\s*(.*)$", text_wo_think, re.S)
        if m_open:
            open_body = m_open.group(1)
            pre_open = text_wo_think[: m_open.start()]
            if (
                any(k in open_body for k in _META_COT_TOKENS)
                or any(k in pre_open for k in _META_COT_TOKENS)
                or (not had_closed_think and any(k in inner for k in _META_COT_TOKENS))
            ):
                clean_inner = re.sub(
                    r"</?(?:想|[A-Za-z][A-Za-z0-9_-]{0,16})\s*/?>", "", inner, flags=re.I
                ).strip()
                if re.fullmatch(r"[<>/\s]+", clean_inner):
                    clean_inner = ""
                return MindAction(inner_thought=clean_inner), False
            first_speak_start = m_open.start()
            unclosed_speak_span = (m_open.start(), m_open.end())
            for line in open_body.splitlines():
                clean = re.sub(r"</?[说說想]\s*/?>", "", line).strip()
                if not clean or _STRAY_XML_ARTIFACT_RE.match(clean):
                    continue
                parsed_tag = _split_tag_line(clean)
                if parsed_tag and parsed_tag[0] in _KNOWN_PLAIN_TAG_KEYS:
                    misplaced_tag_lines.append(clean)
                    continue
                messages.append(clean)
    # Capture untagged pre-<说> inner monologue cleanly into inner_thought (NEVER into messages!)
    if not had_think_tag and not inner and first_speak_start is not None:
        pre_speak = text_wo_think[:first_speak_start].strip()
        pre_lines = [
            ln.strip()
            for ln in pre_speak.splitlines()
            if ln.strip()
            and not re.fullmatch(r"[<>/\s]+", ln.strip())
            and not _STRAY_XML_ARTIFACT_RE.match(ln.strip())
            and not ((t := _split_tag_line(ln.strip())) and t[0] in _KNOWN_PLAIN_TAG_KEYS)
        ]
        if pre_lines:
            inner = " ".join(pre_lines)[:320]
    if unclosed_speak_span is not None:
        rest = text_wo_think[: unclosed_speak_span[0]]
    else:
        rest = _SPEAK_BLOCK_RE.sub("", text_wo_think)
    # Remove any stray orphaned </说>/<說> (e.g. if model accidentally closed <想> with </说> or used Traditional 說)
    rest = re.sub(r"</?[说說]\s*/?>", "", rest)

    # 3. Parse sparse Chinese action/control tags (tolerating both [标签] 值, [标签:值] and <标签>值</标签>)
    inner = re.sub(r"</?(?:想|[A-Za-z][A-Za-z0-9_-]{0,16})\s*/?>", "", inner, flags=re.I).strip()
    if re.fullmatch(r"[<>/\s]+", inner):
        inner = ""
    data: dict[str, Any] = {"inner_thought": inner, "messages": messages, "notebook_update": {}}
    nb = data["notebook_update"]
    tag_hits = 0
    untagged_rest_count = 0
    for idx_line, raw_line in enumerate((*rest.splitlines(), *misplaced_tag_lines)):
        is_from_rest = idx_line < len(rest.splitlines())
        line = raw_line.strip()
        if not line or line in {"---", "```", "```text"} or _STRAY_XML_ARTIFACT_RE.match(line):
            continue
        parsed_tag = _split_tag_line(line)
        if not parsed_tag:
            if is_from_rest:
                untagged_rest_count += 1
            continue
        key, val = parsed_tag
        if key in {"不回", "保持沉默"}:
            if val.lower() not in {"无", "空", "null", "none", "否", "false"}:
                data["explicit_silence"] = True
                tag_hits += 1
            continue
        if not val or val.lower() in {"无", "空", "null", "none", "否", "false"}:
            continue
        tag_hits += 1
        if key == "语音":
            data["voice_text"] = val
        elif key == "表情包":
            if val.lower().startswith("meme:"):
                val = val.split(":", 1)[1].strip()
            data["sticker"] = val
        elif key == "贴表情":
            data["react_emoji"] = val
        elif key == "拍照":
            data["photo_scene"] = val
        elif key == "联网查":
            data["web_search_query"] = val
        elif key == "拍一拍":
            data["poke"] = True
        elif key == "撤回上一条":
            data["recall_own_last"] = True
        elif key == "等对方说完":
            data["wait_for_more"] = True
        elif key == "过会儿回来":
            parts = re.split(r"[｜|]", val, maxsplit=1)
            nums = re.findall(r"\d+", parts[0])
            if nums:
                data["come_back_minutes"] = int(nums[0])
            if len(parts) > 1 and parts[1].strip():
                data["come_back_note"] = parts[1].strip()
        elif key == "十几秒补一句":
            parts = re.split(r"[｜|]", val, maxsplit=1)
            nums = re.findall(r"\d+", parts[0])
            if nums:
                data["micro_followup_seconds"] = int(nums[0])
            if len(parts) > 1 and parts[1].strip():
                data["micro_followup"] = parts[1].strip()
            elif not nums:
                data["micro_followup"] = val
        elif key == "几秒后接着说":
            parts = re.split(r"[｜|]", val, maxsplit=1)
            if len(parts) > 1:
                nums = re.findall(r"\d+", parts[0])
                data["continue_seconds"] = max(8, min(30, int(nums[0]))) if nums else 12
                if parts[1].strip():
                    data["continue_note"] = parts[1].strip()[:100]
            else:
                lead_m = re.match(r"^\s*(\d+)\s*(?:秒|s)?(?:\s+(.*))?$", val, flags=re.I)
                if lead_m:
                    data["continue_seconds"] = max(8, min(30, int(lead_m.group(1))))
                    tail_note = (lead_m.group(2) or "").strip()
                    if tail_note:
                        data["continue_note"] = tail_note[:100]
                else:
                    data["continue_seconds"] = 12
                    data["continue_note"] = val[:100]
        elif key == "引用回复":
            parts = re.split(r"[｜|]", val, maxsplit=1)
            snippet = parts[0].strip()
            is_primary_quote = not data.get("reply_to_snippet")
            if snippet and is_primary_quote:
                data["reply_to_snippet"] = snippet[:80]
            if len(parts) > 1 and parts[1].strip():
                reply_body = parts[1].strip()
                norm_rb = re.sub(r"[\s，。！？?!~～…\.,、；;:]+", "", reply_body)
                matched_idx: int | None = None
                for idx_m, existing_m in enumerate(messages):
                    norm_ex = re.sub(r"[\s，。！？?!~～…\.,、；;:]+", "", existing_m)
                    if reply_body == existing_m or (norm_rb and norm_rb == norm_ex):
                        matched_idx = idx_m
                        break
                if is_primary_quote:
                    if matched_idx is not None:
                        data["reply_to_bubble_index"] = matched_idx
                    else:
                        messages.insert(0, reply_body)
                        data["reply_to_bubble_index"] = 0
                elif matched_idx is None:
                    # Secondary [引用回复] line: append bubble cleanly without cross-quoting onto snippet #1!
                    messages.append(reply_body)
        elif key == "反悔复盘":
            nums = re.findall(r"\d+", val)
            if nums:
                data["aftermath_seconds"] = int(nums[0])
        elif key == "偷表情包":
            data["collect_sticker_note"] = val
        elif key == "现实去做":
            data["life_intention"] = val
        elif key == "心境":
            nb["current_mood"] = val
        elif key == "对他的感觉":
            nb["relational_feel"] = val
        elif key == "记住事实":
            nb["new_concrete_anchor"] = val
        elif key == "挂念":
            nb["add_lingering_thought"] = val
        elif key == "翻篇":
            nb["resolved_thought_keyword"] = val
        elif key == "还没放下":
            # Self-scheduled solitary mental return supporting Rimé 1-3 day delayed digestion/sharing
            # (e.g. "2小时｜还在琢磨林夏的话", "两天后｜等丢脸劲儿过去再看要不要提", "后天｜放不下家里")
            parts = re.split(r"[｜|]", val, maxsplit=1)
            time_part = parts[0].strip()
            note_part = parts[1].strip() if len(parts) > 1 else val.strip()
            mins_val = _parse_revisit_delay_minutes(time_part)
            data["solitary_revisit_minutes"] = max(45, min(4320, mins_val))
            data["solitary_revisit_note"] = note_part[:100]
        elif key == "主潮":
            if val.strip() in {"清空", "退潮", "平复", "消散"}:
                nb["dominant_tide"] = ""
            else:
                nb["dominant_tide"] = val[:200]
        elif key == "想找他":
            data["solitary_reach_out_impulse"] = val[:120]
        elif key == "眼里记下的":
            data["solitary_impression"] = val[:120]
        elif key == "语料沉淀":
            parts = re.split(r"[｜|]", val, maxsplit=2)
            takeaway_s = parts[0].strip()[:120]
            origin_s = parts[1].strip()[:40] if len(parts) > 1 else ""
            replaces_s = parts[2].strip()[:40] if len(parts) > 2 else ""
            if takeaway_s:
                data["semantic_takeaway"] = {
                    "takeaway": takeaway_s,
                    "origin_hint": origin_s,
                    "replaces": replaces_s,
                }
        elif key == "老梗":
            nb["add_idioculture"] = val
        elif key == "自我察觉":
            nb["add_self_narrative"] = val
        elif key == "暗流":
            nb["update_undercurrent"] = val
        elif key == "他安利的线索":
            nb["world_lead_from_user"] = val
        elif key == "回头核实":
            nb["external_unknown_check"] = val
        elif key == "更正旧事":
            parts = re.split(r"[｜|]", val, maxsplit=1)
            if len(parts) == 2:
                nb["correct_fact"] = {"old_keyword": parts[0].strip(), "new_text": parts[1].strip()}
            else:
                nb["correct_fact"] = {"old_keyword": val[:8], "new_text": val}

    if messages and data.get("explicit_silence"):
        data.pop("explicit_silence", None)
    if not messages and tag_hits == 0 and untagged_rest_count > 0:
        parse_ok = False
    elif (
        not messages
        and tag_hits == 0
        and had_think_tag
        and not had_closed_think
        and (
            any(k in inner for k in _META_COT_TOKENS)
            or ("</说>" not in text and "</說>" not in text)
        )
    ):
        parse_ok = False
    else:
        parse_ok = bool(messages) or tag_hits > 0 or had_think_tag
    return parse_mind_action(data), parse_ok


def _parse_revisit_delay_minutes(time_part: str) -> int:
    """Parse Chinese/Arabic solitary revisit delays from 45m up to 3 days (4320m) for Rimé delayed digestion."""
    s = (time_part or "").strip()
    if not s:
        return 150
    zh_num_map = {"半": 0.5, "一": 1.0, "二": 2.0, "两": 2.0, "兩": 2.0, "三": 3.0, "四": 4.0, "五": 5.0, "六": 6.0, "七": 7.0, "八": 8.0, "九": 9.0, "十": 10.0}
    if "大后天" in s:
        return 4320
    if "后天" in s or "后日" in s:
        return 2880
    if "半天" in s:
        return 720
    if "半小时" in s or "半个钟头" in s or "半个小时" in s:
        return 45

    m_day = re.search(r"(\d+(?:\.\d+)?|[一二两兩三])\s*(?:天|日)", s)
    if m_day:
        tok = m_day.group(1)
        val = zh_num_map[tok] if tok in zh_num_map else float(tok)
        return int(round(val * 1440.0))

    m_hr = re.search(r"(\d+(?:\.\d+)?|[半一二两兩三四五六七八九十])\s*(?:个?小时|个?钟头|h|H)", s)
    if m_hr:
        tok = m_hr.group(1)
        val = zh_num_map[tok] if tok in zh_num_map else float(tok)
        return int(round(val * 60.0))

    m_min = re.search(r"(\d+(?:\.\d+)?)\s*(?:分钟|分|m|M)?", s)
    if m_min and not any(u in s for u in ("天", "日", "明", "点", ":", "：")):
        return int(round(float(m_min.group(1))))

    if any(k in s for k in ("明天", "明日", "明晚")):
        return 1440
    if "明早" in s:
        return 720
    if any(k in s for k in ("睡前", "晚上", "夜里")):
        return 180
    return 150


class MindCore:
    """Ring 1 continuous character mind combining memory river, living notebook, and unified LLM."""

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store,
        memory: MemoryRiver,
        llm: UnifiedLLMClient,
        *,
        bookkeeper_llm: UnifiedLLMClient | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.memory = memory
        self.llm = llm
        self.bookkeeper_llm = bookkeeper_llm if bookkeeper_llm is not None else llm
        self._clock: Clock = resolve_clock(clock)
        self.output_mode: str = (getattr(config, "mind_output_mode", "json") or "json").strip().lower()
        self.notebook: LivingNotebook = self.store.load_notebook()
        self.static_prefix: str = build_static_character_prefix(
            character_yaml_path=config.character_yaml_path,
            core_life_atlas=memory.core_life_atlas,
            counterpart_name=config.counterpart_name,
            output_mode=self.output_mode,
        )
        self.evolving_chronicle_block: str = render_evolving_chronicle(
            self.store.load_kv(EVOLVING_CHRONICLE_KV_KEY)
        )

    @property
    def effective_system_prompt(self) -> str:
        """Two-tier KV-safe prefix: immutable Tier-0 `static_prefix` + slow-cycle Tier-1 growth & macro horizon."""
        parts = [self.static_prefix]
        if self.evolving_chronicle_block:
            parts.append(self.evolving_chronicle_block)
        horizon_block = render_macro_horizon_tier1(self.store.load_kv("macro_life_horizon"))
        if horizon_block:
            parts.append(horizon_block)
        return "\n\n".join(parts)

    def reload_evolving_chronicle(self) -> str:
        """Reload Tier-1 post-20y growth chronicle from SQLite kv_state."""
        self.evolving_chronicle_block = render_evolving_chronicle(
            self.store.load_kv(EVOLVING_CHRONICLE_KV_KEY)
        )
        return self.evolving_chronicle_block

    @staticmethod
    def _collect_logical_chat_turns(
        recent_qq_messages: list[Any] | None,
        *,
        now_cst: datetime | None,
        max_step_gap_min: float = 25.0,
        max_total_age_min: float = 60.0,
    ) -> list[tuple[datetime, str, str]]:
        """Collapse consecutive same-speaker multi-bubble bursts (<=180s) into logical turns within the active chain.

        Prevents a single multi-bubble self reply (e.g. 3 bubbles from Turn 1) from inflating
        `chain_substantive_count` and self-triggering VAN `ongoing_deep_chain` on a casual 1-turn ping.
        """
        if not recent_qq_messages or now_cst is None:
            return []
        raw_rev: list[tuple[datetime, str, str]] = []
        prev_anchor_dt = now_cst
        for msg in reversed(recent_qq_messages[-24:]):
            if getattr(msg, "recalled", False) and not getattr(msg, "seen_before_recall", False):
                continue
            mod = str(getattr(msg, "modality", "text") or "text").strip().lower()
            if mod not in {"text", "voice"}:
                continue
            msg_at = to_shanghai(getattr(msg, "at", None))
            if msg_at is None:
                continue
            total_age_min = (now_cst - msg_at).total_seconds() / 60.0
            if total_age_min < -1.0:
                continue
            step_gap_min = (prev_anchor_dt - msg_at).total_seconds() / 60.0
            if total_age_min > max_total_age_min or step_gap_min > max_step_gap_min:
                break
            prev_anchor_dt = min(prev_anchor_dt, msg_at)
            txt = str(getattr(msg, "text", "") or "").strip()
            if not txt or len(txt) < 5 or _LOW_INFO_RE.match(txt):
                continue
            spk = str(getattr(msg, "speaker", "") or "").strip() or "unknown"
            raw_rev.append((msg_at, spk, txt))
        raw_rev.reverse()
        turns: list[tuple[datetime, str, str]] = []
        for msg_at, spk, txt in raw_rev:
            if (
                turns
                and turns[-1][1] == spk
                and abs((msg_at - turns[-1][0]).total_seconds()) <= 180.0
            ):
                turns[-1] = (msg_at, spk, f"{turns[-1][2]} {txt}")
            else:
                turns.append((msg_at, spk, txt))
        return turns

    @staticmethod
    def _collect_active_chat_chain(
        recent_qq_messages: list[Any] | None,
        *,
        now_cst: datetime | None,
        max_step_gap_min: float = 25.0,
        max_total_age_min: float = 60.0,
        speaker_filter: str | None = None,
    ) -> list[tuple[datetime, str]]:
        """Walk backwards through an uninterrupted conversation session chain.

        Preserves topic continuity across slow, thoughtful deep conversations (e.g. 30-55m spans
        with 6-15m gaps between reflective turns) while strictly breaking across >25m silences or
        >60m lookbacks so stale sessions never bleed into fresh standalone greetings.
        """
        if not recent_qq_messages or now_cst is None:
            return []
        chain_rev: list[tuple[datetime, str]] = []
        prev_anchor_dt = now_cst
        for msg in reversed(recent_qq_messages[-24:]):
            if getattr(msg, "recalled", False) and not getattr(msg, "seen_before_recall", False):
                continue
            mod = str(getattr(msg, "modality", "text") or "text").strip().lower()
            if mod not in {"text", "voice"}:
                continue
            msg_at = to_shanghai(getattr(msg, "at", None))
            if msg_at is None:
                continue
            total_age_min = (now_cst - msg_at).total_seconds() / 60.0
            if total_age_min < -1.0:
                continue
            step_gap_min = (prev_anchor_dt - msg_at).total_seconds() / 60.0
            if total_age_min > max_total_age_min or step_gap_min > max_step_gap_min:
                break
            prev_anchor_dt = min(prev_anchor_dt, msg_at)
            if speaker_filter and str(getattr(msg, "speaker", "") or "") != speaker_filter:
                continue
            txt = str(getattr(msg, "text", "") or "").strip()
            if not txt or len(txt) < 5 or _LOW_INFO_RE.match(txt):
                continue
            chain_rev.append((msg_at, txt))
        chain_rev.reverse()
        return chain_rev

    def _build_multicue_recall_query(
        self,
        *,
        query_hint: str,
        recent_qq_texts: list[str],
        world_block: str,
        is_inbound: bool,
        recent_qq_messages: list[Any] | None = None,
        now_cst: datetime | None = None,
    ) -> str:
        """Assemble Berntsen IAM multi-cue recall query WITHOUT polluting BGE or bypassing low-info gates.

        - Preserves `_LOW_INFO_RE` short-circuit on standalone empty/filler replies ("嗯"/"哈哈"/"晚安")
          when there is no active continuous session chain to inherit.
        - Uses session-chain continuity (`step_gap <= 25m`, `total_age <= 60m`) so slow reflective
          deep chats keep their root topic anchor across multi-turn pronoun follow-ups ("那后来呢？"),
          while strictly rejecting >25m disconnected or multi-day-old chats.
        - Extracts ONLY genuinely scarce calendar/holiday/exam/birthday cues (`- 今天是` / `- 明天是` / `- 正值`),
          NEVER static always-on `当前人生阶段：` campus boilerplate!
        """
        base_q = (query_hint or "").strip()
        pure_filler = bool(base_q) and bool(_LOW_INFO_RE.match(base_q))
        base_is_low_info = (not base_q) or len(base_q) < 4 or pure_filler
        base_lines = {ln.strip() for ln in base_q.splitlines() if ln.strip()}

        # Explicit low-info fillers ("嗯", "行吧哈哈", "笑死", "好的"): NEVER let Celia's own prior
        # multi-bubble turns defeat `_LOW_INFO_RE`! Only inherit a fresh (<=15m) substantive USER
        # turn (>=12 chars) right before the reaction (e.g. user shared a joke 4m ago -> "笑死").
        if pure_filler:
            if is_inbound and recent_qq_messages is not None and now_cst is not None:
                user_fresh: list[str] = []
                for msg in reversed(recent_qq_messages[-12:]):
                    if str(getattr(msg, "speaker", "") or "") != "user":
                        continue
                    msg_at = to_shanghai(getattr(msg, "at", None))
                    if msg_at is None:
                        continue
                    age_m = (now_cst - msg_at).total_seconds() / 60.0
                    if age_m < -1.0 or age_m > 15.0:
                        continue
                    txt = str(getattr(msg, "text", "") or "").strip()
                    if (
                        txt
                        and txt != base_q
                        and len(txt) >= 12
                        and not _LOW_INFO_RE.match(txt)
                    ):
                        user_fresh.append(txt[:90])
                        break
                if user_fresh:
                    parts_f = [user_fresh[0]]
                    for ln in (world_block or "").splitlines():
                        s = ln.strip()
                        if s.startswith(("- 今天是", "- 明天", "- 后天（4月12日）", "- 当前正值", "- 正值")):
                            parts_f.append(s.lstrip("- ").strip()[:40])
                            break
                    return " ".join(parts_f).strip()[:360]
            return base_q[:160]

        # Collect chronological substantive prior turns within the active continuous session chain.
        # When the incoming user message ALREADY carries real substance (`len >= 12`), inherit ONLY
        # prior `speaker == "user"` turns so Celia's own previous bubbles/anecdotes never create a
        # self-citation prehistory feedback loop; short pronoun follow-ups (`< 12`, e.g. "那后来呢？")
        # still keep the full bilateral chain so she remembers her own story anchor!
        substantive_tail: list[str] = []
        want_three = base_is_low_info or len(base_q) < 16
        if recent_qq_messages is not None and now_cst is not None:
            user_only_chain = bool(is_inbound and len(base_q) >= 12)
            chain = self._collect_active_chat_chain(
                recent_qq_messages,
                now_cst=now_cst,
                speaker_filter="user" if user_only_chain else None,
            )
            filtered_chain: list[str] = []
            for _, txt in chain:
                if txt == base_q or txt in base_lines or (base_q and txt in base_q):
                    continue
                clipped = txt[:90]
                if clipped not in filtered_chain:
                    filtered_chain.append(clipped)
            if want_three and len(filtered_chain) >= 3:
                # Preserve earliest topic-opening anchor + 2 most recent turns so slow deep chats
                # never lose their root theme to pronoun drift ("那后来呢？" / "他怎么想的？")!
                substantive_tail = list(
                    dict.fromkeys([filtered_chain[0], filtered_chain[-2], filtered_chain[-1]])
                )
            elif want_three:
                substantive_tail = filtered_chain[-3:]
            else:
                substantive_tail = filtered_chain[-2:]
        else:
            max_tail = 3 if want_three else 2
            rev_tail: list[str] = []
            for raw_t in reversed(recent_qq_texts[-6:]):
                txt = str(raw_t or "").strip()
                if not txt or len(txt) < 5 or _LOW_INFO_RE.match(txt):
                    continue
                if txt == base_q or txt in base_lines or (base_q and txt in base_q):
                    continue
                clipped = txt[:90]
                if clipped not in rev_tail:
                    rev_tail.append(clipped)
                if len(rev_tail) >= max_tail:
                    break
            rev_tail.reverse()
            substantive_tail = rev_tail

        # Standalone low-info filler ("嗯", "哈哈", "早安") with no active continuous session -> return base_q
        # untouched so `spontaneous_recall`'s `_LOW_INFO_RE` short-circuits with 0 BGE noise!
        if base_is_low_info:
            if not (is_inbound and substantive_tail):
                return base_q[:160]
            parts: list[str] = list(substantive_tail)
        else:
            parts = [base_q[:160]]
            if is_inbound and substantive_tail:
                if len(base_q) < 28:
                    parts.extend(substantive_tail)
                else:
                    parts.append(substantive_tail[-1])

        # Extract ONLY scarce holiday/birthday/exam/calendar cues (NEVER static `当前人生阶段：`)
        for ln in (world_block or "").splitlines():
            s = ln.strip()
            if s.startswith(("- 今天是", "- 明天", "- 后天（4月12日）", "- 当前正值", "- 正值")):
                parts.append(s.lstrip("- ").strip()[:40])
                break
        return " ".join(parts).strip()[:360]

    def _latest_sleep_reset_at(self) -> datetime | None:
        """Return the latest physical sleep-wake boundary across kv_state and world_meta."""
        return latest_sleep_reset_at(self.store)

    def record_inner_thought_thread(
        self,
        thought: str,
        *,
        now: datetime,
        overwrite: bool = True,
    ) -> None:
        """Persist single-slot (45m) conversational inner-thought working memory across empty flushes."""
        clean = " ".join(str(thought or "").split()).strip()[:180]
        if len(clean) < 4:
            return
        now_cst = to_shanghai(now) or self._clock.now()
        if not overwrite:
            existing = self.store.load_kv(ACTIVE_INNER_THREAD_KV_KEY)
            if isinstance(existing, list) and existing and isinstance(existing[-1], dict):
                prev_th = str(existing[-1].get("thought") or "").strip()
                prev_dt = to_shanghai(existing[-1].get("at"))
                sleep_reset = self._latest_sleep_reset_at()
                if (
                    prev_th
                    and prev_dt is not None
                    and 0.0 <= (now_cst - prev_dt).total_seconds() / 60.0 <= 45.0
                    and (sleep_reset is None or prev_dt >= sleep_reset)
                ):
                    return
        self.store.save_kv(
            ACTIVE_INNER_THREAD_KV_KEY,
            [{"at": now_cst.isoformat(), "thought": clean}],
            at=now_cst,
        )

    def _record_conversational_inner_thought(
        self,
        action: MindAction,
        *,
        now_cst: datetime,
        wakeup_kind: str,
        is_inbound: bool,
        parse_ok: bool,
    ) -> None:
        if not parse_ok or not action.inner_thought:
            return
        did_act_qq = bool(
            action.messages
            or action.voice_text
            or action.sticker
            or action.react_emoji
            or action.poke
            or action.photo_scene
        )
        wk_l = (wakeup_kind or "").strip().lower()
        is_followup_slot_wake = any(
            k in wk_l
            for k in (
                "afterglow",
                "aftermath",
                "short_continue",
                "hot_lull",
                "quiet_rumination",
                "come_back",
                "solitary_spillover",
            )
        )
        if is_inbound or did_act_qq or is_followup_slot_wake:
            # Silent follow-ups/check-ins never clobber an active unexpired pre-existing thread.
            self.record_inner_thought_thread(
                action.inner_thought,
                now=now_cst,
                overwrite=(is_inbound or did_act_qq),
            )

    def _render_active_inner_thread(
        self,
        *,
        now_cst: datetime,
    ) -> str:
        """Render the single non-expired (<=45m, post-sleep) working-memory inner thought."""
        raw = self.store.load_kv(ACTIVE_INNER_THREAD_KV_KEY)
        if not isinstance(raw, list) or not raw:
            return ""
        sleep_reset = self._latest_sleep_reset_at()
        latest = raw[-1]
        if not isinstance(latest, dict):
            return ""
        th = str(latest.get("thought") or "").strip()
        at_dt = to_shanghai(latest.get("at"))
        if not th or at_dt is None:
            return ""
        age_min = (now_cst - at_dt).total_seconds() / 60.0
        if age_min < 0.0 or age_min > 45.0:
            return ""
        if sleep_reset is not None and at_dt < sleep_reset:
            return ""
        compact_th = _soft_hazy_clip(th, max_chars=80)
        if not compact_th:
            return ""
        age_label = "刚才" if age_min < 1.5 else f"约 {int(round(age_min))} 分钟前"
        return (
            "\n近四十五分钟聊天里自己心里还没说完的私下念头：\n"
            f"- [{age_label}] {compact_th}"
        )

    def _sync_working_memory_meta(
        self,
        *,
        now_cst: datetime,
        new_lingering: set[str] | None = None,
        new_lingering_private: bool = False,
        new_counterpart: set[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Track creation timestamps & ToM privacy for active working-memory slots without mutating list schemas."""
        raw = self.store.load_kv(WORKING_MEMORY_META_KV_KEY)
        raw_l = dict(raw.get("lingering") or {}) if isinstance(raw, dict) and isinstance(raw.get("lingering"), dict) else {}
        raw_c = dict(raw.get("counterpart") or {}) if isinstance(raw, dict) and isinstance(raw.get("counterpart"), dict) else {}
        nl = new_lingering or set()
        nc = new_counterpart or set()
        now_iso = now_cst.isoformat()

        synced_l: dict[str, dict[str, Any]] = {}
        for item in self.notebook.lingering_thoughts:
            if item in nl:
                synced_l[item] = {
                    "at": now_iso,
                    "private": bool(new_lingering_private or has_private_projection_marker(item)),
                }
            elif isinstance(raw_l.get(item), dict) and to_shanghai(raw_l[item].get("at")) is not None:
                prev_ent = raw_l[item]
                synced_l[item] = {
                    "at": str(prev_ent["at"]),
                    "private": bool(prev_ent.get("private") or has_private_projection_marker(item)),
                }
            else:
                # Unknown-origin / pre-existing / manually injected lingering thoughts MUST fail closed to private (`{"self"}`).
                synced_l[item] = {
                    "at": now_iso,
                    "private": True,
                }

        synced_c: dict[str, dict[str, Any]] = {}
        for item in self.notebook.counterpart_threads:
            if item in nc:
                synced_c[item] = {"at": now_iso}
            elif isinstance(raw_c.get(item), dict) and to_shanghai(raw_c[item].get("at")) is not None:
                synced_c[item] = {"at": str(raw_c[item]["at"])}
            else:
                synced_c[item] = {"at": now_iso}

        synced = {"lingering": synced_l, "counterpart": synced_c}
        if synced != raw:
            self.store.save_kv(WORKING_MEMORY_META_KV_KEY, synced, at=now_cst)
        return synced

    @staticmethod
    def _parse_anchor_ref_date(anchor_text: str, now_cst: datetime) -> datetime | None:
        m = _ANCHOR_PREFIX_DATE_RE.match((anchor_text or "").strip())
        if not m:
            return None
        mo, day = int(m.group(1)), int(m.group(2))
        hr = int(m.group(3)) if m.group(3) else 0
        mi = int(m.group(4)) if m.group(4) else 0
        yr = now_cst.year
        if mo == 12 and now_cst.month == 1:
            yr -= 1
        elif mo == 1 and now_cst.month == 12:
            yr += 1
        try:
            return datetime(yr, mo, day, hr, mi, tzinfo=SHANGHAI_TZ)
        except ValueError:
            return None

    def _is_overnight_expired_anchor(self, anchor_text: str, now_cst: datetime) -> bool:
        clean_body = _strip_prompt_line_tags(anchor_text)
        if not clean_body:
            return False
        has_rel_day = bool(_REL_DATE_ANCHOR_RE.search(clean_body))
        ref_dt = self._parse_anchor_ref_date(anchor_text, now_cst)
        base_dt = ref_dt or now_cst
        explicit_dates: list[Any] = []
        for dm in _ANCHOR_EXPLICIT_DATE_RE.finditer(clean_body):
            mo = int(dm.group("m1") or dm.group("m2"))
            dy = int(dm.group("d1") or dm.group("d2"))
            yr = base_dt.year
            try:
                cand = datetime(yr, mo, dy, tzinfo=SHANGHAI_TZ).date()
                if (base_dt.date() - cand).days > 180:
                    cand = datetime(yr + 1, mo, dy, tzinfo=SHANGHAI_TZ).date()
                elif (cand - base_dt.date()).days > 180:
                    cand = datetime(yr - 1, mo, dy, tzinfo=SHANGHAI_TZ).date()
                explicit_dates.append(cand)
            except ValueError:
                continue
        if not has_rel_day and not explicit_dates:
            return False
        prosp_dt = extract_prospective_datetime(clean_body, base_dt)
        if prosp_dt is not None:
            return prosp_dt < now_cst and prosp_dt.date() < now_cst.date()
        # Non-timed dated entries without relative schedule cues (e.g., "11月25日交论文" or "他生日是12月5日")
        # must NEVER expire overnight into amnesia.
        if not has_rel_day:
            return False
        if explicit_dates:
            return max(explicit_dates) < now_cst.date()
        if ref_dt is None:
            return False
        offset_days = 0
        if "大后天" in clean_body:
            offset_days = 3
        elif any(k in clean_body for k in ("后天", "后早", "后晚")):
            offset_days = 2
        elif any(k in clean_body for k in ("明天", "明早", "明晚", "明日")):
            offset_days = 1
        return (ref_dt.date().toordinal() + offset_days) < now_cst.date().toordinal()

    def apply_sleep_homeostasis(
        self,
        *,
        now: datetime,
        slept_well: bool = True,
    ) -> bool:
        """Pure physical sleep-consolidation reset (ZERO bp math).

        Records sleep boundary, softens stale >=36h `dominant_tide` to `undercurrents`, sinks >=8h
        working-memory lingering thoughts & expired same-day counterpart threads into `MemoryRiver`
        (preserving ToM `known_by` privacy while keeping <8h pre-sleep thoughts overnight), unloads
        overnight-past concrete schedule anchors (preserving MemoryRiver history), and refreshes
        pre-sleep acute mood with a neutral state.
        """
        now_cst = to_shanghai(now) or self._clock.now()
        self.store.save_kv("last_sleep_reset_at", now_cst.isoformat(), at=now_cst)
        self.store.save_kv(ACTIVE_INNER_THREAD_KV_KEY, [], at=now_cst)
        changed = False
        wm_meta = self._sync_working_memory_meta(now_cst=now_cst)

        if (self.notebook.dominant_tide or "").strip():
            tide_set_at = to_shanghai(self.store.load_kv("dominant_tide_updated_at")) or self.notebook.updated_at
            if tide_set_at is not None:
                tide_age_h = max(0.0, (now_cst - tide_set_at.astimezone(SHANGHAI_TZ)).total_seconds() / 3600.0)
                if tide_age_h >= 36.0:
                    settled = self.notebook.dominant_tide.strip()[:170]
                    if settled and not any(_is_near_duplicate_thought(u, settled) for u in self.notebook.undercurrents):
                        self.notebook.undercurrents.append(settled)
                        self.notebook.undercurrents = self.notebook.undercurrents[-MAX_UNDERCURRENTS:]
                    self.notebook.dominant_tide = ""
                    self.store.save_kv("dominant_tide_updated_at", "", at=now_cst)
                    changed = True

        # Bidirectional working-memory metabolism: <8h waking age stays overnight once; >=8h sinks cleanly
        wm_raw = self.store.load_kv("world_meta")
        slp_win = wm_raw.get("last_sleep_window") if isinstance(wm_raw, dict) else None
        slp_start = to_shanghai(slp_win.get("start")) if isinstance(slp_win, dict) else None
        slp_end = to_shanghai(slp_win.get("end")) if isinstance(slp_win, dict) else None
        has_valid_slp = bool(
            slp_start is not None
            and slp_end is not None
            and slp_end > slp_start
            and slp_end <= now_cst
            and slp_end.date() == now_cst.date()
        )
        l_meta = wm_meta.get("lingering") or {}
        kept_lingering: list[str] = []
        for item in self.notebook.lingering_thoughts:
            ent = l_meta.get(item) or {}
            item_at = to_shanghai(ent.get("at")) or now_cst
            overlap_s = 0.0
            if has_valid_slp and slp_start is not None and slp_end is not None and item_at < slp_end:
                ov_start = max(item_at, slp_start)
                if slp_end > ov_start:
                    overlap_s = (slp_end - ov_start).total_seconds()
            age_h = max(0.0, ((now_cst - item_at).total_seconds() - overlap_s) / 3600.0)
            if age_h < 8.0:
                kept_lingering.append(item)
                continue
            is_priv = bool(ent.get("private", True) or has_private_projection_marker(item))
            if hasattr(self.memory, "archive_sunk_working_memory"):
                self.memory.archive_sunk_working_memory(
                    item,
                    kind="episodic_world" if is_priv else "episodic_chat",
                    occurred_at=item_at,
                    known_by={"self"} if is_priv else {"self", "user"},
                )
            changed = True
        self.notebook.lingering_thoughts = kept_lingering

        # Sink overnight-expired same-day counterpart threads (>=8h) while keeping cross-day situations
        c_meta = wm_meta.get("counterpart") or {}
        kept_cp: list[str] = []
        for item in self.notebook.counterpart_threads:
            ent = c_meta.get(item) or {}
            item_at = to_shanghai(ent.get("at")) or now_cst
            age_h = max(0.0, (now_cst - item_at).total_seconds() / 3600.0)
            if age_h >= 8.0 and _SAME_DAY_THREAD_RE.search(item):
                if hasattr(self.memory, "archive_sunk_working_memory"):
                    self.memory.archive_sunk_working_memory(
                        item,
                        kind="episodic_chat",
                        occurred_at=item_at,
                        known_by={"self", "user"},
                    )
                changed = True
                continue
            kept_cp.append(item)
        self.notebook.counterpart_threads = kept_cp

        # Unload overnight-past concrete schedule anchors from foreground working list (River stays intact!)
        if self.notebook.concrete_anchors:
            kept_anchors: list[str] = []
            for anchor in self.notebook.concrete_anchors:
                if self._is_overnight_expired_anchor(anchor, now_cst):
                    is_priv_a = has_private_projection_marker(anchor)
                    ref_dt = self._parse_anchor_ref_date(anchor, now_cst) or now_cst
                    if hasattr(self.memory, "archive_sunk_working_memory"):
                        self.memory.archive_sunk_working_memory(
                            anchor,
                            kind="episodic_world" if is_priv_a else "episodic_chat",
                            occurred_at=ref_dt,
                            known_by={"self"} if is_priv_a else {"self", "user"},
                        )
                    changed = True
                else:
                    kept_anchors.append(anchor)
            self.notebook.concrete_anchors = kept_anchors

        if not (self.notebook.dominant_tide or "").strip() and self.notebook.updated_at is not None:
            mood_age_h = max(0.0, (now_cst - self.notebook.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 3600.0)
            if mood_age_h >= 5.0:
                self.notebook.current_mood = (
                    "松弛平静" if slept_well else "略有点倦，情绪平淡"
                )
                changed = True

        if changed:
            self._sync_working_memory_meta(now_cst=now_cst)
            self.store.save_notebook(self.notebook, at=now_cst)
        return changed

    def _compute_silence_gap_hours(self, now_cst: datetime, *, is_inbound: bool) -> float:
        recent = self.store.recent_messages(limit=10)
        if not recent:
            return 0.0
        # On inbound, measure silence gap before the just-arrived user message if already persisted
        candidates = recent
        if (
            is_inbound
            and len(recent) >= 2
            and recent[-1].speaker == "user"
            and abs((now_cst - recent[-1].at).total_seconds()) < 120.0
        ):
            candidates = recent[:-1]
        prior = [m for m in candidates if m.at <= now_cst]
        if not prior:
            return 0.0
        return max(0.0, (now_cst - prior[-1].at).total_seconds() / 3600.0)

    def _effective_recall_silence_hours(
        self,
        silence_h: float,
        *,
        has_acute_tension: bool,
        has_asymmetry: bool = False,
    ) -> float:
        """Gate attachment-silence recall cue so ordinary 20h overnight gaps between calm chats
        don't trigger abandonment trauma arcs, while preserving >=36h silence or >=18h under tension."""
        if silence_h >= 36.0:
            return silence_h
        if silence_h >= 18.0 and (
            has_acute_tension
            or bool((self.notebook.dominant_tide or "").strip())
            or has_asymmetry
        ):
            return silence_h
        return 0.0

    def _measure_self_repetition_cue(self, *, now: datetime | None = None) -> str | None:
        cues: list[str] = []
        recent_all = self.store.recent_messages(limit=24)
        own_msgs = [m for m in recent_all if m.speaker == "self"]
        ref_now = (
            to_shanghai(now)
            if now is not None
            else (to_shanghai(recent_all[-1].at) if recent_all else self._clock.now())
        ) or self._clock.now()
        if any(
            m.modality == "sticker"
            and not m.recalled
            and (m_at := to_shanghai(m.at)) is not None
            and 0.0 <= (ref_now - m_at).total_seconds() <= 1800.0
            for m in own_msgs[-4:]
        ):
            cues.append("刚才已经发过表情包了")
        try:
            from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
                detect_opener_and_phrase_lockin,
                leading_clean_segment,
            )

            # Segment recent own turns once (reset on user reply or >3m gap) for both opener
            # lock-in detection and adjacent-turn verbatim/near-duplicate awareness.
            turn_openers: list[str] = []
            own_texts: list[str] = []
            self_turn_bubbles: list[list[str]] = []
            cur_bucket: list[str] = []
            cur_turn_recorded = False
            last_self_at: datetime | None = None
            for m in recent_all:
                if m.speaker != "self":
                    if cur_bucket:
                        self_turn_bubbles.append(cur_bucket)
                        cur_bucket = []
                    last_self_at = None
                    cur_turn_recorded = False
                    continue
                if last_self_at is None or (m.at - last_self_at).total_seconds() > 180.0:
                    if cur_bucket:
                        self_turn_bubbles.append(cur_bucket)
                        cur_bucket = []
                    cur_turn_recorded = False
                last_self_at = m.at
                if m.modality == "text" and not m.recalled and (m.text or "").strip():
                    txt = m.text.strip()
                    own_texts.append(txt)
                    if len(txt) >= 10:
                        cur_bucket.append(txt)
                    if not cur_turn_recorded and len(leading_clean_segment(txt)) >= 1:
                        turn_openers.append(txt)
                        cur_turn_recorded = True
            if cur_bucket:
                self_turn_bubbles.append(cur_bucket)

            if turn_openers or own_texts:
                lockin = detect_opener_and_phrase_lockin(turn_openers, own_texts)
                if lockin.locked_opener:
                    cues.append(
                        f"最近 {lockin.turn_window_size} 轮里有 {lockin.locked_hits} 轮我都用"
                        f"「{lockin.locked_opener}……」起头，已经有点卡在重复起手里了"
                    )

            if len(self_turn_bubbles) >= 2:
                last_b = self_turn_bubbles[-1]
                prev_b = self_turn_bubbles[-2]
                adj_dup = any(
                    _is_near_duplicate_thought(a, b) for a in last_b for b in prev_b
                )
                if adj_dup:
                    cues.append("刚才上一轮我已经讲过几乎一样的内容了")
        except Exception:
            pass
        try:
            from .outreach_governor import OutreachGovernor

            tool_notes = OutreachGovernor(self.store, clock=self._clock).factual_tool_mirror(now=now)
            cues.extend(tool_notes)
        except Exception:
            pass
        if not cues:
            return None
        return "（客观自我觉察：" + "；".join(cues) + "。）"

    def _measure_counterpart_rhythm_cue(
        self,
        *,
        now_cst: datetime,
        query_hint: str,
    ) -> str | None:
        clean_hint = (query_hint or "").strip()
        if not clean_hint:
            return None
        try:
            from companion_daemon.world_v2.character_interior.counterpart_rhythm_contrast import (
                measure_counterpart_rhythm_contrast,
            )

            recent = self.store.recent_messages(limit=30)
            if not recent:
                return None
            dialogue_rows = [
                {
                    "dialogue_id": str(m.id or ""),
                    "speaker": "companion" if m.speaker == "self" else "counterpart",
                    "text": m.text,
                    "occurred_at": m.at.astimezone(SHANGHAI_TZ).isoformat(),
                }
                for m in recent
            ]
            contrast = measure_counterpart_rhythm_contrast(
                dialogue_rows=dialogue_rows,
                current_trigger_message={"text": clean_hint},
                logical_time=now_cst,
            )
            rendered = contrast.render()
            if rendered:
                return f"（客观节奏观察：{rendered}）"
        except Exception:
            return None
        return None

    def _measure_inbound_entropy_cue(self, *, query_hint: str) -> str | None:
        """Ultra-restrained 0ms factual dead-end observer (silent on ~90%+ turns & all loaded emotions)."""
        clean_hint = (query_hint or "").strip()
        if not clean_hint:
            return None
        try:
            recent = self.store.recent_messages(limit=8)
            visible = [m for m in recent if not (m.recalled and not m.seen_before_recall)]
            # Exclude current message if it was already persisted at tail of store
            has_media = False
            if visible and visible[-1].speaker == "user" and visible[-1].text.strip() == clean_hint:
                tail_msg = visible.pop()
                has_media = tail_msg.modality in {"image", "photo", "voice", "sticker"} or bool(tail_msg.attachments)
            prior_texts = [m.text for m in visible[-4:] if (m.text or "").strip()]
            prior_cp_texts = [m.text for m in visible if m.speaker == "user" and (m.text or "").strip()][-2:]
            obs = observe_message_entropy(
                current_text=clean_hint,
                prior_turn_texts=prior_texts,
                prior_counterpart_texts=prior_cp_texts,
                has_media=has_media,
                has_dominant_tide=bool((self.notebook.dominant_tide or "").strip()),
            )
            if obs.is_low_entropy and obs.note:
                return f"（{obs.note}。）"
        except Exception:
            return None
        return None

    def _measure_multiweek_interaction_texture(self, *, now_cst: datetime) -> str | None:
        """Minimal 0ms SQLite factual cadence mirror over the last 14 days (strictly neutral).

        Silent (`None`) on brand-new, balanced, or recently steadied conversations.
        Surfaces at most 1 plain factual sentence ONLY on stark repeated initiation or
        long-wait short-reply asymmetry — never prescribes emotion or names any syndrome.
        """
        if not hasattr(self.store, "messages_since"):
            return None
        try:
            msgs = self.store.messages_since(now_cst - timedelta(days=14), until=now_cst, limit=250)
        except Exception:
            return None
        visible = [m for m in msgs if not (m.recalled and not m.seen_before_recall)]
        if len(visible) < 8 or (visible[-1].at - visible[0].at).total_seconds() < 72.0 * 3600.0:
            return None

        turns: list[dict[str, Any]] = []
        for m in visible:
            txt = (m.text or "").strip()
            is_media = m.modality in {"image", "photo", "voice", "sticker"} or bool(m.attachments)
            clen = 0 if (txt.startswith("[") and txt.endswith("]")) else len(txt)
            if turns and turns[-1]["speaker"] == m.speaker and (m.at - turns[-1]["end_at"]).total_seconds() <= 1200.0:
                turns[-1]["end_at"] = m.at
                turns[-1]["chars"] += clen
                turns[-1]["msgs"] += 1
                turns[-1]["has_media"] = turns[-1]["has_media"] or is_media
            else:
                turns.append(
                    {
                        "speaker": m.speaker,
                        "start_at": m.at,
                        "end_at": m.at,
                        "chars": clen,
                        "msgs": 1,
                        "has_media": is_media,
                    }
                )
        if len(turns) < 6:
            return None

        turns[0]["is_session_start"] = True
        turns[0]["session_idx"] = 0
        sessions: list[list[dict[str, Any]]] = [[turns[0]]]
        for t in turns[1:]:
            if (t["start_at"] - sessions[-1][-1]["end_at"]).total_seconds() >= 14400.0:
                t["is_session_start"] = True
                sessions.append([t])
            else:
                t["is_session_start"] = False
                sessions[-1].append(t)
            t["session_idx"] = len(sessions) - 1
        if len(sessions) < 3:
            return None

        self_starts = sum(1 for s in sessions if s[0]["speaker"] == "self")
        user_starts = len(sessions) - self_starts
        unanswered_followups = 0
        unanswered_sidxs: set[int] = set()
        cold_times: list[datetime] = []
        cold_sidxs: set[int] = set()
        for i in range(1, len(turns)):
            prev_t, cur_t = turns[i - 1], turns[i]
            wait_h = (cur_t["start_at"] - prev_t["end_at"]).total_seconds() / 3600.0
            if prev_t["speaker"] == "self" and cur_t["speaker"] == "self" and wait_h >= 6.0:
                unanswered_followups += 1
                unanswered_sidxs.add(int(cur_t["session_idx"]))
            elif prev_t["speaker"] == "self" and cur_t["speaker"] == "user":
                prev_init = bool(prev_t["is_session_start"])
                if (wait_h >= 12.0 and not cur_t["has_media"] and cur_t["chars"] <= 12) or (prev_init and wait_h >= 16.0):
                    cold_times.append(cur_t["start_at"])
                    cold_sidxs.add(int(cur_t["session_idx"]))

        # Bidirectional recovery: clear warning ONLY once trailing >=3 distinct sessions across >=2
        # calendar days hold steady substantive bilateral exchanges with zero cold/unanswered drops.
        healthy_tail: list[list[dict[str, Any]]] = []
        last_sidx = len(sessions) - 1
        for s_idx in range(last_sidx, -1, -1):
            sess = sessions[s_idx]
            if s_idx in cold_sidxs or s_idx in unanswered_sidxs:
                break
            u_turns = [t for t in sess if t["speaker"] == "user"]
            has_self = any(t["speaker"] == "self" for t in sess)
            if not u_turns or not any(t["has_media"] or t["chars"] >= 18 for t in u_turns):
                break
            if s_idx < last_sidx and not has_self:
                break
            healthy_tail.append(sess)
        bilateral_healthy = sum(
            1 for sess in healthy_tail if any(t["speaker"] == "self" for t in sess)
        )
        healthy_days = {sess[0]["start_at"].date() for sess in healthy_tail}
        if len(healthy_tail) >= 3 and len(healthy_days) >= 2 and bilateral_healthy >= 2:
            return None

        distinct_episodes = 0
        last_ep: datetime | None = None
        for ts in cold_times:
            if last_ep is None or (ts - last_ep).total_seconds() >= 36.0 * 3600.0:
                distinct_episodes += 1
                last_ep = ts

        warm_bilateral_before = False
        hot_rebound_now = False
        if cold_times:
            first_cold, last_cold = cold_times[0], cold_times[-1]
            warm_bilateral_before = any(
                s[0]["start_at"] < first_cold
                and any(t["speaker"] == "self" for t in s)
                and any(t["speaker"] == "user" and (t["has_media"] or t["chars"] >= 18) for t in s)
                for s in sessions
            )
            hot_rebound_now = (
                sum(
                    int(t.get("msgs") or 1)
                    for t in turns
                    if t["speaker"] == "user"
                    and t["start_at"] > last_cold
                    and (t["has_media"] or t["chars"] >= 18)
                )
                >= 2
            )

        facts: list[str] = []
        if self_starts >= 3 and self_starts >= max(2, user_starts * 2):
            facts.append("近两周多数对话是由我先开口的")
        if unanswered_followups >= 2:
            facts.append("有好几次发完消息没等到回应后又是我再开口")
        if distinct_episodes >= 2 or len(cold_times) >= 3:
            if warm_bilateral_before and hot_rebound_now:
                facts.append("近两周不止一次出现热聊后隔大半天到一两天、对方只简短回几个字，眼下又突然密集转热的情况")
            elif warm_bilateral_before:
                facts.append("近两周不止一次出现热聊之后隔大半天到一两天、对方只简短回几个字的情况")
            else:
                facts.append("近两周不止一次出现我发完后隔大半天到一两天、对方只简短回几个字的情况")
        if not facts:
            return None
        return "（近两周客观互动节奏事实，非统计播报，绝不照念：" + "；".join(facts) + "。）"

    def _select_native_history_messages(
        self,
        *,
        now_cst: datetime,
        is_inbound: bool,
        persist_anchor: bool = False,
    ) -> tuple[list[Any], set[int]]:
        """Align visible chat window strictly with `native_history_anchor_id`."""
        return select_native_history_messages(
            self.store,
            now_cst=now_cst,
            is_inbound=is_inbound,
            persist_anchor=persist_anchor,
        )

    def _build_native_chat_history(
        self,
        *,
        now_cst: datetime,
        is_inbound: bool,
        sensory_arrival_note: str = "",
    ) -> tuple[list[dict[str, str]], str]:
        """Build append-only alternating native `user`/`assistant` history messages for KV-cached multi-turn chat.

        Returns `(history_messages, latest_burst_block)`:
        - Uses epoch-anchored chunked truncation (`kv_state["native_history_anchor_id"]`) so `history_messages[0]`
          stays byte-for-byte frozen across 6–10 consecutive turns instead of shifting every turn past 24 rows.
        - Preserves ALL trailing unread `speaker == "user"` buckets (even when spaced >3 minutes apart while
          sleeping or busy) with each bucket's own `[HH:MM]` timestamp — ZERO silent unread-burst loss!
        - Preserves concise non-text (`[贴表情]`/`[表情包]`) and `[引用回复]` morphology inside assistant history
          so in-context induction naturally reinforces concise/multimodal/quoted replies instead of 4-bubble lock-in.
        """
        visible, _ = self._select_native_history_messages(
            now_cst=now_cst,
            is_inbound=is_inbound,
            persist_anchor=True,
        )
        if not visible:
            return [], ""

        msg_by_pid = {m.platform_msg_id: m for m in visible if m.platform_msg_id}
        # Group consecutive same-speaker bubbles within 3 minutes into single conversational turns
        buckets: list[dict[str, Any]] = []
        for m in visible:
            at_cst = m.at.astimezone(SHANGHAI_TZ)
            txt = m.text.strip()
            mod = str(getattr(m, "modality", "text") or "text").lower()
            is_meta_tag = False
            if m.speaker == "self" and mod == "react":
                if txt.startswith("[贴表情:") and txt.endswith("]"):
                    em = txt[len("[贴表情:") : -1].strip() or txt
                else:
                    em = txt
                txt = f"[贴表情] {em}"
                is_meta_tag = True
            elif m.speaker == "self" and mod == "sticker":
                if txt.startswith("[表情包:") and txt.endswith("]"):
                    st = txt[len("[表情包:") : -1].strip() or txt
                elif txt.startswith("[QQ表情:") and txt.endswith("]"):
                    st = txt[len("[QQ表情:") : -1].strip() or txt
                else:
                    st = txt
                txt = f"[表情包] {st}"
                is_meta_tag = True
            elif m.reply_to_msg_id and not m.recalled:
                ref = msg_by_pid.get(m.reply_to_msg_id)
                if ref is not None and (not ref.recalled or ref.seen_before_recall):
                    snip = ref.text.strip()[:28] + ("…" if len(ref.text.strip()) > 28 else "")
                    if m.speaker == "self":
                        txt = f"[引用回复] {snip}｜{txt}"
                        is_meta_tag = True
                    else:
                        txt = f"(回复「{snip}」) {txt}"
            if (
                buckets
                and buckets[-1]["speaker"] == m.speaker
                and abs((at_cst - buckets[-1]["last_at"]).total_seconds()) <= 180.0
            ):
                buckets[-1]["last_at"] = at_cst
                if is_meta_tag:
                    buckets[-1]["tags"].append(txt)
                else:
                    buckets[-1]["lines"].append(txt)
            else:
                buckets.append(
                    {
                        "speaker": m.speaker,
                        "first_at": at_cst,
                        "last_at": at_cst,
                        "lines": [] if is_meta_tag else [txt],
                        "tags": [txt] if is_meta_tag else [],
                    }
                )

        # Pop ALL trailing unread `speaker == "user"` buckets (preserving every bucket >3m apart!)
        trailing_user_buckets: list[dict[str, Any]] = []
        while buckets and buckets[-1]["speaker"] == "user":
            trailing_user_buckets.append(buckets.pop())
        trailing_user_buckets.reverse()

        # Drop any leading assistant turns so native message history always starts with `user`
        while buckets and buckets[0]["speaker"] != "user":
            buckets.pop(0)

        def _render_self_bucket(b: dict[str, Any]) -> str:
            parts_s: list[str] = []
            if b["lines"]:
                parts_s.append("<说>\n" + "\n".join(b["lines"]) + "\n</说>")
            if b["tags"]:
                parts_s.extend(b["tags"])
            return "\n".join(parts_s)

        # Merge adjacent same-role buckets (e.g. proactive self messages) for strict alternation
        merged: list[dict[str, Any]] = []
        for b in buckets:
            role = "user" if b["speaker"] == "user" else "assistant"
            stamp = b["first_at"].strftime("%m-%d %H:%M")
            if role == "user":
                body = "\n".join([*b["lines"], *b["tags"]])
                content = f"[{stamp}] {body}"
            else:
                content = _render_self_bucket(b)
            if not content:
                continue
            if merged and merged[-1]["role"] == role:
                if role == "assistant" and merged[-1]["content"].endswith("</说>") and content.startswith("<说>\n"):
                    prev_inner = merged[-1]["content"].removesuffix("\n</说>")
                    add_inner = content.removeprefix("<说>\n")
                    merged[-1]["content"] = f"{prev_inner}\n{add_inner}"
                else:
                    merged[-1]["content"] = f"{merged[-1]['content']}\n{content}"
                merged[-1]["last_at"] = b["last_at"]
            else:
                merged.append(
                    {"role": role, "content": content, "first_at": b["first_at"], "last_at": b["last_at"]}
                )

        # Ensure history ends on `assistant` before the final volatile `user` message (safety net: prepend, never discard!)
        extra_trailing_texts: list[tuple[datetime, str]] = []
        while merged and merged[-1]["role"] != "assistant":
            popped = merged.pop()
            extra_trailing_texts.append((popped["first_at"], popped["content"]))
        extra_trailing_texts.reverse()

        prev_last_at: datetime | None = merged[-1]["last_at"] if merged else None
        history_messages = [{"role": m["role"], "content": m["content"]} for m in merged]

        def _fmt_gap(a: datetime | None, b: datetime) -> str:
            if a is None:
                return ""
            mins = (b - a).total_seconds() / 60.0
            if mins < 20.0:
                return ""
            if mins < 90.0:
                return (
                    f"（距离上一条消息已过去约 {int(round(mins))} 分钟——"
                    "刚才之前提过准备去做的随手小事如接水/买东西此刻早已做完，绝不要隔这么久还演成“刚起身去做”）\n"
                )
            hrs = mins / 60.0
            return (
                f"（距离上一条消息已过去约 {hrs:.1f} 小时——"
                "前面聊过的旧状态和随手小事早已过去，按此刻真实时间自然接续）\n"
            )

        if trailing_user_buckets or extra_trailing_texts:
            first_at = (
                extra_trailing_texts[0][0]
                if extra_trailing_texts
                else trailing_user_buckets[0]["first_at"]
            )
            gap_note = _fmt_gap(prev_last_at, first_at)
            arrival_prefix = f"{sensory_arrival_note.strip()}\n" if (sensory_arrival_note or "").strip() else ""
            formatted_blocks: list[str] = [txt for _, txt in extra_trailing_texts]
            for ub in trailing_user_buckets:
                ub_stamp = ub["first_at"].strftime("%m-%d %H:%M")
                ub_body = "\n".join([*ub["lines"], *ub["tags"]])
                if ub_body:
                    formatted_blocks.append(f"[{ub_stamp}] {ub_body}")
            header = "【对方刚刚发来的新消息】" if is_inbound else "【对方上一条尚未回复的消息】"
            latest_block = f"{header}\n{arrival_prefix}{gap_note}" + "\n".join(formatted_blocks)
        elif is_inbound and (sensory_arrival_note or "").strip():
            # Deferred unread user message drained after an intervening self check-in: preserve arrival note!
            latest_user_lines = [
                f"[{m.at.astimezone(SHANGHAI_TZ).strftime('%m-%d %H:%M')}] {m.text.strip()}"
                for m in visible[-6:]
                if m.speaker == "user"
            ]
            tail_txt = "\n".join(latest_user_lines[-3:]) if latest_user_lines else "（见上方未读消息）"
            latest_block = f"【对方刚刚发来的新消息】\n{sensory_arrival_note.strip()}\n{tail_txt}"
        else:
            gap_note = _fmt_gap(prev_last_at, now_cst)
            latest_block = (
                f"【此刻 QQ 窗口状态】\n{gap_note}（上方对话即为近期 QQ 聊天记录，对方目前没有发新消息。）"
                if history_messages
                else ""
            )

        return history_messages, latest_block

    async def _build_sensory_prompt(
        self,
        *,
        now_cst: datetime,
        wakeup_kind: str,
        world_block: str,
        qq_feed_block: str,
        query_hint: str,
        web_search_result: str = "",
        native_history_mode: bool = False,
        latest_burst_block: str = "",
        energy_level: float | None = None,
        phasic_jolt: bool = False,
    ) -> str:
        is_inbound = "inbound" in (wakeup_kind or "").lower()
        sections: list[str] = []

        raw_feed = (qq_feed_block or "").strip()
        if not native_history_mode and raw_feed:
            deferred_ids = set() if is_inbound else _deferred_sensory_msg_ids(self.store)
            aligned_visible = [
                m
                for m in self.store.recent_messages(limit=24)
                if not (m.recalled and not m.seen_before_recall)
                and (m.text or "").strip()
                and not (m.id is not None and m.id in deferred_ids)
                and not (
                    m.speaker == "self"
                    and len(m.text.strip()) > 16
                    and m.text.strip()[:16] not in raw_feed
                )
            ]
            sleep_reset = self._latest_sleep_reset_at()
            recent_qq_msgs = [
                m
                for m in aligned_visible
                if getattr(m, "modality", "text") in {"text", "voice"}
                and (
                    (m_at := to_shanghai(getattr(m, "at", None))) is None
                    or (m_at <= now_cst and (sleep_reset is None or m_at >= sleep_reset))
                )
            ]
        else:
            recent_qq_msgs = select_visible_chat_messages(
                self.store,
                now_cst=now_cst,
                is_inbound=is_inbound,
            )
        recent_qq_visible = [m.text for m in recent_qq_msgs]
        recent_qq_self_texts = [m.text for m in recent_qq_msgs if m.speaker == "self"]
        # Pass ONLY world-event bullet lines (`- [...]`) for single-point projection of concrete_anchors —
        # NEVER static metadata headers (`当前时间：`, `地点与活动：`, `近期生活据点：`)!
        world_event_bullets = [
            ln.strip()
            for ln in (world_block or "").splitlines()
            if ln.strip().startswith("- [")
        ]
        nb_block = render_notebook(
            self.notebook,
            counterpart_name=self.config.counterpart_name,
            now_cst=now_cst,
            recent_qq_texts=recent_qq_visible,
            recent_self_texts=recent_qq_self_texts,
            extra_covered_texts=world_event_bullets,
        )
        inner_thread = self._render_active_inner_thread(now_cst=now_cst)
        if inner_thread:
            nb_block += inner_thread
        sections.append(f"【我的内心手账】\n{nb_block}")

        if (world_block or "").strip():
            sections.append(f"【此刻现实世界与身体状态】\n{world_block.strip()}")

        # Memory & cognitive boundary section (upgraded unified 6D + BGE multi-cue recall!)
        silence_h = self._compute_silence_gap_hours(now_cst, is_inbound=is_inbound)
        texture_cue = self._measure_multiweek_interaction_texture(now_cst=now_cst)
        affect_dims = infer_active_affect_dims(
            self.notebook.current_mood,
            self.notebook.dominant_tide,
        )
        recall_query = self._build_multicue_recall_query(
            query_hint=query_hint,
            recent_qq_texts=recent_qq_visible,
            world_block=world_block,
            is_inbound=is_inbound,
            recent_qq_messages=recent_qq_msgs,
            now_cst=now_cst,
        )
        prospective = self.memory.prospective_countdown_cues(now_cst)
        # Resolve live physiological energy (using live Borbély equilibrium on direct calls too!)
        # and pure structural VAN phasic salience circuit-breaker (ZERO keyword lists!).
        if energy_level is None:
            raw_emb_kv = self.store.load_kv("embodied_state")
            if isinstance(raw_emb_kv, dict):
                from .models import EmbodiedState
                from .world_engine import compute_borbely_energy

                emb_obj = EmbodiedState.from_dict(raw_emb_kv)
                if emb_obj.asleep:
                    eff_energy = 0.05
                elif emb_obj.updated_at is not None:
                    stale_m = max(
                        0.0,
                        (now_cst - emb_obj.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0,
                    )
                    if stale_m > 1.0:
                        live_aw = min(24.0, emb_obj.awake_hours + stale_m / 60.0)
                        e_eq = compute_borbely_energy(
                            awake_hours=live_aw,
                            sleep_debt_hours=emb_obj.sleep_debt_hours,
                            local=now_cst,
                            asleep=False,
                            slept_well=emb_obj.slept_well,
                        )
                        alpha = min(1.0, stale_m / 30.0)
                        eff_energy = round(emb_obj.energy_level * (1.0 - alpha) + e_eq * alpha, 4)
                    else:
                        eff_energy = float(emb_obj.energy_level)
                else:
                    eff_energy = float(emb_obj.energy_level)
            else:
                eff_energy = 0.78
        else:
            try:
                ef = float(energy_level)
                eff_energy = max(0.05, min(1.0, ef)) if math.isfinite(ef) else 0.78
            except (TypeError, ValueError):
                eff_energy = 0.78

        logical_turns = self._collect_logical_chat_turns(recent_qq_msgs, now_cst=now_cst)
        user_logical_turns = [txt for _, spk, txt in logical_turns if spk == "user"]
        has_bilateral_exchange = len(user_logical_turns) >= 2
        if has_bilateral_exchange:
            chain_texts = [txt for _, _, txt in logical_turns]
            chain_substantive_count = sum(1 for txt in chain_texts if len(txt) >= 22)
            # Active multi-round bilateral dialogue (>=3 back-and-forth exchanges) counts as ongoing deep chain
            # even when individual replies are brisk (<22 chars), while a 1-turn self monologue never does!
            if len(logical_turns) >= 6 and len(user_logical_turns) >= 3:
                chain_substantive_count = max(chain_substantive_count, 2)
        else:
            # Single-turn casual ping + Celia's own multi-bubble reply must NEVER self-trip VAN `ongoing_deep_chain`!
            chain_texts = user_logical_turns
            chain_substantive_count = 0
        has_acute_tension_affect = any(d in _ACUTE_TENSION_AFFECT_DIMS for d in affect_dims)
        van_tripped, _van_reason = compute_stimulus_salience(
            query_hint or "",
            prospective_cues=prospective,
            concrete_anchors=self.notebook.concrete_anchors,
            open_causal_summaries=world_event_bullets,
            chain_texts=chain_texts,
            wakeup_kind=wakeup_kind,
            has_dominant_tide=bool((self.notebook.dominant_tide or "").strip()),
            has_active_affect=has_acute_tension_affect,
            silence_gap_hours=silence_h,
        )
        effective_phasic_jolt = bool(phasic_jolt or van_tripped)
        low_bandwidth = (eff_energy < 0.38) and (not effective_phasic_jolt)

        # Dynamic deep-water recall bandwidth driven purely by structural cues (ZERO keyword lists!):
        # Low tonic energy narrows ONLY non-focal 20y tangential essays; direct episodic/fact recall
        # and recent_facts stay at 100% full sensitivity (ZERO mechanical amnesia!).
        is_substantive_deep_turn = (not low_bandwidth) and (
            (not is_inbound)
            or effective_phasic_jolt
            or len((query_hint or "").strip()) >= 24
            or chain_substantive_count >= 2
            or has_acute_tension_affect
            or bool((self.notebook.dominant_tide or "").strip())
            or silence_h >= 18.0
        )
        recall_k_pre = 1 if low_bandwidth else (2 if is_substantive_deep_turn else 1)
        recall_k_epi = 3 if is_substantive_deep_turn else 2
        recall_k_sem = 2
        recall_pre_chars = 180 if low_bandwidth else (460 if is_substantive_deep_turn else 220)
        # Only pass silence_gap_hours as an attachment-silence resonance signal when it truly reflects
        # prolonged silence (>=36h) or active emotional tension/asymmetry (prevents ordinary 20h overnight
        # spacing between normal friendly chats from triggering abandonment trauma arcs!).
        recall_silence_h = self._effective_recall_silence_hours(
            silence_h,
            has_acute_tension=has_acute_tension_affect,
            has_asymmetry=bool(texture_cue),
        )
        if self.notebook.idioculture and hasattr(self.memory, "sync_idioculture_memories"):
            try:
                await self.memory.sync_idioculture_memories(
                    self.notebook.idioculture,
                    now=now_cst,
                    supersede_removed=False,
                )
            except Exception:
                pass
        visible_exclude_turns: list[str] = []
        prev_vis_spk = ""
        prev_vis_at: datetime | None = None
        cur_vis_parts: list[str] = []
        for m in recent_qq_msgs:
            txt_m = (m.text or "").strip()
            if not txt_m:
                continue
            m_at = to_shanghai(getattr(m, "at", None))
            if (
                cur_vis_parts
                and m.speaker == prev_vis_spk
                and prev_vis_at is not None
                and m_at is not None
                and abs((m_at - prev_vis_at).total_seconds()) <= 180.0
            ):
                cur_vis_parts.append(txt_m)
                prev_vis_at = m_at
            else:
                if cur_vis_parts:
                    visible_exclude_turns.append(" ".join(cur_vis_parts))
                cur_vis_parts = [txt_m]
                prev_vis_spk = m.speaker
                prev_vis_at = m_at
        if cur_vis_parts:
            visible_exclude_turns.append(" ".join(cur_vis_parts))
        # Zero time-window blackout: pass items already rendered elsewhere on this turn (plus visible
        # aligned chat turns as non-private cues) so `spontaneous_recall` skips them BEFORE top-k
        # slicing and recovers them immediately when scrolled off (never masking {"self"} secrets!).
        already_projected = [
            *world_event_bullets,
            *self.notebook.concrete_anchors[-10:],
            *prospective,
            *(t for t in visible_exclude_turns if not has_private_projection_marker(t)),
        ]
        try:
            recalled = await self.memory.spontaneous_recall(
                recall_query,
                now=now_cst,
                silence_gap_hours=recall_silence_h,
                unresolved_texts=self.notebook.lingering_thoughts,
                active_affect_dims=affect_dims,
                relational_asymmetry=bool(texture_cue),
                top_k_prehistory=recall_k_pre,
                top_k_episodic=recall_k_epi,
                top_k_semantic=recall_k_sem,
                prehistory_max_chars=recall_pre_chars,
                exclude_texts=already_projected,
                low_bandwidth=low_bandwidth,
            )
        except TypeError:
            try:
                recalled = await self.memory.spontaneous_recall(
                    recall_query,
                    now=now_cst,
                    silence_gap_hours=recall_silence_h,
                    unresolved_texts=self.notebook.lingering_thoughts,
                    active_affect_dims=affect_dims,
                    relational_asymmetry=bool(texture_cue),
                    top_k_prehistory=recall_k_pre,
                    top_k_episodic=recall_k_epi,
                    top_k_semantic=recall_k_sem,
                    prehistory_max_chars=recall_pre_chars,
                    low_bandwidth=low_bandwidth,
                )
            except TypeError:
                try:
                    recalled = await self.memory.spontaneous_recall(
                        recall_query,
                        now=now_cst,
                        silence_gap_hours=recall_silence_h,
                        unresolved_texts=self.notebook.lingering_thoughts,
                        active_affect_dims=affect_dims,
                        relational_asymmetry=bool(texture_cue),
                        top_k_prehistory=recall_k_pre,
                        top_k_episodic=recall_k_epi,
                        top_k_semantic=recall_k_sem,
                        prehistory_max_chars=recall_pre_chars,
                    )
                except TypeError:
                    recalled = await self.memory.spontaneous_recall(
                        recall_query or query_hint,
                        now=now_cst,
                        silence_gap_hours=recall_silence_h,
                        unresolved_texts=self.notebook.lingering_thoughts,
                    )

        mem_lines: list[str] = []
        if prospective:
            mem_lines.append(
                "临近日程与记挂：\n"
                + "\n".join(f"- {c}" for c in prospective)
            )
        if recalled:
            # Unified visible-window asymmetric coverage (no 30m window, no symmetric min()).
            nb_cover_refs: list[tuple[bool, str, set[str]]] = []
            for raw_blk in (nb_block, world_block or ""):
                for raw_ln in raw_blk.splitlines():
                    ln_priv = has_private_projection_marker(raw_ln)
                    st_ln = _strip_prompt_line_tags(raw_ln)
                    if len(st_ln) >= 4:
                        nb_cover_refs.append((ln_priv, st_ln, _prehistory_content_bigrams(st_ln)))

            vis_self_clean = [_strip_prompt_line_tags(t) for t in recent_qq_self_texts if len(_strip_prompt_line_tags(t)) >= 4]
            vis_self_bi: set[str] = set()
            for st_s in vis_self_clean:
                vis_self_bi.update(_prehistory_content_bigrams(st_s))
            vis_all_clean = [_strip_prompt_line_tags(t) for t in recent_qq_visible if len(_strip_prompt_line_tags(t)) >= 4]
            vis_all_bi: set[str] = set()
            for st_a in vis_all_clean:
                vis_all_bi.update(_prehistory_content_bigrams(st_a))

            uniq_recalled: list[str] = []
            for r in recalled:
                is_priv_rec = (
                    has_private_projection_marker(r)
                    or r.startswith("[脑海里一直留着的个人看法/梗]")
                )
                is_sem_rep = r.startswith(
                    ("[脑海里一直留着的个人看法/梗]", "[之前聊着聊着一起想明白的看法/梗]")
                )
                is_sem_or_idio = is_sem_rep or r.startswith("[我们之间的老梗/默契]")
                is_20y = r.startswith(("[20年过往共鸣", "[过往记忆·"))
                cand_check = r.split("（模糊印象：", 1)[0] if is_sem_rep else r
                cov_fn = _semantic_content_covered if is_sem_or_idio else _asymmetric_content_covered

                if any(
                    cov_fn(cand_check, ref_bi, (ref_txt,))
                    for ref_priv, ref_txt, ref_bi in nb_cover_refs
                    if not is_priv_rec or ref_priv
                ):
                    continue

                if is_20y:
                    if _asymmetric_content_covered(
                        r, vis_self_bi, vis_self_clean, min_shared=10, min_ratio=0.16
                    ):
                        continue
                else:
                    use_vis_all = r.startswith(("[之前聊着聊着一起想明白的看法/梗]", "[我们之间的老梗/默契]"))
                    qq_bi_pool = vis_all_bi if use_vis_all else vis_self_bi
                    qq_txt_pool = vis_all_clean if use_vis_all else vis_self_clean
                    if cov_fn(cand_check, qq_bi_pool, qq_txt_pool):
                        if is_sem_rep and "（模糊印象：" in r:
                            orig_part = r.split("（模糊印象：", 1)[1].rstrip("）").strip()
                            if orig_part and not _asymmetric_content_covered(
                                orig_part, qq_bi_pool, qq_txt_pool
                            ):
                                uniq_recalled.append(f"[刚才聊到的看法模糊印象] {orig_part}")
                        continue

                uniq_recalled.append(r)
                rs = _strip_prompt_line_tags(cand_check)
                if len(rs) >= 6:
                    nb_cover_refs.append((is_priv_rec, rs, _prehistory_content_bigrams(rs)))
            if uniq_recalled:
                mem_lines.append(
                    "此刻脑海里自然浮现的联想记忆：\n" + "\n".join(f"- {r}" for r in uniq_recalled)
                )
        if is_inbound:
            mismatch = self.memory.detect_prior_knowledge_mismatch(query_hint)
            if mismatch:
                mem_lines.append(mismatch)
            rhythm_cue = self._measure_counterpart_rhythm_cue(
                now_cst=now_cst, query_hint=query_hint
            )
            if rhythm_cue:
                mem_lines.append(rhythm_cue)
            entropy_cue = self._measure_inbound_entropy_cue(query_hint=query_hint)
            if entropy_cue:
                mem_lines.append(entropy_cue)

        if texture_cue:
            mem_lines.append(texture_cue)

        if mem_lines:
            sections.append("【记忆与心智边界】\n" + "\n\n".join(mem_lines))

        if native_history_mode:
            if (latest_burst_block or "").strip():
                sections.append(latest_burst_block.strip())
        elif (qq_feed_block or "").strip():
            sections.append(f"【手机 QQ 感官窗口】\n{qq_feed_block.strip()}")

        # Place factual self-echo / sticker cadence awareness RIGHT AFTER the incoming QQ burst
        # (highest-recency slot before generation) so it overrides in-context induction heads.
        rep_cue = self._measure_self_repetition_cue(now=now_cst)
        if rep_cue:
            sections.append(rep_cue)

        if (web_search_result or "").strip():
            sections.append(
                "【刚查到的网页搜索结果】\n"
                f"{web_search_result.strip()}"
            )

        # Volatile-tail rotating voice texture + DeepSeek-collected living lexicon (0ms local;
        # strictly outside static_prefix so OpenRouter KV cache hit rate stays intact!).
        if self.output_mode == "plain_tags":
            voice_soil = sample_volatile_voice_soil(
                self.store,
                now_cst=now_cst,
                wakeup_kind=wakeup_kind,
                current_mood=self.notebook.current_mood,
            )
            if voice_soil:
                sections.append(voice_soil)

        if (
            not is_inbound
            and hasattr(self.store, "has_user_message")
            and not self.store.has_user_message()
        ):
            sections.append(
                "（我们目前还没有真正开始过私聊对话，对方至今尚未发过一条消息。）"
            )

        cp = self.config.counterpart_name
        wk = (wakeup_kind or "").strip().lower()
        is_plain = self.output_mode == "plain_tags"
        silent_cue = "不写 <说> 块" if is_plain else "把 messages 设为 []"
        speak_cue = "写进 <说>...</说>" if is_plain else "填 messages"
        life_cue = "[现实去做]" if is_plain else "life_intention"
        recall_cue = "[撤回上一条] 是" if is_plain else "recall_own_last: true"
        aftermath_cue = "[反悔复盘]" if is_plain else "aftermath_seconds"
        proactive_compass = (
            "\n（眼下并没有人催我发消息，想不想主动给手机另一头的他发 QQ、还是安静过自己的生活，全凭我此刻真实的心境、手头处境与两人的相处温度。）"
        )
        if is_inbound:
            sections.append(
                "【此刻唤醒情境】\n"
                f"手机亮了一下，弹出{cp}刚发来的 QQ 消息（见上方最新消息）。"
            )
        elif "come_back" in wk:
            cb_note = f"此前记下的补聊备忘：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{cb_note}"
                f"我之前记着待会儿回来找{cp}补聊的时间差不多到了。看眼此刻的处境、手头状态和聊天窗口，"
                f"想聊就自然{speak_cue}，不发就{silent_cue}。"
            )
        elif "short_continue" in wk:
            cont_note = f"刚才脑海里顺着往下想的半截念头：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            cont_tag = "[几秒后接着说]" if is_plain else "continue_seconds"
            sections.append(
                "【此刻唤醒情境】\n"
                f"{cont_note}"
                f"我几秒前刚先发了一句（见上方 QQ 记录末尾），{cp}此刻还没插新话进来。"
                f"顺着刚才没想完/没说完的思路接着{speak_cue}，或者{silent_cue}保持安静。"
                f"⚠️不要重复刚才已经发出去的字，也不要连续套娃设置 {cont_tag}。"
            )
        elif "self_aftermath" in wk:
            sections.append(
                "【此刻唤醒情境】\n"
                f"我几十秒前刚发出去的话还留在{cp}手机屏幕上（见上方 QQ 记录末尾），{cp}目前还没回，现在仍在 QQ 2 分钟撤回窗内。"
                f"回看一眼刚发的字：可以{silent_cue}，也可以用 {recall_cue} 撤回最后一条，或者另发新内容；"
                f"⚠️不要把刚才已经发在对面屏幕上的原话重复再发一遍，也不要再设置 {aftermath_cue}。"
            )
        elif "afterglow" in wk:
            spark_line = f"刚才心里还悬着的那股念头：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{spark_line}"
                f"刚才那段互动停下来后已经过去了一阵子，{cp}没有再发新消息（见上方时间与 QQ 窗口）。"
                f"我此刻忙着眼前的事或随手瞥了眼安静的手机，脑海里自然回味起刚才那段对话。想把念头留在心里就{silent_cue}，想找他说话就{speak_cue}。"
            )
        elif "hot_lull" in wk:
            span_txt = query_hint.strip() or "十几分钟"
            sections.append(
                "【此刻唤醒情境】\n"
                f"刚才还在你一句我一句聊着，我回完最后那句已经过去约 {span_txt}，{cp}一直没有新消息（见上方 QQ 窗口）。"
                f"随手瞄了一眼静下来的屏幕，继续做自己的事（{silent_cue}）还是主动发句消息（{speak_cue}），全凭我此刻真实想法。"
            )
        elif "world_interaction" in wk:
            notice_line = f"刚刚手机弹出一条通知：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{notice_line}"
                f"这是{cp}在现实世界里突然发来的心意/外卖/转账或包裹（若此前聊天里没提过，我此前并不知情）。"
                f"按我此刻真实的感受与手头处境回应（在 QQ 上回应{speak_cue}，现实里怎么处理写进 {life_cue}）。"
            )
        elif "quiet_rumination" in wk:
            spark_line = f"此刻思绪触点：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{spark_line}"
                f"距离上一次和{cp}聊天已经隔了很久（见上方时间间隔），我此刻一个人静下来，脑海里又反复翻起前面说过的话和心里挂着的那股念头。"
                f"顺着此刻真实的情绪在心里诚实消化，想自己留着就{silent_cue}，想主动找{cp}说话就{speak_cue}。"
            )
        elif "spontaneous_resonance" in wk:
            spark_line = f"触动我的瞬间：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{spark_line}"
                f"我刚刚在日常里触景生情，被某个真实细节勾起了联想或心里挂着的事。现实行动写进 {life_cue}；"
                f"想给{cp}发 QQ 就{speak_cue}（标着「尚未向{cp}提过」「私下未提」的事他并不知道前情），不发就{silent_cue}，绝不要错把对身边人说的话发进 QQ。"
                f"{proactive_compass}"
            )
        elif "prospective_reminder" in wk:
            spark_line = f"脑海里浮现的记挂：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{spark_line}"
                f"我之前记挂的一件事正好到了时间节点。想找{cp}说一句就{speak_cue}，不发就{silent_cue}。"
                f"{proactive_compass}"
            )
        elif "circadian_wake" in wk or "circadian_winddown" in wk:
            phase_txt = "刚睡醒的清晨节点" if "wake" in wk else "夜深泛困、准备收尾一天的节点"
            sections.append(
                "【此刻唤醒情境】\n"
                f"现在是我{phase_txt}。感受一下此刻真实的身体状态、心情和今日安排，接下来现实里要做的事写进 {life_cue}；"
                f"想给{cp}发 QQ 就{speak_cue}，不发就{silent_cue}。"
                f"{proactive_compass}"
            )
        elif "solitary_spillover" in wk:
            spark_line = f"刚才自己消化完一件事后，心里自然闪过的念头：{query_hint.strip()}\n" if (query_hint or "").strip() else ""
            sections.append(
                "【此刻唤醒情境】\n"
                f"{spark_line}"
                f"我刚刚先为自己经历完一件事，脑海里自然想到了手机另一头的{cp}。"
                f"想发给他就{speak_cue}（他还不了解这件事和人物前情），拿起来又觉得算了就{silent_cue}。"
            )
        elif "world_event" in wk:
            sections.append(
                "【此刻唤醒情境】\n"
                f"刚刚我现实生活里新发生了一件事（见上方世界状态最新一条，目前【尚未向{cp}提过】）。"
                f"现实里的行动写进 {life_cue}；想拿手机给{cp}发 QQ 私聊就{speak_cue}（他并不知道这件事和人物身份），不发就{silent_cue}，"
                f"绝不要错把对身边人说的话或微信群回复发进 QQ。"
                f"{proactive_compass}"
            )
        else:
            sections.append(
                "【此刻唤醒情境】\n"
                f"现在是我日常生活的自然间隙（并非{cp}刚发来消息）。感受此刻的心情、今日经历与近期聊天脉络："
                f"现实里要做的事或对身边室友/朋友/微信群的回应写进 {life_cue}；"
                f"想拿手机主动给{cp}发 QQ 私聊就{speak_cue}（标着「尚未向{cp}提过」「私下未提」的事他并不知道前情），"
                f"不发就{silent_cue}，绝不要错把对身边人说的话发进 QQ。"
                f"{proactive_compass}"
            )

        if native_history_mode:
            native_extra_lines: list[str] = []
            copresence = (
                self.store.active_shared_copresence(now_cst)
                if hasattr(self.store, "active_shared_copresence")
                else ""
            )
            if copresence:
                native_extra_lines.append(f"当前共同看着的内容：{copresence}")
            if hasattr(self.store, "pending_wakes"):
                pending_cb = [
                    w for w in self.store.pending_wakes() if getattr(w, "kind", "") == "come_back"
                ]
                if pending_cb:
                    cb_parts = [
                        f"{w.due_at.astimezone(SHANGHAI_TZ).strftime('%H:%M')}（{w.note}）"
                        for w in pending_cb[:3]
                    ]
                    native_extra_lines.append("此前记着待会儿补聊的念头：" + "；".join(cb_parts))
            if native_extra_lines and sections:
                sections[-1] = sections[-1] + "\n" + "\n".join(native_extra_lines)

        return "\n\n".join(sections)

    async def _filter_unresolved_by_cues(self, items: list[str], cues: list[str]) -> list[str]:
        """Drop notebook entries matched by resolution cues (substring, bigram paraphrase, or lazy BGE)."""
        embed_fn = getattr(self.memory, "embed_text", None)
        return await filter_unresolved_by_cues(items, cues, embed_fn=embed_fn)

    async def _embed_cue_map(self, cues: list[str]) -> dict[str, list[float] | None]:
        out: dict[str, list[float] | None] = {}
        embed_fn = getattr(self.memory, "embed_text", None)
        if not cues or embed_fn is None:
            return out
        for cue in cues:
            if len(cue.strip()) < 2:
                continue
            try:
                out[cue] = await embed_fn(cue)
            except Exception:
                out[cue] = None
        return out

    async def _complete_prospective_cues(self, cues: list[str], *, now_cst: datetime) -> None:
        if not cues or not hasattr(self.memory, "complete_matching_prospective"):
            return
        cue_embs = await self._embed_cue_map(cues)
        try:
            self.memory.complete_matching_prospective(cues, now=now_cst, cue_embeddings=cue_embs)
        except TypeError:
            self.memory.complete_matching_prospective(cues, now=now_cst)

    def resolve_lingering_by_indices(
        self,
        indices: list[int] | tuple[int, ...] | set[int],
        *,
        expected_texts: dict[int, str] | None = None,
        now: datetime | None = None,
    ) -> int:
        """Clear lingering_thoughts resolved by WorldEngine progress while preserving MindCore ownership."""
        if not indices:
            return 0
        now_cst = to_shanghai(now) or self._clock.now()
        latest_nb = self.store.load_notebook()
        if latest_nb.updated_at is not None and (
            self.notebook.updated_at is None or latest_nb.updated_at > self.notebook.updated_at
        ):
            self.notebook = latest_nb
        cur = list(self.notebook.lingering_thoughts)
        if not cur:
            return 0
        to_drop_idx: set[int] = set()
        to_drop_texts: set[str] = set()
        for raw_i in indices:
            try:
                idx = int(raw_i)
            except (TypeError, ValueError):
                continue
            if expected_texts and idx in expected_texts:
                exp_t = expected_texts[idx]
                if 0 <= idx < len(cur) and cur[idx] == exp_t:
                    to_drop_idx.add(idx)
                elif exp_t in cur:
                    to_drop_texts.add(exp_t)
            elif 0 <= idx < len(cur):
                to_drop_idx.add(idx)
        if not to_drop_idx and not to_drop_texts:
            return 0
        kept: list[str] = []
        removed_texts: list[str] = []
        for idx, txt in enumerate(cur):
            if idx in to_drop_idx or txt in to_drop_texts:
                removed_texts.append(txt)
            else:
                kept.append(txt)
        removed = len(removed_texts)
        if removed > 0:
            self.notebook.lingering_thoughts = kept
            self._sync_working_memory_meta(now_cst=now_cst)
            self.store.save_notebook(self.notebook, at=now_cst)
            if hasattr(self.memory, "complete_matching_prospective"):
                self.memory.complete_matching_prospective(removed_texts, now=now_cst)
        return removed

    def _upsert_concrete_anchor(self, clean_body: str, dated_entry: str) -> bool:
        """Upsert a concrete anchor into `LivingNotebook.concrete_anchors`; returns True when newly added."""
        dup_idx: int | None = None
        for idx_a, existing_a in enumerate(self.notebook.concrete_anchors):
            ex_body = _strip_prompt_line_tags(existing_a)
            if ex_body and (
                clean_body == ex_body
                or _is_near_duplicate_thought(clean_body, ex_body)
            ):
                dup_idx = idx_a
                break
        if dup_idx is not None:
            self.notebook.concrete_anchors[dup_idx] = dated_entry
            return False
        self.notebook.concrete_anchors.append(dated_entry)
        self.notebook.concrete_anchors = self.notebook.concrete_anchors[-MAX_CONCRETE_ANCHORS:]
        return True

    async def _apply_notebook_update(
        self,
        action: MindAction,
        *,
        now_cst: datetime,
        wakeup_kind: str,
        chat_utterances: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        upd = action.notebook_update
        if not isinstance(upd, dict) or not upd:
            self._sync_working_memory_meta(now_cst=now_cst)
            self.store.save_notebook(self.notebook, at=now_cst)
            return

        stamp = now_cst.strftime("%m-%d %H:%M")
        is_shared = ("inbound" in (wakeup_kind or "").lower()) or bool(action.messages)
        added_lingering: set[str] = set()
        added_counterpart: set[str] = set()
        added_lingering_priv = not is_shared

        mood = _opt_str(upd.get("current_mood"))
        if mood:
            self.notebook.current_mood = mood[:120]

        rel = _opt_str(upd.get("relational_feel"))
        if rel:
            self.notebook.relational_feel = rel[:220]

        res_knot_kws = _parse_cue_list(upd.get("resolved_knot_keyword"))
        if res_knot_kws:
            self.notebook.relational_knots = await self._filter_unresolved_by_cues(
                self.notebook.relational_knots, res_knot_kws
            )

        new_knot = _opt_str(upd.get("add_relational_knot"))
        if new_knot:
            clipped_k = _safe_clip_zh(_anchor_relative_dates(new_knot, now_cst), 100)
            if clipped_k:
                kept_knots = [
                    old_k
                    for old_k in self.notebook.relational_knots
                    if not _is_near_duplicate_thought(old_k, clipped_k)
                ]
                kept_knots.append(clipped_k)
                self.notebook.relational_knots = kept_knots[-MAX_RELATIONAL_KNOTS:]

        if "dominant_tide" in upd:
            raw_tide = upd.get("dominant_tide")
            if isinstance(raw_tide, str):
                cleaned_tide = raw_tide.strip()
                if not cleaned_tide or cleaned_tide.lower() in {"clear", "清空", "平复", "消散", "退潮", "无", "空"}:
                    self.notebook.dominant_tide = ""
                    self.store.save_kv("dominant_tide_updated_at", "", at=now_cst)
                elif cleaned_tide.lower() not in {"null", "none"}:
                    self.notebook.dominant_tide = cleaned_tide[:220]
                    self.store.save_kv("dominant_tide_updated_at", now_cst.isoformat(), at=now_cst)

        # Resolve cleared thoughts before adding any new ones (accept string OR list of cues)
        res_kws = _parse_cue_list(upd.get("resolved_thought_keyword"))
        if res_kws:
            self.notebook.lingering_thoughts = await self._filter_unresolved_by_cues(
                self.notebook.lingering_thoughts, res_kws
            )

        new_thought = _opt_str(upd.get("add_lingering_thought"))
        if new_thought:
            clipped = _safe_clip_zh(_anchor_relative_dates(new_thought, now_cst), 108)
            if clipped:
                # Replace near-duplicate or same-incident paraphrases in-place instead of snowballing.
                new_lt_bi = _thought_bigrams(clipped)
                new_lt_emb: list[float] | None = None
                if self.notebook.lingering_thoughts and hasattr(self.memory, "embed_text"):
                    try:
                        new_lt_emb = await self.memory.embed_text(clipped)
                    except Exception:
                        new_lt_emb = None
                kept_thoughts: list[str] = []
                for old_t in self.notebook.lingering_thoughts:
                    if _is_near_duplicate_thought(old_t, clipped):
                        continue
                    old_lt_bi = _thought_bigrams(old_t)
                    shared_lt, ov_lt = _bigram_overlap_ratio(new_lt_bi, old_lt_bi)
                    if ov_lt >= _THOUGHT_LEX_MIN:
                        continue
                    if new_lt_emb is not None and hasattr(self.memory, "embed_text"):
                        try:
                            old_lt_emb = await self.memory.embed_text(old_t)
                        except Exception:
                            old_lt_emb = None
                        if old_lt_emb and len(old_lt_emb) == len(new_lt_emb):
                            sim_lt = _cosine(new_lt_emb, old_lt_emb)
                            if sim_lt >= _THOUGHT_BGE_STRONG_MIN or (
                                shared_lt >= 1 and sim_lt >= _THOUGHT_BGE_WITH_BIGRAM_MIN
                            ):
                                continue
                    kept_thoughts.append(old_t)
                kept_thoughts.append(clipped)
                self.notebook.lingering_thoughts = kept_thoughts[-MAX_LINGERING_THOUGHTS:]
                added_lingering.add(clipped)
                matched_mem = (
                    self.memory.reconsolidate_recalled_match(
                        clipped,
                        now=now_cst,
                        known_by=None,
                        cue_emb=new_lt_emb,
                    )
                    if hasattr(self.memory, "reconsolidate_recalled_match")
                    else None
                )
                in_inbound = "inbound" in (wakeup_kind or "").lower()
                topic_grounded = (
                    _utterances_cover_thought(clipped, chat_utterances)
                    if chat_utterances is not None
                    else True
                )
                lt_priv = (
                    (not in_inbound)
                    or (not action.messages)
                    or (not topic_grounded)
                    or has_private_projection_marker(clipped)
                )
                if (
                    matched_mem is not None
                    and "user" not in matched_mem.known_by
                    and not _utterances_cover_thought(clipped, action.messages)
                ):
                    lt_priv = True
                added_lingering_priv = lt_priv

        # Symmetric live counterpart situation threads (zero-SOP memory background)
        res_cp_kws = _parse_cue_list(upd.get("resolved_counterpart_keyword"))
        if res_cp_kws:
            self.notebook.counterpart_threads = await self._filter_unresolved_by_cues(
                self.notebook.counterpart_threads, res_cp_kws
            )

        new_cp_thread = _opt_str(upd.get("update_counterpart_thread"))
        if new_cp_thread:
            clean_cp = _safe_clip_zh(
                _anchor_relative_dates(_LEADING_STAMP_RE.sub("", new_cp_thread).strip(), now_cst),
                84,
            )
            if clean_cp:
                dated_cp = f"[{now_cst.strftime('%m-%d')}] {clean_cp}"
                self.notebook.counterpart_threads = [
                    c
                    for c in self.notebook.counterpart_threads
                    if not _is_near_duplicate_thought(_strip_prompt_line_tags(c), clean_cp)
                ]
                self.notebook.counterpart_threads.append(dated_cp)
                self.notebook.counterpart_threads = self.notebook.counterpart_threads[
                    -MAX_COUNTERPART_THREADS:
                ]
                added_counterpart.add(dated_cp)

        new_idio = _opt_str(upd.get("add_idioculture") or upd.get("idioculture_add"))
        if new_idio:
            clipped = new_idio[:110]
            if clipped not in self.notebook.idioculture:
                self.notebook.idioculture.append(clipped)
            self.notebook.idioculture = self.notebook.idioculture[-MAX_IDIOCULTURE:]
            if hasattr(self.memory, "sync_idioculture_memories"):
                await self.memory.sync_idioculture_memories(
                    self.notebook.idioculture,
                    now=now_cst,
                    supersede_removed=True,
                )

        new_self = _opt_str(upd.get("add_self_narrative") or upd.get("self_narrative_add"))
        if new_self:
            clipped = new_self[:120]
            if clipped not in self.notebook.self_narrative:
                self.notebook.self_narrative.append(clipped)
            self.notebook.self_narrative = self.notebook.self_narrative[-MAX_SELF_NARRATIVE:]

        # Resolve settled undercurrents before adding/updating active ones (accept string OR list)
        res_u_kws = _parse_cue_list(upd.get("resolved_undercurrent_keyword"))
        if res_u_kws:
            self.notebook.undercurrents = await self._filter_unresolved_by_cues(
                self.notebook.undercurrents, res_u_kws
            )

        new_under = _opt_str(upd.get("update_undercurrent") or upd.get("add_undercurrent"))
        if new_under:
            clipped_u = new_under[:180]
            # Dedupe against near-duplicate or same-topic paraphrases so repeated updates supersede in-place.
            new_bi = _thought_bigrams(clipped_u)
            new_emb: list[float] | None = None
            clause_embs: list[tuple[set[str], list[float]]] = []
            if self.notebook.undercurrents and hasattr(self.memory, "embed_text"):
                try:
                    new_emb = await self.memory.embed_text(clipped_u)
                except Exception:
                    new_emb = None
            clauses_ready = False
            kept_unders: list[str] = []
            for old_u in self.notebook.undercurrents:
                if _is_near_duplicate_thought(old_u, clipped_u):
                    continue
                old_bi = _thought_bigrams(old_u)
                shared_u, ov_u = _bigram_overlap_ratio(new_bi, old_bi)
                if ov_u >= _UNDERCURRENT_LEX_MIN:
                    continue
                if (
                    new_emb is not None
                    and shared_u >= 1
                    and hasattr(self.memory, "embed_text")
                ):
                    try:
                        old_emb = await self.memory.embed_text(old_u)
                    except Exception:
                        old_emb = None
                    if old_emb and len(old_emb) == len(new_emb):
                        if _cosine(new_emb, old_emb) >= _UNDERCURRENT_BGE_MIN:
                            continue
                        # Compound sentence merging 2 existing threads: lazily check clause-level BGE match.
                        if not clauses_ready:
                            clauses_ready = True
                            raw_clauses = [
                                c.strip()
                                for c in re.split(r"[，,；;。！？!?]+", clipped_u)
                                if len(c.strip()) >= 8
                            ]
                            if 2 <= len(raw_clauses) <= 4:
                                for c_txt in raw_clauses:
                                    c_bi = _thought_bigrams(c_txt)
                                    if not c_bi:
                                        continue
                                    try:
                                        c_emb = await self.memory.embed_text(c_txt)
                                    except Exception:
                                        c_emb = None
                                    if c_emb and len(c_emb) == len(new_emb):
                                        clause_embs.append((c_bi, c_emb))
                        if any(
                            len(c_bi & old_bi) >= 1 and _cosine(c_emb, old_emb) >= _THOUGHT_BGE_WITH_BIGRAM_MIN
                            for c_bi, c_emb in clause_embs
                        ):
                            continue
                kept_unders.append(old_u)
            kept_unders.append(clipped_u)
            self.notebook.undercurrents = kept_unders[-MAX_UNDERCURRENTS:]
            if hasattr(self.memory, "reconsolidate_recalled_match"):
                self.memory.reconsolidate_recalled_match(
                    clipped_u,
                    now=now_cst,
                    known_by=None,
                    cue_emb=new_emb,
                )

        # Optional fact supersession if model explicitly flags a correction
        corr_old = _opt_str(upd.get("correct_fact_old_keyword"))
        corr_new = _opt_str(upd.get("correct_fact_new_text"))
        corr_obj = upd.get("correct_fact")
        if isinstance(corr_obj, dict):
            corr_old = _opt_str(corr_obj.get("old_keyword")) or corr_old
            corr_new = _opt_str(corr_obj.get("new_text")) or corr_new
        if corr_old and corr_new:
            corr_mem = self.memory.correct_fact(corr_old, corr_new, now=now_cst)
            corr_anchor_text = (getattr(corr_mem, "text", None) or "").strip() or _anchor_relative_dates(
                corr_new, now_cst
            )
            updated_anchors, anchors_changed = update_matching_concrete_anchors(
                self.notebook.concrete_anchors,
                corr_old,
                corr_anchor_text,
                now_cst=now_cst,
                is_private=(
                    "user" not in corr_mem.known_by
                    if corr_mem is not None and hasattr(corr_mem, "known_by")
                    else False
                ),
            )
            if anchors_changed:
                self.notebook.concrete_anchors = updated_anchors

        # Resolve completed/outdated concrete anchors from active notebook view (episodic_memories stay intact!)
        res_anchor_kws = _parse_cue_list(upd.get("resolved_anchor_keyword"))
        if res_anchor_kws:
            self.notebook.concrete_anchors = await self._filter_unresolved_by_cues(
                self.notebook.concrete_anchors, res_anchor_kws
            )

        # Fulfill matching future prospective schedules early (retaining memory text!)
        prosp_clear_cues = [*res_kws, *res_anchor_kws, *res_cp_kws]
        if prosp_clear_cues:
            await self._complete_prospective_cues(prosp_clear_cues, now_cst=now_cst)

        # Concrete anchors: bounded dated entries in notebook + persisted to episodic MemoryRiver!
        raw_anchors = upd.get("new_concrete_anchor")
        anchor_texts: list[str] = []
        if isinstance(raw_anchors, list):
            anchor_texts = [a for x in raw_anchors if (a := _opt_str(x)) is not None]
        else:
            single = _opt_str(raw_anchors)
            if single:
                anchor_texts = [single]

        known_by = {"self", "user"} if is_shared else {"self"}

        for anchor in anchor_texts:
            clean_anchor = _anchor_relative_dates(_LEADING_STAMP_RE.sub("", anchor).strip(), now_cst)
            if not clean_anchor:
                continue
            dated_entry = (
                f"[{stamp}] {_safe_clip_zh(clean_anchor, 116)}"
                if is_shared
                else f"[{stamp}·私下未提] {_safe_clip_zh(clean_anchor, 110)}"
            )
            if not self._upsert_concrete_anchor(clean_anchor, dated_entry):
                continue
            prospective_dt = extract_prospective_datetime(clean_anchor, now_cst)
            await self.memory.add_episodic(
                kind="episodic_chat" if is_shared else "episodic_world",
                text=clean_anchor,
                occurred_at=now_cst,
                known_by=known_by,
                prospective_at=prospective_dt,
                embed=True,
            )

        self._sync_working_memory_meta(
            now_cst=now_cst,
            new_lingering=added_lingering,
            new_lingering_private=added_lingering_priv,
            new_counterpart=added_counterpart,
        )
        self.store.save_notebook(self.notebook, at=now_cst)

    async def think(
        self,
        *,
        now: datetime,
        wakeup_kind: str,
        world_block: str,
        qq_feed_block: str,
        query_hint: str,
        image_data_urls: list[str] | None = None,
        web_search_result: str = "",
        energy_level: float | None = None,
        phasic_jolt: bool = False,
        sensory_arrival_note: str = "",
    ) -> tuple[MindAction, CallTelemetry]:
        """Execute one continuous mind wakeup (unified static KV prefix -> action + notebook sync)."""
        now_cst = to_shanghai(now) or self._clock.now()
        self.reload_evolving_chronicle()
        is_inbound = "inbound" in (wakeup_kind or "").lower()
        use_native_history = (
            self.output_mode == "plain_tags"
            and isinstance(self.llm, UnifiedLLMClient)
            and self.llm.provider in {"deepseek", "openrouter", "tokenhub"}
        )
        history_messages: list[dict[str, str]] = []
        latest_burst_block = ""
        if use_native_history:
            history_messages, latest_burst_block = self._build_native_chat_history(
                now_cst=now_cst,
                is_inbound=is_inbound,
                sensory_arrival_note=sensory_arrival_note,
            )
        effective_qq_feed = qq_feed_block
        if (sensory_arrival_note or "").strip() and (effective_qq_feed or "").strip() and sensory_arrival_note.strip() not in effective_qq_feed:
            effective_qq_feed = f"{sensory_arrival_note.strip()}\n{effective_qq_feed}"

        prompt = await self._build_sensory_prompt(
            now_cst=now_cst,
            wakeup_kind=wakeup_kind,
            world_block=world_block,
            qq_feed_block=effective_qq_feed,
            query_hint=query_hint,
            web_search_result=web_search_result,
            native_history_mode=use_native_history,
            latest_burst_block=latest_burst_block,
            energy_level=energy_level,
            phasic_jolt=phasic_jolt,
        )

        if self.output_mode == "plain_tags" and hasattr(self.llm, "complete_text"):
            prov = str(getattr(self.llm, "provider", "")).lower()
            mdl = str(getattr(self.llm, "model", "")).lower()
            is_ds = prov == "deepseek"
            is_th_hy4 = prov == "tokenhub" and "hy4" in mdl
            # DeepSeek official recommendation for natural conversation: temp 1.3 (with D11 top_p=0.78 guard);
            # TokenHub hy4 respects safety cap <= 0.80 (omitting top_p); OpenRouter stays crisp at 0.85.
            fg_temp = (
                float(getattr(self.config, "fg_temperature_deepseek", 1.3))
                if is_ds
                else (
                    float(getattr(self.config, "fg_temperature_tokenhub_hy4", 0.78))
                    if is_th_hy4
                    else float(getattr(self.config, "fg_temperature_default", 0.85))
                )
            )
            extra_kw: dict[str, Any] = {}
            if use_native_history:
                extra_kw["history_messages"] = history_messages or None
            if is_ds and isinstance(self.llm, UnifiedLLMClient):
                extra_kw["frequency_penalty"] = float(
                    getattr(self.config, "fg_frequency_penalty_deepseek", 0.28)
                )
                extra_kw["presence_penalty"] = float(
                    getattr(self.config, "fg_presence_penalty_deepseek", 0.18)
                )
            elif is_th_hy4 and isinstance(self.llm, UnifiedLLMClient):
                # Empirically calibrated on hy4 (Arms 0-4 ablation): pres=0.22 taxes repeated `\n`
                # sprawl, verbatim cross-turn copy, and `不是A而是B` templates without hurting warmth!
                extra_kw["frequency_penalty"] = float(
                    getattr(self.config, "fg_frequency_penalty_tokenhub_hy4", 0.12)
                )
                extra_kw["presence_penalty"] = float(
                    getattr(self.config, "fg_presence_penalty_tokenhub_hy4", 0.22)
                )
            raw_text, reasoning, tel = await self.llm.complete_text(
                system_prompt=self.effective_system_prompt,
                user_prompt=prompt,
                purpose=f"mind_v3_{wakeup_kind}",
                temperature=fg_temp,
                image_data_urls=image_data_urls,
                max_tokens=1200,
                **extra_kw,
            )
            action, parse_ok = parse_plain_tag_action(raw_text, reasoning)
            final_parse_ok = parse_ok
            has_any_output = bool(
                action.messages
                or action.voice_text
                or action.sticker
                or action.photo_scene
                or action.react_emoji
                or action.poke
                or action.wait_for_more
                or action.recall_own_last
                or action.web_search_query
                or action.come_back_minutes
                or action.micro_followup
                or action.collect_sticker_note
                or action.life_intention
                or action.notebook_update
            )
            if not parse_ok and (raw_text.strip() or (is_inbound and not action.messages)):
                retry_prompt = (
                    f"{prompt}\n\n"
                    "（格式校正：请按约定先写 <想>...</想>，要发 QQ 的气泡包在 <说>...</说> 里，无需任何 JSON。）"
                )
                retry_kw: dict[str, Any] = (
                    {"history_messages": history_messages or None} if use_native_history else {}
                )
                raw_text2, reasoning2, tel2 = await self.llm.complete_text(
                    system_prompt=self.effective_system_prompt,
                    user_prompt=retry_prompt,
                    purpose=f"mind_v3_{wakeup_kind}_retry",
                    temperature=0.5,
                    image_data_urls=image_data_urls,
                    max_tokens=1200,
                    **retry_kw,
                )
                action2, parse_ok2 = parse_plain_tag_action(raw_text2, reasoning2)
                if parse_ok2:
                    action = action2
                    final_parse_ok = True
                tel = tel2
            elif (
                is_inbound
                and parse_ok
                and not has_any_output
                and not action.raw.get("explicit_silence")
                and bool(action.inner_thought)
            ):
                # Non-coercive ambiguity recovery: on inbound QQ, when a model stops right after
                # `</想>` emitting neither `<说>` nor `[不回]`, ask ONCE (100% KV-cached) whether it
                # genuinely intended silence (`[不回]`) or accidentally dropped `<说>...</说>`.
                confirm_prompt = (
                    f"{prompt}\n\n"
                    f"（确认：我刚才脑海里刚闪过「{action.inner_thought[:140]}」就停住了，没写 <说> 也没写 [不回]。"
                    "如果此刻确实决定不回复，直接写 [不回]；如果本来要回复，把气泡包在 <说>...</说> 里发出来。）"
                )
                confirm_kw: dict[str, Any] = (
                    {"history_messages": history_messages or None} if use_native_history else {}
                )
                raw_text2, reasoning2, tel2 = await self.llm.complete_text(
                    system_prompt=self.effective_system_prompt,
                    user_prompt=confirm_prompt,
                    purpose=f"mind_v3_{wakeup_kind}_confirm_silence",
                    temperature=fg_temp,
                    image_data_urls=image_data_urls,
                    max_tokens=1200,
                    **confirm_kw,
                )
                action2, parse_ok2 = parse_plain_tag_action(raw_text2, reasoning2)
                if parse_ok2:
                    if not action2.inner_thought:
                        action2.inner_thought = action.inner_thought
                    action = action2
                tel = tel2
            # Plain-tag foreground keeps notebook writes async via bookkeep_turns(),
            # only applying inline updates if explicitly emitted.
            is_pass1_search = bool(action.web_search_query and not (web_search_result or "").strip())
            if not is_pass1_search:
                if action.notebook_update:
                    await self._apply_notebook_update(action, now_cst=now_cst, wakeup_kind=wakeup_kind)
                self._record_conversational_inner_thought(
                    action,
                    now_cst=now_cst,
                    wakeup_kind=wakeup_kind,
                    is_inbound=is_inbound,
                    parse_ok=final_parse_ok,
                )
            return action, tel

        raw_out, tel = await self.llm.complete_json(
            system_prompt=self.effective_system_prompt,
            user_prompt=prompt,
            purpose=f"mind_v3_{wakeup_kind}",
            temperature=0.95,
            image_data_urls=image_data_urls,
            max_tokens=1500,
        )
        json_parse_ok = isinstance(raw_out, dict) and "parse_error" not in raw_out
        action = parse_mind_action(raw_out)
        # Skip Pass 1 notebook mutation when a 2-step web search is about to re-run this exact turn.
        is_pass1_search = bool(action.web_search_query and not (web_search_result or "").strip())
        if not is_pass1_search:
            await self._apply_notebook_update(action, now_cst=now_cst, wakeup_kind=wakeup_kind)
            self._record_conversational_inner_thought(
                action,
                now_cst=now_cst,
                wakeup_kind=wakeup_kind,
                is_inbound=is_inbound,
                parse_ok=json_parse_ok,
            )
        return action, tel

    async def bookkeep_turns(
        self,
        turns: list[dict[str, Any]],
        *,
        channel_cadence_hint: str = "",
    ) -> dict[str, Any]:
        """Strict-JSON background bookkeeper folding 1..N buffered plain-tag turns + `<想>` thoughts into LivingNotebook.

        Runs asynchronously off the reply critical path (0ms added reply latency) under a single-flight lock.
        """
        if not turns:
            return {}
        cp = self.config.counterpart_name
        last_turn = turns[-1]
        now_cst = to_shanghai(last_turn.get("at")) or self._clock.now()
        last_wakeup = str(last_turn.get("wakeup_kind") or "inbound_qq")

        turn_blocks: list[str] = []
        for idx, t in enumerate(turns, start=1):
            ts = (to_shanghai(t.get("at")) or now_cst).strftime("%m-%d %H:%M")
            wk = str(t.get("wakeup_kind") or "")
            u_txt = str(t.get("user_text") or "").strip()
            inner = str(t.get("inner_thought") or "").strip()
            self_msgs = [str(x).strip() for x in (t.get("self_messages") or []) if str(x).strip()]
            v_txt = str(t.get("voice_text") or "").strip()
            lines = [f"第 {idx} 轮（{ts} · {wk}）："]
            if u_txt:
                if "inbound" in wk:
                    label = f"{cp}说"
                elif "rumination" in wk:
                    label = "独处反刍触点"
                else:
                    label = "触发事件"
                lines.append(f"- {label}：{u_txt[:280]}")
            if inner:
                lines.append(f"- 我（沈知栀）内心 <想>：{inner[:360]}")
            if self_msgs:
                lines.append(f"- 我实际发出 QQ：{' / '.join(self_msgs)[:280]}")
            if v_txt:
                lines.append(f"- 我发出语音：{v_txt[:200]}")
            nonverbal_bits: list[str] = []
            if t.get("sticker"):
                nonverbal_bits.append(f"[表情包:{t['sticker']}]")
            if t.get("react_emoji"):
                nonverbal_bits.append(f"[贴表情:{t['react_emoji']}]")
            if t.get("poke"):
                nonverbal_bits.append("[戳了戳对方]")
            if t.get("photo_scene"):
                nonverbal_bits.append(f"[发了照片:{str(t['photo_scene'])[:40]}]")
            if nonverbal_bits:
                lines.append(f"- 我非文字回应：{' '.join(nonverbal_bits)}")
            if not self_msgs and not v_txt and not nonverbal_bits:
                lines.append("- 我实际发出 QQ：（保持沉默）")
            turn_blocks.append("\n".join(lines))

        texture_cue = self._measure_multiweek_interaction_texture(now_cst=now_cst)
        texture_section = f"\n\n【近两周客观互动节奏事实】\n{texture_cue}" if texture_cue else ""
        chapters = (
            self.memory.recent_chapters(now_cst, limit=6)
            if hasattr(self.memory, "recent_chapters")
            else []
        )
        chapter_section = (
            "\n\n【已走过的跨月阶段章节记忆（用于觉察长程演进或反复重演的循环）】\n"
            + "\n".join(f"- {c}" for c in chapters)
            if chapters
            else ""
        )
        has_inbound = any("inbound" in str(t.get("wakeup_kind") or "").lower() for t in turns)
        has_relational_wake = any(
            any(
                k in str(t.get("wakeup_kind") or "").lower()
                for k in (
                    "inbound",
                    "rumination",
                    "aftermath",
                    "short_continue",
                    "afterglow",
                    "hot_lull",
                    "world_interaction",
                    "resonance",
                )
            )
            for t in turns
        )
        routine_life_only = (not has_inbound) and (not has_relational_wake)
        life_only_guard = (
            "\n（本批仅为日常独处/生活事件或作息节点，期间他并无新发言；"
            "请只如实记录我的现实生活锚点、当下心情与生活暗流（已尘埃落定的旧暗流可用 resolved_undercurrent_keyword 清除），"
            "relational_feel、dominant_tide 与 afterglow 填 null。）"
            if routine_life_only
            else ""
        )
        cadence_section = (
            f"\n\n【当前 QQ 聊天客观节奏】\n{channel_cadence_hint.strip()}"
            if (channel_cadence_hint or "").strip()
            else ""
        )
        sem_bk_section = ""
        if hasattr(self.store, "all_active_memories_by_kind"):
            bk_sems = self.store.all_active_memories_by_kind(("semantic_repertoire",), limit=6)[-4:]
            bk_bodies = [str(m.text).split("｜来源印象：", 1)[0].strip()[:70] for m in bk_sems]
            bk_bodies = [b for b in bk_bodies if b]
            if bk_bodies:
                sem_bk_section = (
                    "\n\n【我脑海里已沉淀的部分观点/审美梗（若本批聊天撞上同主题并有升级，可在 semantic_takeaway 写新版融合）】\n"
                    + "\n".join(f"- {b}" for b in bk_bodies)
                )
        world_ev_section = ""
        if hasattr(self.store, "recent_world_events"):
            recent_evs = [
                ev
                for ev in self.store.recent_world_events(limit=6)
                if ev.occurred_at.astimezone(SHANGHAI_TZ) <= now_cst
            ][-4:]
            if recent_evs:
                ev_lines = "\n".join(
                    f"- [{ev.occurred_at.astimezone(SHANGHAI_TZ).strftime('%m-%d %H:%M')}] {ev.summary[:120]}"
                    for ev in recent_evs
                )
                world_ev_section = (
                    "\n\n【近期已发生的客观现实进展（若某条旧挂念/旧暗流已在此办妥落地，请同步用 resolved_*_keyword 清除）】\n"
                    f"{ev_lines}"
                )
        prompt = (
            f"当前时间：{now_cst.strftime('%Y-%m-%d %H:%M')}\n\n"
            f"【当前手账状态】\n{render_notebook(self.notebook, counterpart_name=cp, now_cst=now_cst, include_idioculture=True, include_self_narrative=True)}"
            f"{world_ev_section}"
            f"{chapter_section}"
            f"{sem_bk_section}"
            f"{texture_section}"
            f"{cadence_section}\n\n"
            f"【刚刚结束的 {len(turns)} 轮交互（含未发出的真实内心独白）】\n"
            + "\n\n".join(turn_blocks)
            + life_only_guard
            + "\n\n请提炼本批交互需要写入的手账变动（内心真实情绪以 <想> 为准），无变化字段填 null，返回严格 JSON。"
        )
        raw_out, _tel = await self.bookkeeper_llm.complete_json(
            system_prompt=_BOOKKEEPER_SYSTEM_PROMPT,
            user_prompt=prompt,
            purpose="mind_v3_bookkeeper",
            temperature=0.45,
            max_tokens=900,
        )
        if not isinstance(raw_out, dict) or "parse_error" in raw_out:
            return {}

        nb_upd = raw_out.get("notebook_update")
        if not isinstance(nb_upd, dict):
            nb_upd = {}
        if routine_life_only and nb_upd:
            # Structural anti-self-poisoning gate: routine campus/circadian ticks with zero user input
            # must never amplify relational_feel or dominant_tide on an ongoing silence streak.
            nb_upd = dict(nb_upd)
            nb_upd.pop("relational_feel", None)
            nb_upd.pop("dominant_tide", None)
            nb_upd.pop("add_relational_knot", None)
            nb_upd.pop("resolved_knot_keyword", None)
        life_intent = _opt_str(raw_out.get("life_intention"))
        aftermath_s = _opt_int(raw_out.get("aftermath_seconds"), min_val=25, max_val=110)
        parsed_aff = parse_affect_delta(raw_out.get("affect_delta"), max_valence=0.45, max_arousal=0.50)
        affect_delta: dict[str, float] | None = (
            {"valence": parsed_aff[0], "arousal": parsed_aff[1]} if parsed_aff is not None else None
        )

        # Single-direction living slang intake strictly from counterpart inbound turns (NEVER self-echo!)
        if has_inbound:
            raw_picked = raw_out.get("picked_up_slang")
            if isinstance(raw_picked, dict) and str(raw_picked.get("term") or "").strip():
                record_living_lexicon_entry(
                    self.store,
                    term=str(raw_picked.get("term") or "").strip(),
                    vibe=str(raw_picked.get("vibe") or "").strip(),
                    source="user",
                    now=now_cst,
                )

        afterglow: dict[str, Any] | None = None
        raw_ag = raw_out.get("afterglow")
        if not routine_life_only and isinstance(raw_ag, dict):
            ag_mins = _opt_int(raw_ag.get("wait_minutes"), min_val=5, max_val=180)
            ag_thought = _opt_str(raw_ag.get("thought") or raw_ag.get("note") or raw_ag.get("expectation"))
            ag_stage_raw = _opt_int(raw_ag.get("stage"), min_val=1, max_val=2)
            if ag_mins is not None and ag_thought:
                ag_stage = ag_stage_raw if ag_stage_raw in (1, 2) else (2 if ag_mins >= 45 else 1)
                afterglow = {
                    "wait_minutes": ag_mins,
                    "thought": ag_thought[:80],
                    "stage": ag_stage,
                }

        any_self_spoke = any(
            bool(t.get("self_messages"))
            or bool(t.get("voice_text"))
            or bool(t.get("sticker"))
            or bool(t.get("react_emoji"))
            or bool(t.get("poke"))
            or bool(t.get("photo_scene"))
            for t in turns
        )
        any_spoken_inbound = any(
            "inbound" in str(t.get("wakeup_kind") or "").lower()
            and (
                bool(t.get("self_messages"))
                or bool(t.get("voice_text"))
                or bool(t.get("sticker"))
                or bool(t.get("react_emoji"))
                or bool(t.get("poke"))
                or bool(t.get("photo_scene"))
            )
            for t in turns
        )
        # Silent TTT semanticization: absorb genuinely memorable angle/joke/perspective into dormant repertoire.
        # Fail-closed Higgins & Rossignac-Milon Shared Reality Theory-of-Mind: views receive
        # `known_by={"self", "user"}` ONLY when an actual inbound turn received a spoken reply AND the
        # bookkeeper explicitly opts in with `"shared_with_user": true` (boolean); omitted, silent, or
        # private thoughts strictly fail closed to `{"self"}`.
        raw_sem = raw_out.get("semantic_takeaway")
        if isinstance(raw_sem, dict) and hasattr(self.memory, "add_semantic_repertoire"):
            tk = _opt_str(raw_sem.get("takeaway")) or ""
            orig = _opt_str(raw_sem.get("origin_hint")) or ""
            rep = _opt_str(raw_sem.get("replaces")) or ""
            shared_flag = raw_sem.get("shared_with_user") is True
            sem_known_by = {"self", "user"} if (any_spoken_inbound and shared_flag) else {"self"}
            if tk:
                await self.memory.add_semantic_repertoire(
                    takeaway=tk,
                    occurred_at=now_cst,
                    origin_hint=orig,
                    replaces_keyword=rep,
                    known_by=sem_known_by,
                    embed=True,
                )

        spoken_msgs = [
            str(m).strip()
            for t in turns
            for m in (t.get("self_messages") or [])
            if str(m).strip()
        ]
        chat_utterances = [
            *spoken_msgs,
            *(
                str(t.get("user_text") or "").strip()
                for t in turns
                if "inbound" in str(t.get("wakeup_kind") or "").lower()
                and str(t.get("user_text") or "").strip()
            ),
        ]
        any_shared_msg = any_self_spoke or has_inbound
        synth_action = MindAction(
            messages=spoken_msgs or (["(bookkept)"] if any_self_spoke else []),
            life_intention=life_intent,
            aftermath_seconds=aftermath_s,
            notebook_update=nb_upd,
        )
        if nb_upd:
            await self._apply_notebook_update(
                synth_action,
                now_cst=now_cst,
                wakeup_kind="inbound_qq" if any_shared_msg else last_wakeup,
                chat_utterances=chat_utterances,
            )
            archived_inner = any(
                (isinstance(v, list) and any(_opt_str(x) for x in v)) or _opt_str(v) is not None
                for k in (
                    "add_lingering_thought",
                    "update_undercurrent",
                    "add_undercurrent",
                    "add_self_narrative",
                    "self_narrative_add",
                )
                if (v := nb_upd.get(k)) is not None
            ) or (
                (tide_s := _opt_str(nb_upd.get("dominant_tide"))) is not None
                and tide_s.lower() not in {"clear", "清空", "平复", "消散", "退潮", "无", "空", "null", "none"}
            )
            conv_turn_dts = [
                to_shanghai(t.get("at")) or now_cst
                for t in turns
                if any(
                    k in str(t.get("wakeup_kind") or "").lower()
                    for k in (
                        "inbound",
                        "rumination",
                        "aftermath",
                        "short_continue",
                        "afterglow",
                        "hot_lull",
                        "world_interaction",
                        "resonance",
                        "come_back",
                        "solitary_spillover",
                    )
                )
                or bool(
                    t.get("self_messages")
                    or t.get("voice_text")
                    or t.get("sticker")
                    or t.get("react_emoji")
                    or t.get("poke")
                    or t.get("photo_scene")
                )
            ]
            if archived_inner and conv_turn_dts:
                conv_max_at = max(conv_turn_dts)
                cur_thread = self.store.load_kv(ACTIVE_INNER_THREAD_KV_KEY)
                if isinstance(cur_thread, list) and cur_thread:
                    last_th_at = (
                        to_shanghai(cur_thread[-1].get("at"))
                        if isinstance(cur_thread[-1], dict)
                        else None
                    )
                    if last_th_at is None or last_th_at <= conv_max_at:
                        self.store.save_kv(ACTIVE_INNER_THREAD_KV_KEY, [], at=now_cst)
        raw_emb_prop = raw_out.get("embodied_proposal")
        embodied_proposal = (
            EmbodiedTransitionProposal.from_dict(raw_emb_prop)
            if isinstance(raw_emb_prop, dict)
            else None
        )
        return {
            "notebook_update": nb_upd,
            "affect_delta": affect_delta,
            "life_intention": life_intent,
            "aftermath_seconds": aftermath_s,
            "afterglow": afterglow,
            "embodied_proposal": embodied_proposal,
            "action": synth_action,
            "now_cst": now_cst,
        }

    async def consolidate_long_term_memory(
        self,
        *,
        now: datetime,
        force: bool = False,
    ) -> bool:
        """Equal-treatment slow-cycle memory & Tier-1 identity consolidation (~¥0.05/month).

        Treats ALL lived experiences equally (independent world events, solitary reflections,
        NPC interactions, calendar/biographical stage transitions, AND QQ chats — ZERO
        `user_new_count >= 3` bias!). Compiles lasting post-20y growth (McAdams Layer 2
        strivings + TESSERA expectancy-violation updates + sealed chapters) into the slow-cycle
        Tier-1 `evolving_self_chronicle` block while keeping Tier-0 `static_prefix` 100% frozen.
        """
        from .world_engine import compute_biographical_stage

        now_cst = to_shanghai(now) or self._clock.now()
        meta_raw = self.store.load_kv("last_consolidation_meta")
        meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
        last_at = to_shanghai(meta.get("last_at"))
        last_msg_id = int(meta.get("last_msg_id") or 0)
        last_bio_stage = str(meta.get("last_bio_stage") or "").strip()

        bio_now = compute_biographical_stage(now_cst)
        cur_bio_stage = str(bio_now.get("life_stage") or "").strip()

        recent = self.store.recent_messages(limit=48)
        new_msgs = [m for m in recent if (m.id or 0) > last_msg_id and not (m.recalled and not m.seen_before_recall)]

        # Equal-treatment experience tally across world events, solitary reflections, AND chat!
        since_dt = last_at if last_at is not None else (now_cst - timedelta(days=30))
        if hasattr(self.store, "recent_world_events_by_weight"):
            causal_world_evs = self.store.recent_world_events_by_weight(
                causal_weight="causal", since=since_dt, limit=24
            )
            ambient_world_evs = self.store.recent_world_events_by_weight(
                causal_weight="ambient", since=since_dt, limit=24
            )
            recent_world_evs = sorted(
                [*causal_world_evs, *ambient_world_evs],
                key=lambda e: e.occurred_at,
            )
        else:
            recent_world_evs = self.store.recent_world_events(limit=60, since=since_dt)
            causal_world_evs = [e for e in recent_world_evs if e.causal_weight == "causal"]
            ambient_world_evs = [e for e in recent_world_evs if e.causal_weight != "causal"]

        sol_raw = self.store.load_kv("solitary_reflections")
        all_sol = [x for x in (sol_raw or []) if isinstance(x, dict)] if isinstance(sol_raw, list) else []
        new_sol = [
            x
            for x in all_sol
            if (dt := to_shanghai(x.get("at"))) is not None and (last_at is None or dt > last_at)
        ]
        solo_life_experiences = len(recent_world_evs) + len(new_sol)
        user_new_count = sum(1 for m in new_msgs if m.speaker == "user")
        genuine_experiences = solo_life_experiences + user_new_count
        total_new_experiences = len(new_msgs) + solo_life_experiences

        # Always track the true archive inception timestamp (`earliest_ever_at`) independently of
        # `last_at` so frequent 24h `active_chat_cycle` runs NEVER starve first-time Tier-1 compile!
        earliest_cands: list[datetime] = []
        meta_first = to_shanghai(meta.get("first_seen_at"))
        if meta_first is not None:
            earliest_cands.append(meta_first)
        if hasattr(self.store, "earliest_message_at"):
            em = self.store.earliest_message_at()
            if em is not None:
                earliest_cands.append(em)
        if hasattr(self.store, "earliest_world_event_at"):
            ew = self.store.earliest_world_event_at()
            if ew is not None:
                earliest_cands.append(ew)
        elif recent_world_evs:
            earliest_cands.append(recent_world_evs[0].occurred_at)
        if all_sol:
            s_dt = to_shanghai(all_sol[0].get("at"))
            if s_dt is not None:
                earliest_cands.append(s_dt)
        earliest_ever_at = min(earliest_cands) if earliest_cands else None

        anchor_at = last_at if last_at is not None else earliest_ever_at
        days_elapsed = (
            max(0.0, (now_cst - anchor_at).total_seconds() / 86400.0)
            if anchor_at is not None
            else 0.0
        )
        effective_prev_stage = last_bio_stage
        if not effective_prev_stage and anchor_at is not None:
            effective_prev_stage = str(compute_biographical_stage(anchor_at).get("life_stage") or "").strip()
        stage_transitioned = bool(
            effective_prev_stage and cur_bio_stage and cur_bio_stage != effective_prev_stage
        )
        ref_bday_dt = last_at if last_at is not None else anchor_at
        birthday_crossed = bool(
            ref_bday_dt is not None
            and (
                (ref_bday_dt.month, ref_bday_dt.day) < (4, 12) <= (now_cst.month, now_cst.day)
                or (now_cst.year > ref_bday_dt.year and (now_cst.month, now_cst.day) >= (4, 12))
            )
        )
        calendar_milestone = (stage_transitioned or birthday_crossed) and genuine_experiences >= 2

        if not force:
            # Equal-treatment triggers WITHOUT allowing unilateral QQ self-chatter to self-pollute:
            # 1) Calendar/biographical milestone transition (with >=2 genuine world/solitary/user events)
            # 2) Unified solo/mixed slow life cycle (>=7d with >=5 real world/solitary/user experiences, 0 user msgs ok!)
            # 3) Active two-way chat cycle (>=3 real user replies)
            slow_life_cycle = days_elapsed >= 7.0 and genuine_experiences >= 5
            active_chat_cycle = (
                (days_elapsed >= 5.0 and len(new_msgs) >= 6)
                or (len(new_msgs) >= 14 and days_elapsed >= 1.0)
            ) and user_new_count >= 3
            if not (calendar_milestone or slow_life_cycle or active_chat_cycle):
                return False

        if total_new_experiences == 0 and not self.notebook.concrete_anchors:
            return False

        # Strictly decouple Tier-1 `evolving_self_chronicle` recompilation from daily active chat cycles
        # (KV Cache + TESSERA slow-cycle protection: Tier 1 refreshes ONLY on >=7d slow cadence,
        # calendar/biographical stage/birthday transition, or explicit `force=True`).
        # When `chronicle_updated_at is None` (brand-new DB or upgraded DB), measure against
        # `earliest_ever_at` (NOT `days_elapsed`) so daily active chats NEVER starve first compile!
        existing_chronicle = self.store.load_kv(EVOLVING_CHRONICLE_KV_KEY)
        chronicle_updated_at = (
            to_shanghai(existing_chronicle.get("updated_at"))
            if isinstance(existing_chronicle, dict)
            else None
        )
        chronicle_ref_dt = chronicle_updated_at if chronicle_updated_at is not None else earliest_ever_at
        chronicle_age_days = (
            max(0.0, (now_cst - chronicle_ref_dt).total_seconds() / 86400.0)
            if chronicle_ref_dt is not None
            else 0.0
        )
        allow_tier1_update = bool(force or calendar_milestone or chronicle_age_days >= 7.0)

        # When Tier-1 compile unlocks right after a recent active_chat_cycle (`last_at` < 6d ago),
        # widen the world/solitary lookback to cover the full slow cycle (up to 14d) so Tier-1 sees
        # earlier causal events & solitary reflections from the week!
        prompt_causal_evs = list(causal_world_evs)
        prompt_ambient_evs = list(ambient_world_evs)
        prompt_sol = list(new_sol)
        if allow_tier1_update and last_at is not None and (now_cst - last_at).total_seconds() < 6.0 * 86400.0:
            floor_14d = now_cst - timedelta(days=14)
            tier1_since = max(floor_14d, chronicle_ref_dt) if chronicle_ref_dt is not None else floor_14d
            if tier1_since < since_dt:
                if hasattr(self.store, "recent_world_events_by_weight"):
                    prompt_causal_evs = self.store.recent_world_events_by_weight(
                        causal_weight="causal", since=tier1_since, limit=24
                    )
                    prompt_ambient_evs = self.store.recent_world_events_by_weight(
                        causal_weight="ambient", since=tier1_since, limit=24
                    )
                else:
                    w_wide = self.store.recent_world_events(limit=60, since=tier1_since)
                    prompt_causal_evs = [e for e in w_wide if e.causal_weight == "causal"]
                    prompt_ambient_evs = [e for e in w_wide if e.causal_weight != "causal"]
                prompt_sol = [
                    x
                    for x in all_sol
                    if (dt := to_shanghai(x.get("at"))) is not None and dt >= tier1_since
                ]

        cp = self.config.counterpart_name
        chat_lines = "\n".join(
            f"[{m.at.astimezone(SHANGHAI_TZ).strftime('%m-%d %H:%M')}] {'我' if m.speaker == 'self' else cp}：{m.text[:140]}"
            for m in (new_msgs or recent)[-36:]
        )
        # Preserve ALL major causal events across the full 7-14d window before sampling ambient ticks!
        selected_world_evs = sorted(
            [*prompt_causal_evs[-12:], *prompt_ambient_evs[-6:]],
            key=lambda e: e.occurred_at,
        )
        world_lines = "\n".join(
            f"[{ev.occurred_at.astimezone(SHANGHAI_TZ).strftime('%m-%d %H:%M')}·{'大事' if ev.causal_weight == 'causal' else '日常'}] {ev.summary[:140]}"
            for ev in selected_world_evs
        )
        sol_lines = "\n".join(
            f"[{str(item.get('at') or '')[5:16]}] {str(item.get('thought') or '').strip()[:150]}"
            for item in prompt_sol[-10:]
            if str(item.get("thought") or "").strip()
        )
        npcs = self.store.all_npcs() if hasattr(self.store, "all_npcs") else []
        npc_lines = "\n".join(
            f"- {n.name}（{n.relation}）：{n.recent_state}"
            + (f"；挂念：{' / '.join(n.open_notes[-2:])}" if n.open_notes else "")
            for n in npcs[:8]
        )
        if hasattr(self.store, "all_active_memories_by_kind"):
            existing_sem_rows = self.store.all_active_memories_by_kind(("semantic_repertoire",), limit=200)
        else:
            existing_sem_rows = [
                rec for rec in self.store.all_active_memories(limit=500) if rec.kind == "semantic_repertoire"
            ]
        existing_sem = [rec.text[:120] for rec in existing_sem_rows[-12:]]
        chronicle_preview = (
            render_evolving_chronicle(existing_chronicle) if isinstance(existing_chronicle, dict) else ""
        )

        # Bridge WorldEngine `macro_life_horizon` into consolidation (eliminates dual-biography split-brain!)
        macro_horizon = self.store.load_kv("macro_life_horizon")
        macro_lines: list[str] = []
        if isinstance(macro_horizon, dict):
            for arc in (macro_horizon.get("life_arcs") or [])[:3]:
                if isinstance(arc, dict) and str(arc.get("arc") or "").strip():
                    macro_lines.append(
                        f"- 【{str(arc.get('arc')).strip()}】{str(arc.get('stage') or '').strip()[:100]}"
                    )
            for ms in (macro_horizon.get("settled_milestones") or [])[-4:]:
                if str(ms).strip():
                    macro_lines.append(f"- [已落定] {str(ms).strip()[:96]}")
        macro_block = (
            "\n\n【当前阶段的人生主线与已落定节点】\n" + "\n".join(macro_lines)
            if macro_lines
            else ""
        )

        # Upgraded unified 6D + BGE recall actively participates inside slow-cycle consolidation!
        consol_seed_parts: list[str] = []
        for ev in prompt_causal_evs[-3:]:
            consol_seed_parts.append(ev.summary[:60])
        for item in prompt_sol[-2:]:
            th = str(item.get("thought") or "").strip()
            if th:
                consol_seed_parts.append(th[:60])
        for m in [x for x in new_msgs if x.speaker == "user"][-2:]:
            consol_seed_parts.append(m.text[:50])
        consol_seed = " ".join(consol_seed_parts).strip()[:240]
        consol_recalled: list[str] = []
        if consol_seed and hasattr(self.memory, "spontaneous_recall"):
            try:
                consol_recalled = await self.memory.spontaneous_recall(
                    consol_seed,
                    now=now_cst,
                    unresolved_texts=self.notebook.lingering_thoughts,
                    active_affect_dims=infer_active_affect_dims(
                        self.notebook.current_mood, self.notebook.dominant_tide
                    ),
                    top_k_prehistory=1,
                    top_k_episodic=3,
                    top_k_semantic=4,
                    prehistory_max_chars=220,
                )
            except TypeError:
                try:
                    consol_recalled = await self.memory.spontaneous_recall(
                        consol_seed,
                        now=now_cst,
                        unresolved_texts=self.notebook.lingering_thoughts,
                    )
                except Exception:
                    consol_recalled = []
            except Exception:
                consol_recalled = []
        consol_recall_block = (
            "\n\n【本阶段经历自然牵动出的过往记忆与以往沉淀的个人看法（供跨期对比与融合升级）】\n"
            + "\n".join(f"- {r}" for r in consol_recalled[:6])
            if consol_recalled
            else ""
        )

        texture_cue = self._measure_multiweek_interaction_texture(now_cst=now_cst)
        texture_section = f"\n\n【近两周客观互动节奏事实】\n{texture_cue}" if texture_cue else ""
        existing_chapters = (
            self.memory.recent_chapters(now_cst, limit=6)
            if hasattr(self.memory, "recent_chapters")
            else []
        )
        chapter_block = (
            "\n\n【已走过的跨月阶段章节记忆】\n" + "\n".join(f"- {c}" for c in existing_chapters)
            if existing_chapters
            else ""
        )
        tier1_policy_line = (
            "本轮已达慢周期（>=7天）或跨日历/传记节点，**允许更新 `evolving_chronicle`**（若确有跨周稳态变化请输出保留完整列表，未变字段填 null）。"
            if allow_tier1_update
            else "⚠️本轮为高频对话常规整理（距上次成长续篇更新未满 7 天且无日历阶段跃迁），为保护慢周期人格稳态，**`evolving_chronicle` 必须填 null**！"
        )
        prompt = (
            f"当前时间：{now_cst.strftime('%Y-%m-%d %H:%M')}｜年龄与日历阶段：{bio_now['age']} 岁 · {cur_bio_stage}"
            + (f"（上一整理阶段：{effective_prev_stage}）" if effective_prev_stage else "")
            + f"\n{tier1_policy_line}"
            + f"\n\n【现有二十岁后成长续篇】\n{chronicle_preview or '- 暂无（首次编织）'}"
            + macro_block
            + "\n\n【现有长期稳定画像 stable_portrait】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.stable_portrait) or "- 暂无")
            + "\n\n【现有老梗/默契 idioculture】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.idioculture) or "- 暂无")
            + "\n\n【现有自我认识 self_narrative】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.self_narrative) or "- 暂无")
            + "\n\n【现有心里挂着/没翻篇的念头 lingering_thoughts】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.lingering_thoughts) or "- 暂无")
            + "\n\n【现有长期暗流 undercurrents】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.undercurrents) or "- 暂无")
            + "\n\n【现有对方近期未落地处境 counterpart_threads】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.counterpart_threads) or "- 暂无")
            + f"\n\n【当前浮面主导心潮 dominant_tide】\n{self.notebook.dominant_tide or '（平静，无浮面主潮）'}"
            + f"\n\n【当前关系感受】\n{self.notebook.relational_feel}"
            + (
                "\n未消解的具体关系疙瘩 relational_knots：\n"
                + "\n".join(f"- {x}" for x in self.notebook.relational_knots)
                if self.notebook.relational_knots
                else ""
            )
            + chapter_block
            + (
                "\n\n【我脑海里已沉淀的部分个人看法/梗（同主题可融合升级）】\n"
                + "\n".join(f"- {s}" for s in existing_sem)
                if existing_sem
                else ""
            )
            + consol_recall_block
            + f"{texture_section}\n\n"
            + "【近期具体锚点】\n"
            + ("\n".join(f"- {x}" for x in self.notebook.concrete_anchors[-12:]) or "- 暂无")
            + "\n\n【本阶段真实世界经历（学业/书店/日常/文化阅读）】\n"
            + (world_lines or "- 暂无")
            + "\n\n【本阶段私人独处内心反思】\n"
            + (sol_lines or "- 暂无")
            + "\n\n【身边现实亲友最新近况】\n"
            + (npc_lines or "- 暂无")
            + "\n\n【本阶段新增 QQ 聊天记录】\n"
            + (chat_lines or "- 暂无")
            + "\n\n请一视同仁地回顾这一阶段的全部真实经历与时间阶段变化，提炼稳定成长与长期认识，返回严格 JSON。"
        )
        try:
            raw_out, _tel = await self.bookkeeper_llm.complete_json(
                system_prompt=_CONSOLIDATION_SYSTEM_PROMPT,
                user_prompt=prompt,
                purpose="mind_v3_consolidation",
                temperature=0.35,
                max_tokens=2400,
            )
        except Exception:
            return False
        if not isinstance(raw_out, dict) or "parse_error" in raw_out:
            return False

        # Reload latest notebook right before applying consolidated deltas so concurrent foreground
        # turns/bookkeeper updates during the LLM round-trip are NEVER clobbered by a stale snapshot!
        latest_nb = self.store.load_notebook()
        if latest_nb.updated_at is not None and (
            self.notebook.updated_at is None or latest_nb.updated_at > self.notebook.updated_at
        ):
            self.notebook = latest_nb

        # Update Tier-1 slow-compiled `evolving_self_chronicle` STRICTLY when slow-cycle gate allows it!
        raw_ec = raw_out.get("evolving_chronicle")
        if allow_tier1_update and isinstance(raw_ec, dict):
            prev_ec_raw = self.store.load_kv(EVOLVING_CHRONICLE_KV_KEY)
            prev_ec = dict(prev_ec_raw) if isinstance(prev_ec_raw, dict) else {}

            def _merge_ec_list(key: str, *, max_len: int, max_chars: int, keep_tail: bool) -> list[str]:
                val = raw_ec.get(key)
                if val is None:
                    src = prev_ec.get(key) or []
                elif isinstance(val, list):
                    src = val
                else:
                    src = prev_ec.get(key) or []
                cleaned = [str(x).strip()[:max_chars] for x in src if str(x).strip()]
                return cleaned[-max_len:] if keep_tail else cleaned[:max_len]

            merged_ec: dict[str, Any] = {
                "post20_chapters": _merge_ec_list("post20_chapters", max_len=6, max_chars=96, keep_tail=True),
                "active_strivings": _merge_ec_list("active_strivings", max_len=3, max_chars=84, keep_tail=False),
                "evolving_traits_and_tastes": _merge_ec_list(
                    "evolving_traits_and_tastes", max_len=6, max_chars=80, keep_tail=True
                ),
                "key_life_ties": _merge_ec_list("key_life_ties", max_len=4, max_chars=84, keep_tail=False),
                "updated_at": now_cst.isoformat(),
                "bio_stage": cur_bio_stage,
            }
            new_block = render_evolving_chronicle(merged_ec)
            if new_block != self.evolving_chronicle_block or merged_ec != prev_ec:
                self.store.save_kv(EVOLVING_CHRONICLE_KV_KEY, merged_ec, at=now_cst)
                self.evolving_chronicle_block = new_block

        # TTT Semantic Repertoire retirement & schema updates from consolidation
        drop_sem_kws = _parse_cue_list(raw_out.get("drop_semantic_keywords"))
        if drop_sem_kws and hasattr(self.memory, "retire_semantic_repertoire"):
            drop_embs = await self._embed_cue_map(drop_sem_kws)
            try:
                self.memory.retire_semantic_repertoire(
                    drop_sem_kws, now=now_cst, cue_embeddings=drop_embs
                )
            except TypeError:
                self.memory.retire_semantic_repertoire(drop_sem_kws, now=now_cst)

        self_new_count = sum(1 for m in new_msgs if m.speaker == "self")
        raw_sem_list = raw_out.get("semantic_repertoire_updates")
        if isinstance(raw_sem_list, list) and hasattr(self.memory, "add_semantic_repertoire"):
            for item in raw_sem_list[:3]:
                if isinstance(item, dict):
                    tk = _opt_str(item.get("takeaway")) or ""
                    orig = _opt_str(item.get("origin_hint")) or ""
                    rep = _opt_str(item.get("replaces")) or ""
                    shared_flag = bool(
                        item.get("shared_with_user") is True and user_new_count > 0 and self_new_count > 0
                    )
                elif isinstance(item, str):
                    tk, orig, rep, shared_flag = (_opt_str(item) or ""), "", "", False
                else:
                    continue
                if tk:
                    await self.memory.add_semantic_repertoire(
                        takeaway=tk,
                        occurred_at=now_cst,
                        origin_hint=orig,
                        replaces_keyword=rep,
                        known_by={"self", "user"} if shared_flag else {"self"},
                        embed=True,
                    )

        new_portrait = _clean_str_list(
            raw_out.get("stable_portrait"), max_len=MAX_STABLE_PORTRAIT, max_chars=64
        )
        if new_portrait is not None and (user_new_count > 0 or force):
            self.notebook.stable_portrait = new_portrait

        new_idio = _clean_str_list(
            raw_out.get("idioculture"), max_len=MAX_IDIOCULTURE, max_chars=110
        )
        if new_idio is not None and (user_new_count > 0 or force):
            self.notebook.idioculture = new_idio
            if hasattr(self.memory, "sync_idioculture_memories"):
                await self.memory.sync_idioculture_memories(
                    self.notebook.idioculture,
                    now=now_cst,
                    supersede_removed=True,
                )

        new_self = _clean_str_list(
            raw_out.get("self_narrative"), max_len=MAX_SELF_NARRATIVE, max_chars=120
        )
        if new_self is not None:
            self.notebook.self_narrative = new_self

        kept_lingering = _clean_str_list(
            raw_out.get("keep_lingering_thoughts"), max_len=MAX_LINGERING_THOUGHTS, max_chars=100
        )
        if kept_lingering is not None and (user_new_count > 0 or force or kept_lingering):
            self.notebook.lingering_thoughts = kept_lingering

        kept_u = _clean_str_list(
            raw_out.get("keep_undercurrents"), max_len=MAX_UNDERCURRENTS, max_chars=180
        )
        if kept_u is not None:
            self.notebook.undercurrents = kept_u

        kept_cp = _clean_str_list(
            raw_out.get("keep_counterpart_threads"), max_len=MAX_COUNTERPART_THREADS, max_chars=92
        )
        if kept_cp is not None and (user_new_count > 0 or force):
            self.notebook.counterpart_threads = kept_cp

        if "dominant_tide" in raw_out and isinstance(raw_out.get("dominant_tide"), str):
            cleaned_dt = raw_out["dominant_tide"].strip()
            if not cleaned_dt or cleaned_dt.lower() in {"clear", "清空", "平复", "消散", "退潮", "无", "空"}:
                self.notebook.dominant_tide = ""
                self.store.save_kv("dominant_tide_updated_at", "", at=now_cst)
            elif cleaned_dt.lower() not in {"null", "none"}:
                self.notebook.dominant_tide = cleaned_dt[:220]
                self.store.save_kv("dominant_tide_updated_at", now_cst.isoformat(), at=now_cst)

        rel = _opt_str(raw_out.get("relational_feel"))
        if rel and (user_new_count > 0 or force):
            self.notebook.relational_feel = rel[:220]

        kept_knots = _clean_str_list(
            raw_out.get("keep_relational_knots"), max_len=MAX_RELATIONAL_KNOTS, max_chars=100
        )
        if kept_knots is not None and (user_new_count > 0 or force):
            self.notebook.relational_knots = kept_knots

        chapter_mem = _opt_str(raw_out.get("chapter_memory"))
        if chapter_mem:
            clean_ch = _LEADING_STAMP_RE.sub("", chapter_mem).strip()[:140]
            ch_bigrams = _thought_bigrams(clean_ch)
            is_dup_chapter = False
            for old_c in existing_chapters:
                if clean_ch in old_c:
                    is_dup_chapter = True
                    break
                old_b = _thought_bigrams(old_c)
                if ch_bigrams and old_b and (len(ch_bigrams & old_b) / max(1, min(len(ch_bigrams), len(old_b)))) >= 0.72:
                    is_dup_chapter = True
                    break
            if clean_ch and not is_dup_chapter:
                raw_known_user = raw_out.get("chapter_known_by_user")
                if raw_known_user is True and user_new_count > 0:
                    ch_known_by = {"self", "user"}
                elif raw_known_user is None and user_new_count > 0 and solo_life_experiences == 0:
                    ch_known_by = {"self", "user"}
                else:
                    ch_known_by = {"self"}
                await self.memory.add_episodic(
                    kind="life_chapter",
                    text=clean_ch,
                    occurred_at=now_cst,
                    known_by=ch_known_by,
                    embed=True,
                )

        self._sync_working_memory_meta(now_cst=now_cst)
        self.store.save_notebook(self.notebook, at=now_cst)
        latest_id = max((m.id or 0) for m in (new_msgs or recent)) if (new_msgs or recent) else last_msg_id
        self.store.save_kv(
            "last_consolidation_meta",
            {
                "last_at": now_cst.isoformat(),
                "last_msg_id": latest_id,
                "last_bio_stage": cur_bio_stage,
                "first_seen_at": (earliest_ever_at or now_cst).isoformat(),
            },
            at=now_cst,
        )
        return True

    async def solitary_reflect(
        self,
        *,
        now: datetime,
        world_block: str,
        reason_hint: str = "",
        event_id: str = "",
    ) -> dict[str, Any]:
        """Purely private solitary inner-life reflection (100% FOR HERSELF — ZERO QQ output possible!).

        Shares the exact immutable `self.static_prefix` (preserving 90%+ prefix cache hits) while
        completely omitting QQ affordances and hard-discarding any `<说>` text so she thinks
        genuinely for herself between conversations rather than auditioning chat trivia.
        """
        now_cst = to_shanghai(now) or self._clock.now()
        self.reload_evolving_chronicle()
        cp = self.config.counterpart_name
        nb_block = render_notebook(
            self.notebook,
            counterpart_name=cp,
            now_cst=now_cst,
            include_self_narrative=True,
        )
        query_seed = (
            (reason_hint or "").strip()
            or (self.notebook.dominant_tide or "").strip()
            or (self.notebook.undercurrents[-1] if self.notebook.undercurrents else "")
            or (world_block[:120] if world_block else "")
        )
        recalled: list[str] = []
        if query_seed:
            sol_affect = infer_active_affect_dims(
                self.notebook.current_mood,
                self.notebook.dominant_tide,
            )
            raw_sol_silence = self._compute_silence_gap_hours(now_cst, is_inbound=False)
            sol_silence_h = self._effective_recall_silence_hours(
                raw_sol_silence,
                has_acute_tension=any(d in _ACUTE_TENSION_AFFECT_DIMS for d in sol_affect),
            )
            try:
                recalled = await self.memory.spontaneous_recall(
                    query_seed,
                    now=now_cst,
                    silence_gap_hours=sol_silence_h,
                    unresolved_texts=self.notebook.lingering_thoughts,
                    active_affect_dims=sol_affect,
                    top_k_prehistory=2,
                    top_k_episodic=2,
                    top_k_semantic=2,
                    prehistory_max_chars=260,
                    exclude_recent_hours=2.0,
                )
            except TypeError:
                try:
                    recalled = await self.memory.spontaneous_recall(
                        query_seed,
                        now=now_cst,
                        silence_gap_hours=sol_silence_h,
                        unresolved_texts=self.notebook.lingering_thoughts,
                        top_k_prehistory=2,
                        prehistory_max_chars=260,
                    )
                except Exception:
                    recalled = []
            except Exception:
                recalled = []

        prev_journal_raw = self.store.load_kv("solitary_reflections")
        prev_journal = list(prev_journal_raw) if isinstance(prev_journal_raw, list) else []
        recent_ref_lines = "\n".join(
            f"- [{str(item.get('at') or '')[5:16]}] {str(item.get('thought') or '').strip()}"
            for item in prev_journal[-3:]
            if isinstance(item, dict) and str(item.get("thought") or "").strip()
        )

        # Include only a brief neutral glimpse of the latest few QQ turns if any exist, purely as
        # lived memory she might quietly chew on (never as a prompt to send a reply!).
        recent_msgs = self.store.recent_messages(limit=8)
        deferred_ids = _deferred_sensory_msg_ids(self.store)
        vis_msgs = [
            m
            for m in recent_msgs
            if not (m.recalled and not m.seen_before_recall)
            and (m.text or "").strip()
            and not (m.id is not None and m.id in deferred_ids)
        ]
        recent_chat_block = ""
        if vis_msgs:
            lines_chat = "\n".join(
                f"- [{m.at.astimezone(SHANGHAI_TZ).strftime('%m-%d %H:%M')}] "
                f"{'我' if m.speaker == 'self' else cp}：{m.text.strip()[:100]}"
                for m in vis_msgs[-6:]
            )
            recent_chat_block = f"\n\n【近期和{cp}聊过的片段（仅作脑海余味，此刻绝不发消息）】\n{lines_chat}"

        parts = [
            f"【我的内心手账】\n{nb_block}",
            f"【此刻现实世界与生活主线】\n{(world_block or '平静日常').strip()}",
        ]
        if recalled:
            parts.append("【此刻自然浮现的过往记忆】\n" + "\n".join(f"- {r}" for r in recalled))
        if recent_ref_lines:
            parts.append(f"【前几次独处时自己琢磨过的念头】\n{recent_ref_lines}")
        if recent_chat_block:
            parts.append(recent_chat_block.strip())
        trigger_line = f"刚才触动我停下来想一会儿的事：{reason_hint.strip()}\n" if (reason_hint or "").strip() else ""
        parts.append(
            "【此刻状态：一个人安静独处走神（此刻不发 QQ，只是纯粹在自己脑子里消化）】\n"
            f"{trigger_line}"
            "此刻我一个人待着，不需要对任何人交代，也不用组织给别人看的话。\n"
            "把脑海里此刻最真实的第一人称念头自然写进 <想>...</想> 里（长短随此刻心境，像平时自己心里闪过的口语碎句，想到哪儿记到哪儿，直接落具体的人、事和心头感觉）：\n"
            "- 顺着我此刻真实的注意力走：刚才最抓我眼球或最让我心里动了一下的点是什么，和我原本想的一样还是有反差？无论是开心、好笑、发闷、走神，还是出糗、发虚、想自己藏着或释然，心里真实闪过什么就顺着平实口语写什么，脑海里浮现谁就写谁。\n"
            "- ⚠️此刻不发 QQ，不要写 <说> 块；如果脑海里有值得留下的变化，在末尾按需附 1~3 条极简中文标记（尽量直接从上面 <想> 里摘留或微缩自己的原口语，按“谁+啥事/卡在哪+心头感觉”记清，没变化就一条都不写）：\n"
            "  [眼里记下的] 若刚经历了一件具体的事，直接摘留或微缩 <想> 里 1 句紧凑口语备忘（记具体事件与心头余味本身；突发现实事件牵动心绪时同步写出本条与 [心境]；没具体事就不写）\n"
            "  [语料沉淀] 观点/幽默洞察/审美看法｜模糊来源｜替代旧看法关键词(仅更新旧看法时填，可省略)（仅当刚才真正形成或改写了某方面审美视角、看人看事角度的具体发现，且确实值得留在脑海里并优先替代上面近义旧观点时，用剥离日期的口语短句记下来；日常吃喝偏好、单次琐事与泛泛抒情跳过不写）\n"
            "  [心境] 一句极简情绪底色（<=24字，尽量摘留原口语；突发现实事件牵动心绪时与 [眼里记下的] 同步写出）\n"
            "  [主潮] 仅当刚发生的大波动（无论是压不住的雀跃轻快，还是实打实的发闷/委屈）占满此刻心头时写一句口语；若此前主潮已经缓和退去写“平复”\n"
            "  [暗流] 正在发酵或更新的一条长期心事/观点（<=85字，手机备忘录式第一人称“我”口语现状：谁+啥事/卡在哪+感觉）\n"
            "  [自我察觉] 关于自己的真实新认识（真有明确变化才用 1 句口语写）\n"
            "  [挂念] 一句自己真正在意且尚未落地的具体牵挂、心结或正事（<=60字，优先摘留 <想> 原口语；路边随手见闻或普通闲聊琐事跳过不写）\n"
            "  [翻篇] 已自然放下的旧挂念关键词\n"
            "  [对他的感觉] 仅当独处回味后对他的安全感/距离确有变化时写一句口语备忘\n"
            "  [现实去做] 接下来现实里打算去做的事\n"
            "  [还没放下] 几小时或1~3天后｜此刻仍放不下、过一阵还会回想的念头（没有就不写）\n"
            "  [想找他] 消化完后若确实冒出想主动跟他说的话头，写一句简短第一人称口语念头（没有就不写）"
        )
        prompt = "\n\n".join(parts)

        prov = str(getattr(self.llm, "provider", "")).lower()
        mdl = str(getattr(self.llm, "model", "")).lower()
        ref_temp = 0.75
        reason_ov: str | None = None
        if prov == "tokenhub":
            # Empirically verified: TokenHub `hy4` with thinking=enabled on the 13k-token atlas
            # loops >3,900 CoT tokens (~50s, truncated empty content), whereas `off` finishes in
            # ~3s with ~90% implicit prefix cache and high literary restraint.
            reason_ov = "off" if "hy4" in mdl else "on"
        elif prov == "deepseek":
            reason_ov = "low"

        if hasattr(self.llm, "complete_text"):
            raw_text, reasoning, tel = await self.llm.complete_text(
                system_prompt=self.effective_system_prompt,
                user_prompt=prompt,
                purpose="mind_v3_solitary_reflection",
                temperature=ref_temp,
                max_tokens=1100,
                reasoning_override=reason_ov,
            )
            # Only parse explicit model `content` for solitary reflection — NEVER fall back to
            # dumping raw meta chain-of-thought (`reasoning`) into episodic memory or journal!
            if raw_text.strip():
                action, parse_ok = parse_plain_tag_action(raw_text, "")
            else:
                action, parse_ok = MindAction(), False
        else:
            raw_out, tel = await self.llm.complete_json(
                system_prompt=self.effective_system_prompt,
                user_prompt=prompt,
                purpose="mind_v3_solitary_reflection",
                temperature=0.75,
                max_tokens=900,
            )
            action = parse_mind_action(raw_out)
            parse_ok = True

        # Hard architectural invariant: solitary reflection NEVER sends QQ messages!
        action.messages = []
        thought = (action.inner_thought or "").strip() if parse_ok else ""
        if not thought and parse_ok and action.notebook_update:
            thought = str(
                action.notebook_update.get("update_undercurrent")
                or action.notebook_update.get("current_mood")
                or ""
            ).strip()

        if parse_ok and action.notebook_update:
            await self._apply_notebook_update(
                action,
                now_cst=now_cst,
                wakeup_kind="solitary_reflection",
            )
        revisit_minutes: int | None = None
        revisit_note: str = ""
        reach_out_impulse: str = ""
        impression: str = ""
        semantic_takeaway: dict[str, str] | None = None
        if parse_ok and isinstance(action.raw, dict):
            raw_rv_m = action.raw.get("solitary_revisit_minutes")
            if isinstance(raw_rv_m, (int, float)) and raw_rv_m > 0:
                revisit_minutes = max(45, min(4320, int(raw_rv_m)))
                revisit_note = str(action.raw.get("solitary_revisit_note") or "").strip()[:100]
            raw_ro = str(
                action.raw.get("solitary_reach_out_impulse")
                or action.raw.get("reach_out_impulse")
                or ""
            ).strip()
            if raw_ro and raw_ro.lower() not in {"null", "none", "无", "空", "不找", "不用"}:
                reach_out_impulse = raw_ro[:120]
            raw_imp = str(action.raw.get("solitary_impression") or "").strip()
            if raw_imp and raw_imp.lower() not in {"null", "none", "无", "空"}:
                impression = raw_imp[:120]
            raw_st = action.raw.get("semantic_takeaway")
            if isinstance(raw_st, dict) and str(raw_st.get("takeaway") or "").strip():
                semantic_takeaway = {
                    "takeaway": str(raw_st.get("takeaway") or "").strip()[:120],
                    "origin_hint": str(raw_st.get("origin_hint") or "").strip()[:40],
                    "replaces": str(raw_st.get("replaces") or "").strip()[:40],
                }
                if hasattr(self.memory, "add_semantic_repertoire"):
                    await self.memory.add_semantic_repertoire(
                        takeaway=semantic_takeaway["takeaway"],
                        occurred_at=now_cst,
                        origin_hint=semantic_takeaway["origin_hint"],
                        replaces_keyword=semantic_takeaway["replaces"],
                        embed=True,
                    )

        resolved_eid = str(event_id or "").strip()
        if parse_ok and (thought or impression):
            if impression and thought and impression not in thought:
                if len(impression) + len(thought) + 1 <= 280:
                    ep_texts = [f"{impression}；{thought}"]
                else:
                    ep_texts = [
                        _soft_hazy_clip(thought, max_chars=280),
                        _soft_hazy_clip(impression, max_chars=160),
                    ]
            else:
                ep_texts = [_soft_hazy_clip(thought or impression, max_chars=280)]
            for ep_txt in ep_texts:
                await self.memory.add_episodic(
                    kind="episodic_self",
                    text=ep_txt,
                    occurred_at=now_cst,
                    known_by={"self"},
                    embed=True,
                )
            if (
                impression
                and not resolved_eid
                and not (action.notebook_update or {}).get("new_concrete_anchor")
            ):
                stamp = now_cst.strftime("%m-%d %H:%M")
                clean_imp = _soft_hazy_clip(_LEADING_STAMP_RE.sub("", impression).strip(), max_chars=110)
                if clean_imp:
                    self._upsert_concrete_anchor(clean_imp, f"[{stamp}·私下未提] {clean_imp}")
                    self.store.save_notebook(self.notebook, at=now_cst)
            prev_journal.append(
                {
                    "at": now_cst.isoformat(),
                    "event_id": resolved_eid,
                    "reason": (reason_hint or "").strip()[:120],
                    "thought": thought[:500],
                    "impression": impression,
                    "semantic_takeaway": semantic_takeaway,
                    "updates": dict(action.notebook_update or {}),
                    "life_intention": action.life_intention,
                    "revisit_minutes": revisit_minutes,
                    "revisit_note": revisit_note,
                    "reach_out_impulse": reach_out_impulse,
                }
            )
            self.store.save_kv("solitary_reflections", prev_journal[-20:], at=now_cst)

        # Equal-treatment autonomic residue delta from solitary reflection ONLY when explicit
        # mood/tide tags shifted (never misfiring on calm prose like "一个人在图书馆看书"!)
        sol_mood_upd = str((action.notebook_update or {}).get("current_mood") or "").strip()
        sol_tide_upd = str((action.notebook_update or {}).get("dominant_tide") or "").strip()
        sol_aff_dims = (
            infer_active_affect_dims(sol_mood_upd, sol_tide_upd)
            if (sol_mood_upd or sol_tide_upd)
            else ()
        )
        sol_affect_delta: dict[str, float] | None = None
        if sol_aff_dims:
            neg_dims = {"hurt", "sadness", "loneliness", "anger", "resentment", "anxiety"}
            pos_dims = {"warmth", "joy"}
            has_neg = any(d in neg_dims for d in sol_aff_dims)
            has_pos = any(d in pos_dims for d in sol_aff_dims)
            if has_neg and not has_pos:
                sol_affect_delta = {"valence": -0.25, "arousal": 0.25}
            elif has_pos and not has_neg:
                sol_affect_delta = {"valence": 0.22, "arousal": 0.18}
            elif has_neg and has_pos:
                sol_affect_delta = {"valence": -0.05, "arousal": 0.22}

        return {
            "at": now_cst.isoformat(),
            "thought": thought,
            "impression": impression,
            "semantic_takeaway": semantic_takeaway,
            "notebook_update": dict(action.notebook_update or {}),
            "affect_delta": sol_affect_delta,
            "life_intention": action.life_intention,
            "revisit_minutes": revisit_minutes,
            "revisit_note": revisit_note,
            "reach_out_impulse": reach_out_impulse,
            "telemetry": tel,
        }


__all__ = [
    "ACTIVE_INNER_THREAD_KV_KEY",
    "EVOLVING_CHRONICLE_KV_KEY",
    "MAX_CONCRETE_ANCHORS",
    "MAX_COUNTERPART_THREADS",
    "MAX_EVOLVING_CHRONICLE_CHARS",
    "MAX_IDIOCULTURE",
    "MAX_LINGERING_THOUGHTS",
    "MAX_SELF_NARRATIVE",
    "MindCore",
    "build_static_character_prefix",
    "compute_stimulus_salience",
    "parse_mind_action",
    "parse_plain_tag_action",
    "render_evolving_chronicle",
    "render_notebook",
]
