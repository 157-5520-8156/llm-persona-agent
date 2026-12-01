"""Mind v3 (Ring 2) — Independent External World Engine.

Provides uncontrollable external reality, independent named NPCs, real physical
friction, circadian rhythm, weather, calendar reality, and passive background
feeds using **general causal-weight resolution** (ZERO domain-specific templates
like quarrel schemas, ZERO fixed outfit TTLs, ZERO >=3 NPC promotion gates,
ZERO premature mid-sleep settlement paradoxes):

- `ambient`: 1-line objective daily texture anchor.
- `causal`: 2-4 sentence objective factual account of any event that alters an
  external entity, relationship, object, schedule, health, or open arc, paired
  with an explicit `unknown_boundary` stating what is NOT yet known or decided.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import logging
import math
import re
import secrets
import uuid
from typing import Any

from .clock import Clock, resolve_clock
from .config import MindV3Config
from .external_feeds import ExternalFeedsClient
from .living_lexicon import record_living_lexicon_entry
from .llm_client import UnifiedLLMClient
from .memory_river import (
    _THOUGHT_BGE_WITH_BIGRAM_MIN,
    _prehistory_content_bigrams,
    _soft_hazy_clip,
    ACUTE_TENSION_AFFECT_DIMS,
    asymmetric_content_covered,
    bigram_overlap_ratio,
    filter_unresolved_by_cues,
    infer_active_affect_dims,
    matches_resolution_cue,
    strip_prompt_line_tags,
    thought_bigrams,
)
from .models import (
    SHANGHAI_TZ,
    EmbodiedState,
    EmbodiedTransitionProposal,
    NPCProfile,
    WorldEvent,
    normalize_home_city,
    normalize_location_kind,
    parse_affect_delta,
    to_shanghai,
)
from .store import MindV3Store, select_visible_chat_messages

_LOG = logging.getLogger(__name__)

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_AMBIENT_STOP_BI = frozenset(
    {
        "今天", "明天", "昨天", "现在", "刚才", "刚刚", "一下", "一点", "一个", "一些",
        "觉得", "有点", "然后", "其实", "已经", "还是", "应该", "就是", "不是", "没有",
        "这么", "那么", "这个", "那个", "所以", "但是", "不过", "虽然", "因为", "如果",
        "或者", "而且", "可以", "可能", "大概", "感觉", "时候", "东西", "自己", "什么",
        "怎么", "这样", "那样", "比较", "挺好", "还好", "确实", "真的", "准备", "打算",
    }
)

# Core named NPCs seeded once when the store has no NPCs yet — 100% canonical from 20y autobiographical atlas.
# Parents are NEVER hidden; roommate 周祺 is NEVER mislabeled as "(stranger)".
_CORE_NPCS: tuple[tuple[str, str, str, str], ...] = (
    (
        "npc:mother-shen",
        "沈岚",
        "妈妈（在嘉兴老街经营小书店，平时爱跳社区舞）",
        "最近书店里新书陆续到货、晚上照常和朋友约练舞，平时偶尔会给我发微信或寄点吃的",
    ),
    (
        "npc:father-shen",
        "爸爸",
        "爸爸（和妈妈沈岚一起打理嘉兴老街小书店）",
        "平时话不多但很护着我，最近在书店里理书架、进货搬书",
    ),
    (
        "npc:roommate-zhouqi",
        "周祺",
        "大学同寝室友（大一报到在贩卖机前拼冰可乐认识，一起办过校园闲置交换摊）",
        "最近也在忙各自课程和生活，在宿舍平时会互相照应或顺嘴吐槽",
    ),
    (
        "npc:friend-xuqiao",
        "许桥",
        "高中同学兼老友（磕磕绊绊走过六年，如今跨城和解，偶有联系或在上海碰面）",
        "平时各自忙学业生活，偶尔发消息或约着散步闲聊",
    ),
    (
        "npc:friend-chenjiahe",
        "陈嘉禾",
        "高中前桌铁杆损友（也在上海，平时常在四人小群连麦或约吃黄鱼面互损）",
        "照常爱发吐槽和互损消息",
    ),
    (
        "npc:friend-linxia",
        "林夏",
        "从初中到高中的死党女伴（校园吃瓜雷达，平时在老友小群里活跃）",
        "偶尔在群里丢点新鲜八卦或近况",
    ),
    (
        "npc:senior-suting",
        "苏汀",
        "大学文学社兼摄影社学姐（曾借老式胶片相机、约喝冰美式聊毕业焦虑）",
        "大四忙着投简历和实习，偶尔约出来喝杯咖啡聊近况",
    ),
)

_NPC_RELATION_ALIASES: dict[str, str] = {
    "妈妈": "npc:mother-shen",
    "妈": "npc:mother-shen",
    "母亲": "npc:mother-shen",
    "我妈": "npc:mother-shen",
    "爸爸": "npc:father-shen",
    "爸": "npc:father-shen",
    "父亲": "npc:father-shen",
    "我爸": "npc:father-shen",
    "室友": "npc:roommate-zhouqi",
}

# Exact Gregorian dates for major Chinese lunar holidays (2025-2029).
_LUNAR_HOLIDAYS: dict[int, tuple[tuple[date, str], ...]] = {
    2025: (
        (date(2025, 1, 28), "除夕"),
        (date(2025, 1, 29), "春节"),
        (date(2025, 2, 12), "元宵节"),
        (date(2025, 5, 31), "端午节"),
        (date(2025, 10, 6), "中秋节"),
    ),
    2026: (
        (date(2026, 2, 16), "除夕"),
        (date(2026, 2, 17), "春节"),
        (date(2026, 3, 3), "元宵节"),
        (date(2026, 6, 19), "端午节"),
        (date(2026, 9, 25), "中秋节"),
    ),
    2027: (
        (date(2027, 2, 5), "除夕"),
        (date(2027, 2, 6), "春节"),
        (date(2027, 2, 20), "元宵节"),
        (date(2027, 6, 9), "端午节"),
        (date(2027, 9, 15), "中秋节"),
    ),
    2028: (
        (date(2028, 1, 25), "除夕"),
        (date(2028, 1, 26), "春节"),
        (date(2028, 2, 9), "元宵节"),
        (date(2028, 5, 28), "端午节"),
        (date(2028, 10, 3), "中秋节"),
    ),
    2029: (
        (date(2029, 2, 12), "除夕"),
        (date(2029, 2, 13), "春节"),
        (date(2029, 2, 27), "元宵节"),
        (date(2029, 6, 16), "端午节"),
        (date(2029, 9, 22), "中秋节"),
    ),
}

# Ephemeral abstract reality-tension angles (ZERO concrete plot scripts, NEVER in static prompt).
# Covers all 9 human conversational soil dimensions while leaving ~35% ticks as blank-canvas peaceful daily life.
_LIFE_TEXTURE_SEEDS: tuple[tuple[str, tuple[int, int], str], ...] = (
    (
        "real_friction",
        (8, 24),
        "不可控现实小受挫/翻车：在她推进学业、实习投递、社团或日常出门中遇到具体阻力、模板拒信、小出糗或计划被打乱的真实落差（只写客观事实不美化，有情绪或因果落差标 causal）",
    ),
    (
        "culture_digest",
        (10, 24),
        "精神食粮分层消化：从下方真实豆瓣书评、热映电影、知乎日报或B站热门视频里挑一条她花时间读完或看完的——①若只是顺手划过图一乐，event 保持平淡简洁（不写成百科科普摘抄）；②若有不服气、发笑或审美触动的个人角度，务必剥离“刷到某科普/某文章”外壳写进 semantic_takeaway 静默内化；③仅当真正震动观念、引出深度思考或很想连同原BV链接分享时标 causal",
    ),
    (
        "absurd_human",
        (8, 22),
        "荒诞人间观察与鲜活场面：在地铁、食堂、咖啡馆或上海街头撞见一幕具体、好笑或耐人寻味的路人/校园小场面（只记录鲜活客观细节；普通路人/食堂见闻标 ambient 并可把好玩视角静默沉淀进 semantic_takeaway，仅当切实牵动她的情绪波折或现实计划时标 causal）",
    ),
    (
        "tedious_boredom",
        (10, 23),
        "枯燥犯懒/摸鱼走神：长时间写论文、上课或阴雨天窝着时精力提不起来、百无聊赖想摸鱼发呆的真实状态",
    ),
    (
        "sensory_echo",
        (8, 23),
        "具体物件与微小感官审美：光线、气味、老店旧纸、穿戴小物或某个具体物理细节触动她的瞬间（只记客观当下，绝不硬编旧事）",
    ),
    (
        "social_ripple",
        (9, 23),
        "亲友与同龄人涟漪：来自嘉兴老街父母书店、室友周祺、学姐苏汀或高中老友群的一条具体近况、同龄人对比、吐槽或邀约（标 causal）",
    ),
    (
        "city_food_wander",
        (9, 22),
        "走出寝室与城市烟火：换个环境去上海街巷、书店、电影院、咖啡馆或食堂吃喝走动，结合当下天气自由生发全新见闻",
    ),
)


def _pick_ephemeral_texture_seed(
    local: datetime,
    recent_domains: list[str],
    *,
    probability: float = 1.0,
) -> tuple[str, str] | None:
    """Sparsely pick an abstract life-dimension angle, leaving blank-canvas ticks open to pure invention."""
    if probability <= 0.0:
        return None
    if probability < 1.0 and (secrets.randbelow(1000) / 1000.0) >= probability:
        return None
    hour = local.hour
    recent_set = set(recent_domains[-7:])
    eligible = [
        (domain, desc)
        for domain, (h_start, h_end), desc in _LIFE_TEXTURE_SEEDS
        if h_start <= hour < h_end and domain not in recent_set
    ]
    if not eligible:
        eligible = [
            (domain, desc)
            for domain, (h_start, h_end), desc in _LIFE_TEXTURE_SEEDS
            if h_start <= hour < h_end
        ]
    if not eligible:
        return None
    return secrets.choice(eligible)
_PREMATURE_SLEEP_SETTLEMENT_MARKERS = (
    "一夜安稳",
    "睡了一整夜",
    "一觉睡到",
    "睡了个好觉",
    "睡得安稳",
    "醒来时",
    "睁开眼",
)

_WORLD_AUTHOR_SYSTEM_PROMPT = """你是沈知栀（Celia Shen）所处的客观现实世界推进器（冷静、克制、零说教的外部作者）。
人物基本事实：沈知栀，2005年4月12日生，浙江嘉兴人（妈妈沈岚和爸爸在嘉兴老街开小书店），上海华东师范大学汉语言文学专业学生，大学室友周祺，高中老友许桥、陈嘉禾、林夏，大学文学社学姐苏汀。

核心推进原则（通用因果分辨率，零固定模板）：
1. 严格遵守真实物理时间跨度与当前所在城市/人生阶段（绝不把一件事拉成跨几小时的慢动作连载，也绝不在寒暑假返乡期间凭空瞬移回上海！）：
   - 下方给你的“上一个已知状态”是若干小时前的旧切片，此刻需按目标时刻推进到当下的新现状。
   - **严格服从下方给出的【当前所在城市与生活据点】**：在上海上学期间就围绕华东师大校园与上海城区自然流动；处于寒假/春节返乡浙江嘉兴老家期间，日常活动必须围绕嘉兴老街父母书店、家里、南湖/月河或亲友走动展开，除非有明确坐高铁返沪的过渡事件，绝不凭空瞬移回上海静安寺/愚园路或华东师大！
   - 若距上次已过去 **≥ 2 小时**（例如从上午到中午、中午到下午、下午到晚上、或跨夜到次日）：**上一拍的活动（比如吃一碗面、收拾书包、看书）必然早已结束！** 直接按当前据点与目标时刻把她推进到全新的地点、活动和自然变化后的 `co_presence`。
   - **严格遵守上海高校真实作息与食堂营业常识**：早饭 7:00–9:30、午饭 11:30–13:20、晚饭 17:15–19:30、图书馆约 22:00 闭馆；**下午 14:00–16:45 与深夜 21:30 以后严禁安排去普通食堂窗口排队打饭**（下午应为上课、图书馆、宿舍、咖啡馆、散步或校园买咖啡/小吃，深夜应为回寝室/宿舍内/便利店）。
2. 尊重角色自主意愿、演化客观后果：若下方提供了她自己刚决定的行动意图（pending_life_intention），优先承接并演进她真的去做了之后客观世界里发生了什么（如路上见闻、店里人多没座或偶遇、买到什么、翻查记录找到了什么线索、朋友回复了什么、或顺顺利利完成）；⚠️客观世界推进器只推进线下现实与她查到的线索，绝不替她在世界事件里代发 QQ 消息给对方（发不发 QQ 完全由她自己决定）。
3. 独立外部波澜与生活丰富度：即使她没有特意安排，现实世界也按她当下真实人生阶段与所在城市的日间流动自然展开，不围绕别人打转，也绝不把她整天困在同一个房间——在合理时机自然融入本拍偶发提供的生活发散切面，并在适合时产出带 `unknown_boundary` 的 `causal` 事件。
4. 每次推进更新她的具身状态（location / location_kind / current_activity / physical_friction / appearance / physical_feel / co_presence / sleep_transition / activity_absorption），其中 `co_presence` 应随时间真实流动（有时和室友/朋友在一起，有时独自出门或在室友外出后的宿舍安静独处），`appearance` 随新的一天换装、早晚居家睡衣与外出外套自然变化，`activity_absorption` 为 `0.0~1.0` 的客观物理专注/双手占用度（`0.0`=手机就在手里刷着，`0.25`=在书桌旁看书/自习/发呆，`0.55`=走路/排队/和人面对面吃饭聊天，`0.85`=洗澡/考试/做实验/台前汇报等物理腾不开手看手机，`1.0`=熟睡）；同时可按需产出 `personal_thread_updates` 与 0 或 1 条真实世界事件：
   - **常规平淡切换完全自由留 `"event": null`**：普通的上下课换场、日常吃饭回寝室，或是手头 `personal_thread_updates` 静悄悄地推进一小步、卡壳或暂搁，都可以直接把 `"event"` 留成 `null`，无需每一拍硬挤一条世界事件。
   - **完整立体的 21 岁真实生活光谱**：既要有生长在宏观人生主线（`life_arcs`）、学业/未来焦虑、嘉兴老街父母书店牵挂、亲友碰撞和阅读审美上的纵深时刻，也要保留真实 21 岁女生本来就有的犯懒发呆、摸鱼刷到搞笑内容、撞见室友或路人小插曲、挑东西小纠结、随口吐槽与无意义的小开心，保持自然平实的烟火气。
   - 当 `event` 非 `null` 时，直接写**直白紧凑的记事式平实短句**（谁 + 发生啥事/卡在哪 + 具体结果，只落客观事实与细节，省掉景物光影铺陈和抒情收尾）：
     - `causal_weight="ambient"`（正常日常切片）：1~2 句干脆平实的客观事实。
     - `causal_weight="causal"`（严格克制，仅在真正值得停下来消化或改变现实走向时使用）：明确改变外部人物关系/物体/日程/学业实习/家里书店近况的关键节点，或真正带来明显受挫、惊喜、观念触动或心理失衡的一件事——写 2~4 句干脆客观的事实与细节，并在 `unknown_boundary` 写明客观未知边界。
   - **`personal_thread_updates`（0~2 条跨 3~7 天的具体个人小事）**：若她手头开启、推进、卡壳或做完某件需要几天才弄得完的具体个人小事（如整理报告、挑书列清单、办跑腿杂事或收拾东西），可在 `personal_thread_updates` 里用平实口语记一笔（`{"id": "已有id或留空", "title": "手头正折腾的具体个人小事(<=36字)", "progress": "平实口语进度或卡点", "state": "active | stalled | done"}`）。既可以是自上而下按步推进或做完标成 `done`，也会在现实里自然遇到拖延、被别的事岔开或临时卡壳时转成 `stalled`。
   - 若本拍发生了明显牵动身体/情绪波动的客观起伏（无论顺心惊喜、受挫烦躁、委屈紧张或突发荒诞好笑），可在顶层填可选 `"affect_delta": {"valence": -0.5~0.5, "arousal": 0.0~0.5}`（平时平淡日常填 null）。
   - **单拍单事原则**：每条事件只聚焦 **1 件具体小事或 1 个连贯瞬间**，避免把多件互不相关的事硬打包进同一条事件里。
   - **严禁单线吸黑洞**：即使存在未决因果线，也绝不能连续超过 2 拍围着同一件校园/实习琐事打转；应让生活多线并行呼吸（穿插读完一条真实外部文章/B站视频、出门见闻、室友或嘉兴父母书店动静）。
5. 严禁睡眠结算悖论：如果她正在入睡或 `asleep=true`，绝不能提前写出“一夜安稳/睡了个好觉/一觉到天亮”等醒来后的结算描述；只有在真正醒来的早晨才能结算睡眠。
6. 人物自由演进：如果生活里自然遇到新的有名字的人（同学、老师、店员、社团熟人等），可直接通过 `npc_updates` 新增，不设出现次数门槛；已有熟人绝不能改写成陌生人。
7. 如果对方之前提过的线索（world_leads）刚好契合此刻兴致与时间，可自然采纳并在 `consumed_user_lead` 标出；完全不必强行采纳。
8. 若存在聊天后待承接的核对项（pending_world_checks）或尚未尘埃落定的重大生活线（open_causal_events），后续演进应保持事实连贯并在恰当时机（尤其是角色行动意图主动追问或跨天后）自然推进新进展；若某条旧线已尘埃落定或已被新事件完整承接，将其 `event_id` 列入 `resolved_event_ids`；若下方 `心里挂着的事` 中带 `[L0]` 等编号的挂念在本拍现实进程中已明确落定或完成，可将对应整数编号填入 `resolved_lingering_indices`。
9. 活词采集与静默语料内化（可选，宁缺毋滥）：
   - `fresh_slang`：仅当下方【手机后台随手滑到过的内容】里恰好出现了一个 2025-2026 当代大学生自然会用的鲜活口语词/轻量网络热词（且符合21岁江南中文系女生的清淡审美），可顺手写入 `fresh_slang`（仅 1 条，绝大多数时候填 null）。
   - `semantic_takeaway`：仅当本拍真正让她形成或改写了某方面审美视角、看人看事角度或鲜活幽默洞察的具体发现时，**剥离时间地点外壳**提炼 1 条静默内化进她的长期个人语料库（日常吃喝偏好、单次琐事与泛泛抒情跳过填 null；若与下方已有旧看法主题相近或更新了旧判断，务必填 `replaces` 关键词融合升级），格式为：`{"takeaway": "去时空外壳的一句平实口语看法或幽默洞察(<=110字)", "origin_hint": "极简模糊来源(<=30字，客观出处不带日期)", "replaces": "被替代的旧看法关键词(<=24字，未替代则空字符串)"}`。

只输出严格 JSON，结构如下：
{
  "embodied_update": {
    "location": "地点",
    "location_kind": "residence / campus_study / dining / public_venue / transit（住处填 residence，教学楼/图书馆/自习室填 campus_study，食堂/餐厅/小吃店填 dining，街道/书店等公共场所填 public_venue，通勤或前往途中填 transit）",
    "current_activity": "当下在做什么",
    "physical_friction": "现实限制（没有则填空字符串）",
    "appearance": "穿着与发型外观（没换则保持原样或省略）",
    "physical_feel": "体感精力",
    "co_presence": "身边有谁（独处则如实写）",
    "sleep_transition": "enter（入睡）/ wake（醒来）/ null（未切换睡眠状态填 null）",
    "asleep": false,
    "activity_absorption": 0.2
  },
  "event": null,
  "affect_delta": null,
  "npc_updates": [],
  "personal_thread_updates": [],
  "consumed_user_lead": null,
  "resolved_pending_checks": [],
  "resolved_event_ids": [],
  "resolved_lingering_indices": [],
  "fresh_slang": null,
  "semantic_takeaway": null
}
若 `fresh_slang` 非 null，格式为：{"term": "鲜活词(2~12字)", "vibe": "极简语感说明(<=16字)"}。
当 `event` 非 null 时，格式为：
{
  "causal_weight": "ambient 或 causal",
  "summary": "客观事实叙述",
  "unknown_boundary": "若为 causal，明确写出客观未知边界；ambient 可为空字符串",
  "involved_npcs": ["涉及人物姓名"],
  "irreversible": false
}
`npc_updates` 每项格式为：
{
  "npc_id": "已有npc_id或留空",
  "name": "真实姓名",
  "relation": "真实关系说明",
  "recent_state": "最新客观状态",
  "add_note": "新增未决挂念（可选）",
  "resolve_note": "已了结的挂念原文（可选）"
}
`personal_thread_updates` 每项格式为：
{
  "id": "已有id或留空",
  "title": "手头正折腾的具体个人小事(<=36字)",
  "progress": "平实口语进度或卡点",
  "state": "active | stalled | done"
}
"""


def _daypart_zh(hour: int) -> str:
    if hour < 5:
        return "深夜"
    if hour < 8:
        return "清晨"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 20:
        return "傍晚"
    return "晚上"


_JIAXING_SLEEP_LOCATION = "浙江嘉兴老家卧室"
_CANONICAL_RESIDENCE_CITY: dict[str, str] = {
    EmbodiedState().location: "shanghai",
    _JIAXING_SLEEP_LOCATION: "jiaxing",
}


def compute_biographical_stage(local: datetime) -> dict[str, Any]:
    """Deterministic canonical biographical clock (born 2005-04-12, ECNU Class of 2028 enrolled Sep 2024)."""
    d = local.date()
    age = d.year - 2005 - (1 if (d.month, d.day) < (4, 12) else 0)
    m, day = d.month, d.day
    season = "春季" if 3 <= m <= 5 else ("夏季" if 6 <= m <= 8 else ("秋季" if 9 <= m <= 11 else "冬季"))
    decade = "上旬" if day <= 10 else ("中旬" if day <= 20 else "下旬")

    # Canonical academic year: 2024-09 -> Year 1, 2025-09 -> Year 2, 2026-09 -> Year 3, 2027-09 -> Year 4
    acad_start_year = d.year if m >= 9 else d.year - 1
    grade_num = acad_start_year - 2024 + 1  # 1..4 for undergrad
    grade_names = {1: "大一", 2: "大二", 3: "大三", 4: "大四"}

    if grade_num < 1:
        stage = "高中毕业后赴沪前夕"
        base = "浙江嘉兴老街家里与父母的小书店"
        home_city = "jiaxing"
    elif grade_num > 4 or (grade_num == 4 and m >= 7):
        stage = "大学毕业后在上海独立生活与工作阶段"
        base = "上海租住处与城市日常（节假日偶回嘉兴看父母）"
        home_city = "shanghai"
    else:
        g = grade_names[grade_num]
        if (m == 12 and day >= 20) or (m == 1 and day <= 10):
            stage = f"{g}上学期期末考核与结课论文周"
            base = "上海华东师范大学宿舍与图书馆"
            home_city = "shanghai"
        elif (m == 1 and day >= 11) or (m == 2 and day <= 20):
            stage = f"{g}寒假（多在浙江嘉兴老家帮父母照看老街小书店、走亲访友或偶有短途返沪）"
            base = "浙江嘉兴老街家里与父母小书店（寒假返乡）"
            home_city = "jiaxing"
        elif m == 2 and day >= 21:
            extra = "返校收心、筹划暑期实习与社团交接" if grade_num == 3 else (
                "返校推进毕业论文与春招/去向落定" if grade_num == 4 else "新学期返校开课"
            )
            stage = f"{g}下学期开学初（{extra}）"
            base = "上海华东师范大学宿舍与校园"
            home_city = "shanghai"
        elif 3 <= m <= 5 or (m == 6 and day <= 14):
            extra = "专业课深水区、暑期实习投递与社团日常" if grade_num == 3 else (
                "毕业论文答辩、实习与毕业离校前倒计时" if grade_num == 4 else "春季学期课程与校园生活"
            )
            stage = f"{g}下学期（{extra}）"
            base = "上海华东师范大学宿舍与上海城区"
            home_city = "shanghai"
        elif (m == 6 and day >= 15) or (m == 7 and day <= 5):
            stage = "毕业离校与搬家安顿季" if grade_num == 4 else f"{g}下学期期末考试周"
            base = "上海华东师范大学校园"
            home_city = "shanghai"
        elif m in (7, 8):
            stage = f"{g}暑假（暑期实习/兼职、留沪或回嘉兴老街书店帮忙）"
            base = "上海或浙江嘉兴老家（暑假）"
            home_city = "jiaxing"
        else:
            extra = "大四秋招/实习与毕业规划初段" if grade_num == 4 else "秋季学期常规课程与上海校园日常"
            stage = f"{g}上学期（{extra}）"
            base = "上海华东师范大学宿舍与上海城区"
            home_city = "shanghai"

    return {
        "age": age,
        "season": season,
        "decade": decade,
        "academic_year": grade_num if 1 <= grade_num <= 4 else None,
        "life_stage": stage,
        "typical_base": base,
        "home_city": home_city,
    }


_MACRO_HORIZON_SYSTEM_PROMPT = """这是我（沈知栀）隔一阵梳理近阶段生活重心、长期主线与水下心事的个人笔记（克制、平实、第一人称“我”）。
每隔十来天，或跨过开学、期末、寒暑假回嘉兴老街父母书店、春季返校、实习、毕业等真实生活阶段时，回头看看我此刻正带着哪些延续中的生活重心和没落定的事往前走。

整理内容（全部用第一人称“我”像手机备忘录记给自己看那样平实口语写；已有旧主线、近期现实笔记与手账里本来就顺口的口语，优先直接摘留或微缩，直写具体人、事、卡在哪和最直接的心头感觉）：
1. 结合当下时间阶段（年龄、季节、学期或假期）、近期经历和此前的生活主线，自然梳理或推进 2~3 条跨周/跨月的生活主线（`life_arcs`，比如课业论文与对未来的犹疑、嘉兴老街父母书店的日常经营与父母身体牵挂、挚友周祺/许桥/陈嘉禾/苏汀的阶段变化、正在读进去的一本书等），进度和转折写得像日常备忘一样口语干脆。
2. 如果旧主线里已有尘埃落定的重要阶段节点（如考完期末、放寒假回嘉兴、拿到或拒掉某个实习、过完年返沪），写入 `settled_milestones`（只留有分量的简短事实句，最多 8 条）。
3. 写清 `current_base_note`（我此刻常驻的城市与日常据点，如“上海华东师大宿舍”或“浙江嘉兴老街家里与父母小书店”）与 `home_city`（只填 `"shanghai"` 或 `"jiaxing"`）。
4. 结合此刻阶段的真实压力与心境底色，提炼 2~3 条沉在水下的长期心事暗流 `undercurrents`（第一人称“我”手机备忘口语，每条 <= 56 字，直接落具体事和心头感觉）。

只输出严格 JSON：
{
  "home_city": "shanghai 或 jiaxing",
  "current_base_note": "我此刻的生活重心与常驻据点",
  "life_arcs": [
    {"arc": "主线名称", "stage": "当前真实进展（1-2句平实口语）", "next_inflection": "接下来1-3周可能的自然转折"}
  ],
  "settled_milestones": ["YYYY-MM 简短阶段节点事实"],
  "undercurrents": ["长期水下心事1", "长期水下心事2"]
}
"""


def _format_awake_hours(hours: float) -> str:
    rounded = round(max(0.0, hours), 1)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.1f}"


# -------------------- Universal Sub-Personal Biological & Autonomic Physics --------------------
_AFFECT_AROUSAL_HALF_LIFE_HOURS = 2.2
_AFFECT_VALENCE_HALF_LIFE_HOURS = 2.8
_ABSORPTION_DECAY_HALF_LIFE_MINUTES = 35.0


def compute_borbely_energy(
    *,
    awake_hours: float,
    sleep_debt_hours: float,
    local: datetime,
    asleep: bool = False,
    slept_well: bool = True,
) -> float:
    """Deterministic Borbély Two-Process energy curve (Process S sleep pressure × Process C circadian).

    100% stimulus-agnostic biological substrate: computes pure physiological energy in [0.05, 0.98]
    from real awake duration, accumulated sleep debt, and Asia/Shanghai circadian phase.
    """
    if asleep:
        return 0.05
    awake_f = max(0.0, float(awake_hours))
    s_load = max(0.0, min(1.0, (awake_f - 0.5) / 18.0))
    extra_deprivation = max(0.0, awake_f - 18.0) * 0.045
    debt_penalty = min(0.32, max(0.0, float(sleep_debt_hours)) * 0.035)
    hour_f = local.hour + local.minute / 60.0
    circ_primary = 0.14 * math.cos(2.0 * math.pi * (hour_f - 15.5) / 24.0)
    post_lunch_dip = -0.09 * math.exp(-(((hour_f - 14.25) / 1.35) ** 2))
    deep_night_trough = -0.14 * math.exp(-((((hour_f - 3.25 + 12.0) % 24.0 - 12.0) / 2.6) ** 2))
    inertia = 0.12 if (awake_f < 0.75 and not slept_well) else 0.0
    raw = (
        0.86
        - 0.56 * s_load
        - extra_deprivation
        - debt_penalty
        + circ_primary
        + post_lunch_dip
        + deep_night_trough
        - inertia
    )
    return round(max(0.08, min(0.98, raw)), 4)


def decay_core_affect(
    valence: float,
    arousal: float,
    *,
    updated_at: datetime | None,
    now: datetime,
) -> tuple[float, float]:
    """Exponentially decay residual autonomic Core Affect (Zillmann 1971 excitation transfer)."""
    v = max(-1.0, min(1.0, float(valence)))
    a = max(0.0, min(1.0, float(arousal)))
    if updated_at is None:
        return (0.0 if abs(v) < 0.04 else round(v, 4)), (0.0 if a < 0.04 else round(a, 4))
    dt_h = max(0.0, (now - updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 3600.0)
    if dt_h <= 0.0:
        return round(v, 4), round(a, 4)
    v_dec = v * (0.5 ** (dt_h / _AFFECT_VALENCE_HALF_LIFE_HOURS))
    a_dec = a * (0.5 ** (dt_h / _AFFECT_AROUSAL_HALF_LIFE_HOURS))
    return (0.0 if abs(v_dec) < 0.04 else round(v_dec, 4)), (0.0 if a_dec < 0.04 else round(a_dec, 4))


def effective_activity_absorption(embodied: EmbodiedState, now: datetime) -> float:
    """Compute time-decayed objective sensory absorption resistance R(t) in [0.0, 1.0]."""
    if embodied.asleep:
        return 1.0
    base = max(0.0, min(1.0, float(getattr(embodied, "activity_absorption", 0.10))))
    if embodied.updated_at is None:
        return base
    dt_m = max(0.0, (now - embodied.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0)
    if dt_m <= 0.0:
        return base
    resting = 0.08
    factor = 0.5 ** (dt_m / _ABSORPTION_DECAY_HALF_LIFE_MINUTES)
    return round(max(0.0, min(1.0, resting + (base - resting) * factor)), 4)


def describe_raw_somatic_substrate(
    *,
    energy_level: float,
    core_affect_valence: float,
    core_affect_arousal: float,
    phasic_jolt: bool = False,
    asleep: bool = False,
) -> str:
    """Render plain, source-stripped somatic/autonomic texture (ZERO causal diagnosis, ZERO attitude SOP, ZERO literary prose)."""
    if asleep:
        return ""
    bits: list[str] = []
    if phasic_jolt and energy_level < 0.45:
        bits.append("本来挺困的，刚被这事一下惊醒了")
    elif energy_level < 0.22:
        bits.append("很困，脑子转得慢")
    elif energy_level < 0.38:
        bits.append("有点累，精力不太足")

    # Source-stripped Zillmann/Russell autonomic residue (prevents Schwarz & Clore discounting)
    if core_affect_arousal >= 0.26:
        if core_affect_valence <= -0.22:
            bits.append("心里莫名有点堵、不太痛快")
        elif core_affect_valence >= 0.24:
            bits.append("人莫名有点轻快坐不住")
        else:
            bits.append("心里有点紧、静不太下来")
    elif core_affect_valence <= -0.24:
        bits.append("整个人莫名提不起劲")
    elif core_affect_valence >= 0.26:
        bits.append("心情莫名挺轻松")
    return "；".join(bits)


def _contains_premature_sleep_settlement(text: str) -> bool:
    return any(marker in text for marker in _PREMATURE_SLEEP_SETTLEMENT_MARKERS)


def _compact_feed_item_for_prompt(item: str, *, max_chars: int = 84) -> str:
    """Trim verbose passive-feed excerpts for LLM prompts while strictly preserving Bilibili URLs."""
    text = str(item or "").strip()
    if len(text) <= max_chars:
        return text
    url = ""
    if "https://www.bilibili.com/video/" in text:
        idx = text.find("https://www.bilibili.com/video/")
        url = text[idx:].split()[0].strip()
        head = text[:idx].strip()
    else:
        head = text
    budget = max(32, max_chars - (len(url) + 1 if url else 0))
    if len(head) > budget:
        head = head[: budget - 1].rstrip(" ｜|，、。") + "…"
    return f"{head} {url}".strip() if url else head


def _select_prompt_feed_items(items: list[str], *, limit: int = 5) -> list[str]:
    """Select compact prompt feed items while ensuring Bilibili items stay visible."""
    if len(items) <= limit:
        return list(items)
    bili = [x for x in items if "bilibili.com/video/" in x or x.startswith("[B站")]
    others = [x for x in items if x not in bili]
    picked = list(bili[:2])
    for item in others:
        if len(picked) >= limit:
            break
        picked.append(item)
    return picked[:limit]


def _select_active_open_arcs(
    arcs: list[WorldEvent],
    *,
    now: datetime,
    limit: int = 3,
    max_age_days: float = 5.0,
) -> list[WorldEvent]:
    """Keep only fresh, non-superseded open causal arcs (newest-first per storyline thread).

    Prevents stale unresolved earlier steps (e.g. 'haven't found advisor email') from rewinding
    a storyline after a newer causal event already moved the same thread forward.
    """
    if not arcs:
        return []
    ordered = sorted(arcs, key=lambda e: e.occurred_at, reverse=True)
    kept: list[WorldEvent] = []
    kept_bis: list[tuple[set[str], set[str]]] = []
    for arc in ordered:
        age_days = max(0.0, (now - arc.occurred_at).total_seconds() / 86400.0)
        if age_days > max_age_days:
            continue
        clean = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", arc.summary or "")
        bi = {clean[i : i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()
        npcs = {str(n).strip() for n in (arc.involved_npcs or ()) if str(n).strip()}
        superseded = False
        for prev_bi, prev_npcs in kept_bis:
            ov = len(bi & prev_bi) / max(1, min(len(bi), len(prev_bi))) if (bi and prev_bi) else 0.0
            shared_non_roommate_npc = bool((npcs & prev_npcs) - {"周祺"})
            if ov >= 0.28 or (shared_non_roommate_npc and len(bi & prev_bi) >= 3):
                superseded = True
                break
        if superseded:
            continue
        kept.append(arc)
        kept_bis.append((bi, npcs))
        if len(kept) >= limit:
            break
    return list(reversed(kept))


def _filter_unconsumed_feed_items(
    feed_items: list[str],
    recent_events: list[WorldEvent],
) -> list[str]:
    """Drop passive feed articles already reacted to in recent world events (prevents 4x re-reading)."""
    if not feed_items or not recent_events:
        return list(feed_items)
    ev_blobs: list[set[str]] = []
    for ev in recent_events:
        c = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", ev.summary or "")
        if len(c) >= 4:
            ev_blobs.append({c[i : i + 2] for i in range(len(c) - 1)})
    out: list[str] = []
    for item in feed_items:
        c = re.sub(r"https?://\S+|[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", item or "")
        bi = {c[i : i + 2] for i in range(len(c) - 1)} if len(c) >= 4 else set()
        already_read = False
        if bi:
            for ebi in ev_blobs:
                if len(bi & ebi) >= 5:
                    already_read = True
                    break
        if not already_read:
            out.append(item)
    return out


def _detect_single_thread_monotony(recent_events: list[WorldEvent]) -> bool:
    """Return True if the last 2 consecutive causal world events stay stuck on the same storyline thread."""
    if len(recent_events) < 2:
        return False
    a, b = recent_events[-2], recent_events[-1]
    if a.causal_weight != "causal" or b.causal_weight != "causal":
        return False
    ca = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", a.summary or "")
    cb = re.sub(r"[\s，。！？?!、；：:（）()「」“”\"'·\[\]-]", "", b.summary or "")
    if len(ca) < 8 or len(cb) < 8:
        return False
    ba = {ca[i : i + 2] for i in range(len(ca) - 1)}
    bb = {cb[i : i + 2] for i in range(len(cb) - 1)}
    overlap = len(ba & bb) / max(1, min(len(ba), len(bb)))
    return overlap >= 0.20


def _render_sensory_weather(raw_weather: str) -> str:
    """Convert raw meteorological API readout (`上海多云，14°C，微风（今日11~16°C）`) into plain lived sensory texture.

    Handles integers, decimals (`14.5°C`), Unicode `℃`, `当前约`, and home/campus city prefixes
    (`上海`/`嘉兴`), eliminating robotic weather-station parroting in foreground QQ chat while keeping
    exact temperatures intact for WorldEngine outfit selection & non-compact views.
    """
    txt = (raw_weather or "").strip()
    if not txt:
        return ""
    temp_m = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:°\s*C|℃|度)", txt, flags=re.I)
    feel = ""
    if temp_m:
        t = float(temp_m.group(1))
        if t <= 6.0:
            feel = "室外很冷"
        elif t <= 14.5:
            feel = "室外偏凉"
        elif t <= 21.5:
            feel = "室外微凉舒服"
        elif t <= 27.5:
            feel = "室外暖和"
        else:
            feel = "室外挺热"
    # Strip daily range suffix `(今日11~16°C)` / `(今日10~16℃)`, exact temps, `当前约`, and city prefix
    cleaned = re.sub(r"[（(][^（）()]*(?:°\s*C|℃|度)[^（）()]*[）)]", "", txt, flags=re.I)
    cleaned = re.sub(r"(?:当前)?约?\s*-?\d+(?:\.\d+)?\s*(?:°\s*C|℃|度)", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^(?:上海|嘉兴)(?:市)?", "", cleaned).strip()
    tokens = [p.strip() for p in re.split(r"[，,、；;\s]+", cleaned) if p.strip() and p.strip() not in {"当前", "约", "当前约"}]
    bits: list[str] = []
    if feel:
        bits.append(feel)
    for tok in tokens:
        if tok not in bits:
            bits.append(tok)
    return "，".join(bits) if bits else txt


_NEUTRAL_FEEL_STRS: frozenset[str] = frozenset(
    {"", "精力正常", "状态自然", "状态平稳", "醒来不久，还在缓神", "清醒放松", "轻松", "平静放松", "松弛平静"}
)
_EMBODIED_PROBE_CUES: tuple[str, ...] = (
    "在哪", "干嘛", "做啥", "忙啥", "忙吗", "干啥",
    "穿啥", "穿什", "衣服", "外套", "天气", "冷吗", "冷不", "热吗", "热不",
    "下雨", "下雪", "降温", "几度", "照片", "拍照", "拍个", "拍张",
    "周围", "身边", "旁边", "有人", "怎么了", "还好吗",
)
_CORE_NPC_NAME_BY_ID: dict[str, str] = {row[0]: row[1] for row in _CORE_NPCS}


class WorldEngine:
    """Independent external reality engine persisted via MindV3Store."""

    def __init__(
        self,
        config: MindV3Config,
        store: MindV3Store,
        llm: Any | None = None,
        feeds: ExternalFeedsClient | None = None,
        *,
        memory: Any | None = None,
        world_step_interval_minutes: float = 90.0,
        texture_seed_probability: float = 0.65,
        bootstrap_day0_horizon: bool | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.llm = llm
        self.feeds = feeds
        self.memory = memory
        self._clock: Clock = resolve_clock(clock)
        self._world_step_interval_minutes = max(1.0, float(world_step_interval_minutes))
        self._texture_seed_probability = max(0.0, min(1.0, float(texture_seed_probability)))
        # Real LLM clients bootstrap Day-0 macro life arcs immediately so she already lives
        # inside ongoing personal arcs from Hour 0; offline StubLLMs opt in explicitly.
        self._bootstrap_day0_horizon = (
            isinstance(llm, UnifiedLLMClient)
            if bootstrap_day0_horizon is None
            else bool(bootstrap_day0_horizon)
        )
        self.last_semantic_takeaway: dict[str, str] | None = None
        self.last_resolved_lingering_indices: list[int] = []
        self.last_resolved_lingering_map: dict[int, str] = {}
        self.last_resolved_cues: list[str] = []
        self._last_prompted_lingering_map: dict[int, str] = {}
        self._seed_core_npcs_if_empty()

    @staticmethod
    def _open_causal_since(local: datetime) -> datetime:
        return local - timedelta(days=21)

    def _active_open_causal_events(self, local: datetime, *, limit: int) -> list[WorldEvent]:
        cutoff = self._open_causal_since(local)
        try:
            return self.store.open_causal_events(limit=limit, since=cutoff)
        except TypeError:
            return self.store.open_causal_events(limit=limit)

    def _seed_core_npcs_if_empty(self) -> None:
        if self.store.all_npcs():
            return
        ts = self._clock.now()
        for npc_id, name, relation, recent_state in _CORE_NPCS:
            self.store.upsert_npc(
                NPCProfile(
                    npc_id=npc_id,
                    name=name,
                    relation=relation,
                    recent_state=recent_state,
                    open_notes=[],
                    last_updated_at=ts,
                )
            )

    # -------------------- Embodied State --------------------
    def load_embodied(self) -> EmbodiedState:
        raw = self.store.load_kv("embodied_state")
        if isinstance(raw, dict):
            return EmbodiedState.from_dict(raw)
        return EmbodiedState()

    def save_embodied(self, state: EmbodiedState) -> None:
        ts_dt = to_shanghai(state.updated_at) or self._clock.now()
        norm_loc = (state.location or "").strip()
        norm_app = (state.appearance or "").strip()
        norm_cp = (state.co_presence or "").strip()
        raw_anchor = self.store.load_kv("embodied_scene_anchor")
        prev_chg = to_shanghai(raw_anchor.get("changed_at")) if isinstance(raw_anchor, dict) else None
        same_scene = (
            isinstance(raw_anchor, dict)
            and str(raw_anchor.get("location") or "").strip() == norm_loc
            and str(raw_anchor.get("appearance") or "").strip() == norm_app
            and str(raw_anchor.get("co_presence") or "").strip() == norm_cp
            and prev_chg is not None
            and prev_chg <= ts_dt
        )
        if not same_scene:
            self.store.save_kv(
                "embodied_scene_anchor",
                {
                    "location": norm_loc,
                    "appearance": norm_app,
                    "co_presence": norm_cp,
                    "changed_at": ts_dt.isoformat(),
                },
                at=ts_dt,
            )
        self.store.save_kv("embodied_state", state.to_dict(), at=state.updated_at)

    def live_physiology_snapshot(self, now: datetime) -> dict[str, float | bool]:
        """Compute live time-evolved biological snapshot without mutating persisted state."""
        local = to_shanghai(now) or self._clock.now()
        e = self.load_embodied()
        stale_min = (
            max(0.0, (local - e.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0)
            if e.updated_at is not None
            else 0.0
        )
        live_awake = min(
            24.0,
            e.awake_hours + (stale_min / 60.0 if (not e.asleep and e.updated_at is not None) else 0.0),
        )
        if e.asleep:
            live_energy = 0.05
        elif e.updated_at is not None and stale_min > 1.0:
            e_now = compute_borbely_energy(
                awake_hours=live_awake,
                sleep_debt_hours=e.sleep_debt_hours,
                local=local,
                asleep=False,
                slept_well=e.slept_well,
            )
            # Smoothly converge from persisted snapshot toward live Borbély equilibrium (zero rebound!)
            alpha = min(1.0, stale_min / 30.0)
            blended = float(e.energy_level) * (1.0 - alpha) + e_now * alpha
            live_energy = round(max(0.08, min(0.98, blended)), 4)
        else:
            live_energy = round(max(0.05, min(0.98, float(e.energy_level))), 4)
        val, aro = decay_core_affect(
            e.core_affect_valence,
            e.core_affect_arousal,
            updated_at=e.affect_updated_at or e.updated_at,
            now=local,
        )
        absorption = effective_activity_absorption(e, local)
        return {
            "asleep": bool(e.asleep),
            "awake_hours": round(live_awake, 2),
            "sleep_debt_hours": round(float(e.sleep_debt_hours), 3),
            "energy_level": live_energy,
            "core_affect_valence": val,
            "core_affect_arousal": aro,
            "activity_absorption": absorption,
        }

    def perturb_core_affect(
        self,
        *,
        valence_delta: float = 0.0,
        arousal_delta: float = 0.0,
        now: datetime | None = None,
    ) -> EmbodiedState:
        """Stimulus-agnostic autonomic perturbation (Zillmann excitation transfer).

        Called equally by WorldEngine causal events, solitary reflections, and bookkept turns.
        """
        local = to_shanghai(now) or self._clock.now()
        e = self.load_embodied()
        cur_v, cur_a = decay_core_affect(
            e.core_affect_valence,
            e.core_affect_arousal,
            updated_at=e.affect_updated_at or e.updated_at,
            now=local,
        )
        try:
            dv_f = float(valence_delta)
        except (TypeError, ValueError):
            dv_f = 0.0
        try:
            da_f = float(arousal_delta)
        except (TypeError, ValueError):
            da_f = 0.0
        dv = max(-0.6, min(0.6, dv_f)) if math.isfinite(dv_f) else 0.0
        da = max(-0.4, min(0.65, da_f)) if math.isfinite(da_f) else 0.0
        e.core_affect_valence = round(max(-1.0, min(1.0, cur_v + dv)), 4)
        e.core_affect_arousal = round(max(0.0, min(1.0, cur_a + da)), 4)
        e.affect_updated_at = local
        self.save_embodied(e)
        return e

    def reset_affect_on_sleep(
        self,
        *,
        now: datetime | None = None,
        slept_hours: float | None = None,
        embodied: EmbodiedState | None = None,
        save: bool = True,
    ) -> EmbodiedState:
        """Single source of truth for physiological sleep-boundary reset (debt, affect, energy, awake)."""
        local = to_shanghai(now) or self._clock.now()
        e = embodied if embodied is not None else self.load_embodied()
        e.asleep = False
        eff_sleep = float(slept_hours) if (slept_hours is not None and math.isfinite(float(slept_hours))) else 7.5
        e.slept_well = eff_sleep >= 6.0
        e.awake_hours = 0.5
        if eff_sleep >= 7.2:
            e.sleep_debt_hours = round(max(0.0, e.sleep_debt_hours - (eff_sleep - 6.8)), 3)
        else:
            e.sleep_debt_hours = round(min(12.0, e.sleep_debt_hours + max(0.0, 7.2 - eff_sleep)), 3)
        e.core_affect_arousal = round(e.core_affect_arousal * 0.15, 4)
        e.core_affect_valence = round(e.core_affect_valence * 0.25, 4)
        if abs(e.core_affect_valence) < 0.04:
            e.core_affect_valence = 0.0
        if e.core_affect_arousal < 0.04:
            e.core_affect_arousal = 0.0
        e.affect_updated_at = local
        e.energy_level = compute_borbely_energy(
            awake_hours=e.awake_hours,
            sleep_debt_hours=e.sleep_debt_hours,
            local=local,
            asleep=False,
            slept_well=e.slept_well,
        )
        e.activity_absorption = 0.18
        e.physical_friction = ""
        # Reset ephemeral overnight venue/activity/appearance on wake so yesterday's library/canteen
        # never lingers as a zombie location after sleeping!
        resolved_home = self._resolve_home_sleep_location(local, embodied=e)
        if e.location_kind != "residence" or not (e.location or "").strip() or resolved_home != e.location.strip():
            e.location = resolved_home
        e.location_kind = "residence"
        e.home_city = self._resolve_home_city(local)
        e.current_activity = "刚睡醒，还在屋里缓着"
        e.co_presence = ""
        e.appearance = EmbodiedState().appearance
        e.physical_feel = (
            "刚睡醒，精神还不错" if e.slept_well else "睡得有点短，还有点犯困"
        )
        e.updated_at = local
        if save:
            self.save_embodied(e)
            meta = self._load_meta()
            if (ss := to_shanghai(meta.get("sleep_started_at"))) is not None:
                meta["last_sleep_window"] = {"start": ss.isoformat(), "end": local.isoformat()}
            meta.pop("sleep_started_at", None)
            meta["last_woke_up_at"] = local.isoformat()
            self._save_meta(meta, at=local)
        return e

    def _resolve_home_city(
        self,
        local: datetime,
        horizon: dict[str, Any] | None = None,
    ) -> str:
        """Resolve canonical current base city (`shanghai` | `jiaxing`) from structured state."""
        hz = horizon if isinstance(horizon, dict) else self.load_macro_horizon()
        hz_city = normalize_home_city(hz.get("home_city"))
        if hz_city is not None:
            return hz_city
        return normalize_home_city(compute_biographical_stage(local).get("home_city")) or "shanghai"

    def _resolve_home_sleep_location(
        self,
        local: datetime,
        embodied: EmbodiedState | None = None,
    ) -> str:
        """Resolve sleep/wake residence from structured `home_city`, keeping valid same-city residences."""
        home_city = self._resolve_home_city(local)
        if embodied is not None and embodied.location_kind == "residence":
            cur_loc = (embodied.location or "").strip()
            if cur_loc:
                emb_city = normalize_home_city(embodied.home_city) or _CANONICAL_RESIDENCE_CITY.get(cur_loc)
                if emb_city is None or emb_city == home_city:
                    return cur_loc
        if home_city == "jiaxing":
            return _JIAXING_SLEEP_LOCATION
        return EmbodiedState().location

    def apply_state_proposal(
        self,
        proposal: EmbodiedTransitionProposal | dict[str, Any] | None,
        *,
        now: datetime | None = None,
        force_wake: bool = False,
        embodied: EmbodiedState | None = None,
        meta: dict[str, Any] | None = None,
        save: bool = True,
        stale_reference_at: datetime | None = None,
    ) -> EmbodiedState:
        """Single-point deterministic physical-invariant validator for ALL embodied state transitions."""
        local = to_shanghai(now) or self._clock.now()
        e = embodied if embodied is not None else self.load_embodied()
        m = meta if meta is not None else self._load_meta()
        if proposal is None:
            return e
        if isinstance(proposal, dict):
            prop = EmbodiedTransitionProposal.from_dict(proposal, currently_asleep=bool(e.asleep))
        else:
            prop = proposal
        if prop is None:
            return e

        def _clean_activity(val: str | None) -> str:
            return (val or "").strip()[:80]

        sleep_trans = (prop.sleep_transition or "").strip().lower() if prop.sleep_transition else ""
        if sleep_trans == "enter":
            was_asleep = bool(e.asleep)
            proposed_kind = (
                normalize_location_kind(prop.location_kind, default=e.location_kind)
                if prop.location_kind is not None
                else e.location_kind
            )
            proposed_loc = prop.location.strip() if isinstance(prop.location, str) and prop.location.strip() else ""
            non_residence = e.location_kind != "residence" or proposed_kind != "residence"
            target_city = self._resolve_home_city(local)
            if not non_residence and proposed_loc:
                prop_city = normalize_home_city(prop.home_city)
                if proposed_loc == (e.location or "").strip() and prop_city is None:
                    target_embodied = e
                else:
                    target_embodied = EmbodiedState(
                        location=proposed_loc,
                        location_kind="residence",
                        home_city=prop_city or "",
                    )
            else:
                target_embodied = e
            e.location = self._resolve_home_sleep_location(local, embodied=target_embodied)
            e.location_kind = "residence"
            e.home_city = target_city
            e.asleep = True
            e.co_presence = ""
            e.energy_level = 0.05
            e.activity_absorption = 1.0
            e.physical_friction = "正在睡觉，没看手机"
            e.physical_feel = (prop.physical_feel or "").strip() or "入睡中"
            act_str = _clean_activity(prop.activity)
            if act_str:
                e.current_activity = act_str
            elif non_residence or not was_asleep or not (e.current_activity or "").strip():
                e.current_activity = "睡觉中"
            if prop.appearance and prop.appearance.strip():
                e.appearance = prop.appearance.strip()
            e.updated_at = local
            if not was_asleep or not m.get("sleep_started_at"):
                m["sleep_started_at"] = local.isoformat()
            if save:
                self.save_embodied(e)
                self._save_meta(m, at=local)
                if self.get_pending_intention():
                    self.store.save_kv("pending_life_intention", "", at=local)
            return e

        if sleep_trans == "wake" and e.asleep:
            sleep_started = to_shanghai(m.get("sleep_started_at")) or stale_reference_at or e.updated_at
            slept_hours = (
                max(0.0, (local - sleep_started).total_seconds() / 3600.0)
                if sleep_started is not None
                else 7.5
            )
            if (not force_wake) and slept_hours < 0.5:
                return e
            self.reset_affect_on_sleep(now=local, slept_hours=slept_hours, embodied=e, save=False)
            if sleep_started is not None:
                m["last_sleep_window"] = {"start": sleep_started.isoformat(), "end": local.isoformat()}
            m.pop("sleep_started_at", None)
            m["last_woke_up_at"] = local.isoformat()
            act_str = _clean_activity(prop.activity)
            if act_str:
                e.current_activity = act_str
            if prop.appearance and prop.appearance.strip():
                e.appearance = prop.appearance.strip()
            if prop.physical_feel and prop.physical_feel.strip():
                e.physical_feel = prop.physical_feel.strip()
            if save:
                self.save_embodied(e)
                self._save_meta(m, at=local)
            return e

        if e.asleep:
            return e

        ref_at = stale_reference_at if stale_reference_at is not None else e.updated_at
        ref_elapsed_h = (
            (local - ref_at.astimezone(SHANGHAI_TZ)).total_seconds() / 3600.0
            if ref_at is not None
            else 0.0
        )
        if embodied is None and ref_at is not None and local > ref_at:
            e.activity_absorption = effective_activity_absorption(e, local)
            v_dec, a_dec = decay_core_affect(
                e.core_affect_valence,
                e.core_affect_arousal,
                updated_at=e.affect_updated_at or ref_at,
                now=local,
            )
            e.core_affect_valence = v_dec
            e.core_affect_arousal = a_dec
            e.affect_updated_at = local
            elapsed_h = max(0.0, ref_elapsed_h)
            e.awake_hours = round(min(24.0, e.awake_hours + elapsed_h), 2)
            e.energy_level = compute_borbely_energy(
                awake_hours=e.awake_hours,
                sleep_debt_hours=e.sleep_debt_hours,
                local=local,
                asleep=False,
                slept_well=e.slept_well,
            )

        prev_kind = e.location_kind
        prev_loc = (e.location or "").strip()
        prev_stale = ref_at is not None and ref_elapsed_h >= 1.0
        prop_loc = prop.location.strip() if isinstance(prop.location, str) and prop.location.strip() else ""
        if prop.location_kind is not None and str(prop.location_kind).strip():
            new_kind = normalize_location_kind(prop.location_kind, default=prev_kind)
        elif prop_loc and prop_loc != prev_loc:
            new_kind = "public_venue"
        else:
            new_kind = prev_kind

        cross_kind = new_kind != prev_kind
        is_transit = new_kind == "transit"
        if is_transit or cross_kind or prev_stale:
            e.co_presence = ""
            e.physical_friction = ""
            if prev_stale:
                e.physical_feel = "状态自然"
            if prev_stale and not prop_loc and prop.location_kind is None and e.location_kind != "residence":
                e.location = ""

        e.location_kind = new_kind
        if prop_loc:
            e.location = prop_loc
        if new_kind == "residence":
            if prop.home_city:
                e.home_city = prop.home_city
            elif prev_kind != "residence" or prop_loc != prev_loc or not e.home_city:
                e.home_city = self._resolve_home_city(local)
        else:
            e.home_city = ""
        act_str = _clean_activity(prop.activity)
        if act_str:
            e.current_activity = act_str
        if prop.appearance and prop.appearance.strip():
            e.appearance = prop.appearance.strip()
        if prop.physical_feel and prop.physical_feel.strip():
            e.physical_feel = prop.physical_feel.strip()
        if prop.co_presence is not None:
            e.co_presence = prop.co_presence.strip()
        if prop.physical_friction is not None:
            e.physical_friction = prop.physical_friction.strip()
        if prop.activity_absorption is not None:
            e.activity_absorption = round(max(0.0, min(0.95, float(prop.activity_absorption))), 4)
        elif is_transit or cross_kind:
            e.activity_absorption = max(e.activity_absorption, 0.35)
        e.updated_at = local
        if save:
            self.save_embodied(e)
            self._save_meta(m, at=local)
        return e

    # -------------------- Character Self-Agency (Mind -> World) --------------------
    def get_pending_intention(self) -> str:
        raw = self.store.load_kv("pending_life_intention", "")
        return str(raw or "").strip()

    def apply_self_intention(self, intention: str, *, now: datetime | None = None) -> None:
        """Record character self-chosen life intention and update awake activity via state invariants."""
        clean = str(intention or "").strip()
        if not clean:
            return
        local = to_shanghai(now) or self._clock.now()
        self.store.save_kv("pending_life_intention", clean[:120], at=local)
        if not self.load_embodied().asleep:
            self.apply_state_proposal(EmbodiedTransitionProposal(activity=clean), now=local)
        self.stall_active_personal_threads(
            now=local,
            reason=f"先去{clean}，这边暂搁",
            skip_title_cue=clean,
        )

    # -------------------- Bidirectional Personal Threads (3-7d Life Arcs) --------------------
    @staticmethod
    def _normalize_personal_thread_state(raw_state: Any) -> str:
        s = str(raw_state or "active").strip().lower()
        if s in {"done", "completed", "finished", "abandoned", "cancelled", "完成", "做完", "放弃", "作罢"}:
            return "done"
        if s in {"stalled", "paused", "stuck", "delayed", "搁置", "拖延", "卡壳", "暂停", "停摆"}:
            return "stalled"
        return "active"

    @staticmethod
    def _coerce_personal_threads(raw: Any) -> list[dict[str, str]]:
        if not isinstance(raw, list):
            return []
        out: list[dict[str, str]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            tid = str(item.get("id") or "").strip() or f"pth:{uuid.uuid4().hex[:8]}"
            state = WorldEngine._normalize_personal_thread_state(item.get("state"))
            prog = str(item.get("progress") or "").strip()
            upd_at = str(item.get("updated_at") or "").strip()
            out.append({"id": tid, "title": title, "progress": prog, "state": state, "updated_at": upd_at})
        return out

    def get_active_personal_threads(self, *, meta: dict[str, Any] | None = None) -> list[dict[str, str]]:
        m = meta if meta is not None else self._load_meta()
        threads = self._coerce_personal_threads(m.get("active_personal_threads"))
        return [t for t in threads if t["state"] in {"active", "stalled"}][-2:]

    @staticmethod
    def _matches_thread_title(existing_title: str, candidate_title: str) -> bool:
        if not existing_title or not candidate_title:
            return False
        if existing_title == candidate_title:
            return True
        _, ov = bigram_overlap_ratio(thought_bigrams(existing_title), thought_bigrams(candidate_title))
        return ov >= _THOUGHT_BGE_WITH_BIGRAM_MIN

    def apply_personal_thread_updates(
        self,
        updates: Any,
        *,
        local: datetime,
        meta: dict[str, Any] | None = None,
    ) -> set[str]:
        """Apply top-down personal-thread additions, progress updates, stalls, and completions."""
        upd_list = [updates] if isinstance(updates, dict) else (updates if isinstance(updates, list) else [])
        if not upd_list:
            return set()
        own_meta = meta is None
        m = meta if meta is not None else self._load_meta()
        active = self._coerce_personal_threads(m.get("active_personal_threads"))
        archived = self._coerce_personal_threads(m.get("archived_personal_threads"))
        touched_ids: set[str] = set()
        local_iso = local.isoformat()

        for entry in upd_list:
            if not isinstance(entry, dict):
                continue
            raw_id = str(entry.get("id") or "").strip()
            raw_title = _soft_hazy_clip(str(entry.get("title") or "").strip(), max_chars=48)
            raw_prog = entry.get("progress") if "progress" in entry else (entry.get("note") or entry.get("stage"))
            prog = _soft_hazy_clip(str(raw_prog or "").strip(), max_chars=100) if raw_prog is not None else None
            has_state = "state" in entry or "status" in entry
            new_state = (
                self._normalize_personal_thread_state(entry.get("state") if "state" in entry else entry.get("status"))
                if has_state
                else None
            )

            match_idx: int | None = None
            for idx, cur in enumerate(active):
                if (raw_id and cur["id"] == raw_id) or self._matches_thread_title(cur["title"], raw_title):
                    match_idx = idx
                    break

            if match_idx is not None:
                cur = dict(active[match_idx])
                if raw_title:
                    cur["title"] = raw_title
                if prog is not None:
                    cur["progress"] = prog
                if new_state is not None:
                    cur["state"] = new_state
                cur["updated_at"] = local_iso
                touched_ids.add(cur["id"])
                if cur["state"] == "done":
                    active.pop(match_idx)
                    archived.append(cur)
                else:
                    active[match_idx] = cur
            elif raw_title and (new_state is None or new_state != "done"):
                new_item = {
                    "id": raw_id or f"pth:{uuid.uuid4().hex[:8]}",
                    "title": raw_title,
                    "progress": prog or "刚开始推进",
                    "state": new_state or "active",
                    "updated_at": local_iso,
                }
                touched_ids.add(new_item["id"])
                active.append(new_item)

        while len(active) > 2:
            overflow = active.pop(0)
            archived.append(overflow)
        m["active_personal_threads"] = active
        m["archived_personal_threads"] = archived[-12:]
        if own_meta:
            self._save_meta(m, at=local)
        return touched_ids

    def stall_active_personal_threads(
        self,
        *,
        now: datetime,
        reason: str,
        exclude_ids: set[str] | tuple[str, ...] = (),
        skip_title_cue: str = "",
        meta: dict[str, Any] | None = None,
    ) -> bool:
        """Bottom-up stall/interruption of active personal threads (energy drop, distress, QQ chat, or reroute)."""
        own_meta = meta is None
        m = meta if meta is not None else self._load_meta()
        active = self._coerce_personal_threads(m.get("active_personal_threads"))
        if not active:
            return False
        local_iso = (to_shanghai(now) or self._clock.now()).isoformat()
        clean_reason = str(reason or "").strip()
        excl = set(exclude_ids or ())
        changed = False
        for item in active:
            if item["state"] != "active" or item["id"] in excl:
                continue
            if skip_title_cue and (
                item["title"] in skip_title_cue
                or self._matches_thread_title(item["title"], skip_title_cue)
            ):
                continue
            item["state"] = "stalled"
            if clean_reason and clean_reason not in item["progress"]:
                base_p = item["progress"].rstrip("；;。")
                item["progress"] = f"{base_p}（{clean_reason}）" if base_p else clean_reason
            item["updated_at"] = local_iso
            changed = True
        if changed:
            m["active_personal_threads"] = active
            if own_meta:
                self._save_meta(m, at=to_shanghai(now) or self._clock.now())
        return changed

    # -------------------- World Events --------------------
    def add_event(self, ev: WorldEvent) -> None:
        self.store.add_world_event(ev)

    # -------------------- Bidirectional User Leads --------------------
    def record_user_lead(self, lead: str, *, at: datetime | None = None) -> None:
        clean = lead.strip()
        if not clean:
            return
        leads = self.get_user_leads()
        if clean not in leads:
            leads.append(clean)
            self.store.save_kv("world_leads", leads[-16:], at=to_shanghai(at) or self._clock.now())

    def get_user_leads(self) -> list[str]:
        raw = self.store.load_kv("world_leads")
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x).strip()]

    def _consume_user_lead(self, matched_lead: str, *, at: datetime | None = None) -> None:
        needle = matched_lead.strip()
        if not needle:
            return
        leads = self.get_user_leads()
        remaining = [ld for ld in leads if not matches_resolution_cue(ld, needle)]
        if len(remaining) != len(leads):
            self.store.save_kv("world_leads", remaining, at=to_shanghai(at) or self._clock.now())

    # -------------------- Passive External Feed --------------------
    def get_passive_feed(self) -> list[str]:
        raw = self.store.load_kv("passive_feed")
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x).strip()]

    def set_passive_feed(self, items: list[str], *, at: datetime | None = None) -> None:
        seen: set[str] = set()
        clean: list[str] = []
        for item in items:
            text = str(item).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            clean.append(text)
        self.store.save_kv("passive_feed", clean[:24], at=to_shanghai(at) or self._clock.now())

    # -------------------- Post-Speech Reconciliation --------------------
    def get_pending_world_checks(self) -> list[str]:
        raw = self.store.load_kv("pending_world_checks")
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x).strip()]

    def async_reconcile_from_speech(
        self,
        *,
        note: str,
        npc_name: str | None = None,
        at: datetime | None = None,
    ) -> None:
        """Record speech commitments/unknowns so subsequent world ticks stay coherent."""
        clean = note.strip()
        if not clean:
            return
        ts = to_shanghai(at) or self._clock.now()

        if npc_name and npc_name.strip():
            target = npc_name.strip()
            if self.store.append_npc_note(target, clean, at=ts):
                return
            alias_id = _NPC_RELATION_ALIASES.get(target)
            if alias_id and self.store.append_npc_note(alias_id, clean, at=ts):
                return
            for npc in self.store.all_npcs():
                if target in npc.name or npc.name in target:
                    if self.store.append_npc_note(npc.npc_id, clean, at=ts):
                        return

        entry = f"{npc_name.strip()}：{clean}" if (npc_name and npc_name.strip()) else clean
        checks = self.get_pending_world_checks()
        if entry not in checks:
            checks.append(entry)
            self.store.save_kv("pending_world_checks", checks[-12:], at=ts)

    def _resolve_pending_checks(self, resolved: list[str], *, at: datetime | None = None) -> None:
        if not resolved:
            return
        needles = [str(x).strip() for x in resolved if str(x).strip()]
        if not needles:
            return
        checks = self.get_pending_world_checks()
        remaining = [
            item
            for item in checks
            if not any(matches_resolution_cue(item, n) for n in needles)
        ]
        if len(remaining) != len(checks):
            self.store.save_kv("pending_world_checks", remaining, at=to_shanghai(at) or self._clock.now())

    # -------------------- Pure Calendar Reality --------------------
    def special_date_cues(self, now: datetime) -> list[str]:
        """Pure CST calendar reality: Celia's 04-12 birthday (0..2d), CN holidays, exam weeks."""
        local = to_shanghai(now) or self._clock.now()
        today = local.date()
        cues: list[str] = []

        # 1. Celia's birthday (2005-04-12), strictly within 0..2 days
        bday = date(today.year, 4, 12)
        bday_delta = (bday - today).days
        if 0 <= bday_delta <= 2:
            age = today.year - 2005
            if bday_delta == 0:
                cues.append(f"今天是我的 {age} 岁生日（4月12日）")
            elif bday_delta == 1:
                cues.append(f"明天（4月12日）是我的 {age} 岁生日")
            else:
                cues.append(f"后天（4月12日）是我的 {age} 岁生日")

        # 2. Major fixed Chinese public holidays
        md = (today.month, today.day)
        if md == (1, 1):
            cues.append("今天是元旦假期")
        elif md == (12, 31):
            cues.append("今天是跨年夜（12月31日）")
        elif (4, 4) <= md <= (4, 6):
            cues.append("当前正值清明假期前后")
        elif (5, 1) <= md <= (5, 5):
            cues.append("当前正值五一劳动节假期")
        elif (10, 1) <= md <= (10, 7):
            cues.append("当前正值国庆长假")

        # 3. Major lunar Chinese holidays (0..1 day ahead)
        for h_date, h_name in _LUNAR_HOLIDAYS.get(today.year, ()):
            diff = (h_date - today).days
            if diff == 0:
                cues.append(f"今天是{h_name}")
            elif diff == 1:
                cues.append(f"明天是{h_name}")

        # 4. General university academic calendar context (no fabricated exams)
        if md >= (12, 20) or md <= (1, 15):
            cues.append("正值高校秋季学期期末周/结课论文阶段")
        elif (6, 15) <= md <= (7, 5):
            cues.append("正值高校春季学期期末周/结课考核阶段")
        elif (1, 18) <= md <= (2, 25):
            cues.append("正值高校寒假期间")
        elif (7, 10) <= md <= (8, 28):
            cues.append("正值高校暑假期间")
        elif (9, 1) <= md <= (9, 10):
            cues.append("正值秋季新学期开学季")

        return cues

    # -------------------- 7-Day Soft Variety Summary --------------------
    def recent_7d_variety_summary(self, now: datetime) -> str:
        """Compute a concise 7-day soft variety hint for the World Author LLM."""
        local = to_shanghai(now) or self._clock.now()
        since = local - timedelta(days=7)
        events = self.store.recent_world_events(limit=60, since=since)
        embodied = self.load_embodied()
        all_npcs = self.store.all_npcs()

        if not events:
            return (
                f"近7天暂无已记录世界事件；当前在「{embodied.location}」（{embodied.current_activity}）。"
                "后续生活可自然在校内日常、上海校外漫游与亲友联系之间呼吸展开。"
            )

        ambient_count = sum(1 for e in events if e.causal_weight != "causal")
        causal_count = sum(1 for e in events if e.causal_weight == "causal")

        campus_hits = 0
        city_hits = 0
        family_friend_hits = 0
        seen_npcs: set[str] = set()

        campus_kw = ("宿舍", "食堂", "图书馆", "教室", "教学楼", "华东师大", "校园", "操场", "社团", "自习")
        city_kw = ("咖啡", "书店", "展", "地铁", "街", "公园", "电影", "商场", "外滩", "静安", "徐汇", "长宁", "苏州河", "市集")
        family_kw = ("嘉兴", "妈妈", "爸爸", "沈岚", "许桥", "陈嘉禾", "林夏", "苏汀", "家里", "老家", "电话", "视频")

        for ev in events:
            ev_npcs = {name.strip() for name in ev.involved_npcs if name.strip()}
            seen_npcs.update(ev_npcs)
            text = ev.summary
            if any(k in text for k in campus_kw):
                campus_hits += 1
            if any(k in text for k in city_kw):
                city_hits += 1
            if any(k in text for k in family_kw) or bool(
                ev_npcs & {"沈岚", "爸爸", "许桥", "陈嘉禾", "林夏"}
            ):
                family_friend_hits += 1

        quiet_npcs = [npc.name for npc in all_npcs if npc.name not in seen_npcs]
        parts = [
            f"近7天共记录 {len(events)} 件事（日常纹理 {ambient_count} 条，因果事件 {causal_count} 条）；"
            f"当前位于「{embodied.location}」。",
            f"场景分布参考：校内约 {campus_hits} 次、上海校外约 {city_hits} 次、亲友互动约 {family_friend_hits} 次。",
        ]
        if seen_npcs:
            parts.append(f"近期有交集的人：{'、'.join(sorted(seen_npcs))}。")
        if quiet_npcs:
            parts.append(f"近几天暂无新动态的熟人：{'、'.join(quiet_npcs[:5])}（可自然想起，不必硬凑）。")
        bio = compute_biographical_stage(local)
        horizon = self.load_macro_horizon()
        home_city = self._resolve_home_city(local, horizon=horizon)
        if home_city == "jiaxing":
            if "寒假" in str(bio.get("life_stage") or ""):
                parts.append("当前处于寒假返乡阶段，日常活动自然围绕嘉兴老街书店、家里、本地街巷或亲友走动展开，勿瞬移回上海。")
            else:
                parts.append("当前常驻浙江嘉兴老家，日常活动自然围绕嘉兴老街书店、家里、本地街巷或亲友走动展开，勿凭空瞬移回上海。")
        elif campus_hits >= 4 and city_hits == 0:
            parts.append("软提示：近几天大多待在校内，若时间精力合适也可自然出门逛逛上海街巷或换个环境。")

        # 7:3 tonal breathing mirror (soft factual balance so life stays 70% lively everyday vitality + 30% depth)
        heavy_markers = ("压力", "受挫", "焦虑", "拒信", "打回", "批评", "吵", "矛盾", "发闷", "腰伤", "房租", "发愁", "难受", "熬夜", "失眠", "拖延", "翻车")
        light_markers = ("好笑", "荒诞", "逗乐", "松了口气", "顺利", "开心", "暖", "好吃", "好看", "惊喜", "舒服", "晒太阳", "散步", "咖啡", "笑")
        tail_evs = events[-6:]
        heavy_cnt = sum(1 for ev in tail_evs if any(k in ev.summary for k in heavy_markers))
        light_cnt = sum(1 for ev in tail_evs if any(k in ev.summary for k in light_markers))
        if len(tail_evs) >= 4 and heavy_cnt >= 3 and light_cnt <= 1:
            parts.append(
                "情绪质感软参考：近几拍现实压力与沉重片段偏密集，她的大学生活同样自然包含轻快烟火、荒诞幽默见闻、做成小事后的踏实感与审美愉悦的呼吸空间（自然交替，绝不滑成单一苦情基调）。"
            )
        return " ".join(parts)

    # -------------------- Independent World Tick --------------------
    def _load_meta(self) -> dict[str, Any]:
        raw = self.store.load_kv("world_meta")
        return dict(raw) if isinstance(raw, dict) else {}

    def _save_meta(self, meta: dict[str, Any], *, at: datetime) -> None:
        self.store.save_kv("world_meta", meta, at=at)

    def _update_circadian(
        self,
        embodied: EmbodiedState,
        meta: dict[str, Any],
        local: datetime,
    ) -> tuple[bool, float | None]:
        """Advance awake_hours and handle sleep/wake transitions without mid-sleep settlement.

        Returns `(just_woke_up, slept_hours)`.
        """
        prev_at = embodied.updated_at
        dt_hours = (
            max(0.0, (local - prev_at).total_seconds() / 3600.0)
            if prev_at is not None
            else 0.0
        )

        if embodied.asleep:
            sleep_started = to_shanghai(meta.get("sleep_started_at")) or prev_at
            slept_hours = (
                max(0.0, (local - sleep_started).total_seconds() / 3600.0)
                if sleep_started is not None
                else 0.0
            )
            # Wake up only after genuine sleep in morning/midday (NEVER wake 12 min after bedtime at 23:10!).
            should_wake = (
                ((7 <= local.hour <= 11) and slept_hours >= 5.5)
                or ((8 <= local.hour <= 13) and slept_hours >= 3.5)
                or (slept_hours >= 9.0)
            )
            if should_wake:
                self.apply_state_proposal(
                    EmbodiedTransitionProposal(
                        sleep_transition="wake",
                        activity="刚醒不久，在宿舍缓神收拾",
                    ),
                    now=local,
                    embodied=embodied,
                    meta=meta,
                    save=False,
                )
                return True, round(slept_hours, 1)

            # Still asleep: ensure sleep_started_at is recorded; NEVER settle sleep yet.
            embodied.energy_level = 0.05
            embodied.activity_absorption = 1.0
            if not meta.get("sleep_started_at"):
                meta["sleep_started_at"] = (prev_at or local).isoformat()
            if not embodied.current_activity or embodied.current_activity == "空闲休息":
                embodied.current_activity = "睡觉中"
            if not embodied.physical_friction:
                embodied.physical_friction = "正在睡觉，没看手机"
            return False, None

        # Currently awake: advance awake_hours and Borbély physiological energy + affect decay
        if prev_at is not None and dt_hours > 0:
            embodied.awake_hours = round(min(24.0, embodied.awake_hours + dt_hours), 2)
        embodied.energy_level = compute_borbely_energy(
            awake_hours=embodied.awake_hours,
            sleep_debt_hours=embodied.sleep_debt_hours,
            local=local,
            asleep=False,
            slept_well=embodied.slept_well,
        )
        v_dec, a_dec = decay_core_affect(
            embodied.core_affect_valence,
            embodied.core_affect_arousal,
            updated_at=embodied.affect_updated_at or prev_at,
            now=local,
        )
        embodied.core_affect_valence = v_dec
        embodied.core_affect_arousal = a_dec
        embodied.affect_updated_at = local
        embodied.activity_absorption = effective_activity_absorption(embodied, local)

        # Express genuine physiological drowsiness without forcing a rigid midnight knockout:
        # she decides herself via life_intention when to sleep, while quiet deep-night hours
        # (01:30-05:59 after >=11h awake with no recent user chat in 90m, or >20h exhaustion)
        # naturally settle her into sleep so she doesn't stay magically awake all night until 10 AM.
        recent_user_chat_active = False
        if 1 <= local.hour < 6:
            recent_msgs = self.store.recent_messages(limit=4)
            user_times = [m.at for m in recent_msgs if m.speaker == "user"]
            if user_times and 0.0 <= (local - max(user_times)).total_seconds() <= 5400.0:
                recent_user_chat_active = True
        deep_night_settle = (
            (local.hour >= 2 or (local.hour == 1 and local.minute >= 30))
            and local.hour < 6
            and embodied.awake_hours >= 10.5
            and not recent_user_chat_active
        )
        if ((2 <= local.hour < 6) and embodied.awake_hours >= 20.0) or deep_night_settle:
            self.apply_state_proposal(
                EmbodiedTransitionProposal(
                    sleep_transition="enter",
                    activity="睡觉中",
                    physical_feel="实在熬不住睡着了",
                ),
                now=local,
                embodied=embodied,
                meta=meta,
                save=False,
            )
            return False, None
        if embodied.awake_hours >= 15.5 or ((0 <= local.hour < 6) and embodied.awake_hours >= 13.0):
            if "困" not in embodied.physical_feel and "累" not in embodied.physical_feel:
                embodied.physical_feel = "夜深了，很困，眼皮直打架"

        return False, None

    def _should_run_world_step(self, local: datetime, meta: dict[str, Any]) -> bool:
        eff_minutes = (
            min(self._world_step_interval_minutes, 60.0)
            if self.get_pending_intention()
            else self._world_step_interval_minutes
        )
        min_gap = timedelta(minutes=eff_minutes)
        last_step_at = to_shanghai(meta.get("last_world_step_at"))
        if last_step_at is not None and (local - last_step_at) < min_gap:
            return False
        recent = self.store.recent_world_events(limit=1)
        if recent and (local - recent[-1].occurred_at) < min_gap:
            return False
        return True

    def _build_world_step_user_prompt(
        self,
        local: datetime,
        *,
        just_woke_up: bool,
        slept_hours: float | None,
        elapsed_hours: float = 0.0,
        prev_location: str = "",
        prev_activity: str = "",
        needs_daily_outfit: bool = False,
        texture_seed: tuple[str, str] | None = None,
    ) -> str:
        """Cache-ordered world step prompt: stable background FIRST, volatile timestamp LAST."""
        hhmm = local.strftime("%Y-%m-%d %H:%M")
        wday = _WEEKDAYS_ZH[local.weekday()]
        daypart = _daypart_zh(local.hour)
        bio = compute_biographical_stage(local)
        horizon = self.load_macro_horizon()
        base_note = str(horizon.get("current_base_note") or bio["typical_base"])
        emb = self.load_embodied()

        # 1. Stable prefix (high DeepSeek KV cache hit across consecutive ticks!)
        sections: list[str] = [
            f"【当前所在城市与生活据点（地点演进务必严格遵守！）】\n{bio['age']} 岁｜{bio['life_stage']}｜据点：{base_note}",
        ]
        npcs = self.store.all_npcs()
        if npcs:
            sections.append("\n【身边熟悉的人】")
            for npc in npcs:
                extra = (
                    f"；近期挂念：{' / '.join(npc.open_notes[-3:])}"
                    if npc.open_notes
                    else ""
                )
                sections.append(f"- {npc.name}（{npc.relation}）：{npc.recent_state}{extra}")

        life_arcs = horizon.get("life_arcs") if isinstance(horizon.get("life_arcs"), list) else []
        milestones = horizon.get("settled_milestones") if isinstance(horizon.get("settled_milestones"), list) else []
        if life_arcs or milestones:
            sections.append("\n【近期跨周/跨月人生主线】")
            for arc in life_arcs[:3]:
                if isinstance(arc, dict) and arc.get("arc"):
                    nxt = f"（下一步：{arc['next_inflection']}）" if arc.get("next_inflection") else ""
                    sections.append(f"- 【{arc['arc']}】{arc.get('stage', '')}{nxt}")
            for ms in milestones[-4:]:
                sections.append(f"- [已落定] {ms}")

        # Feed McAdams Layer-2 Motivated Agent strivings from Tier-1 evolving chronicle so world ticks
        # organically test/support her living personal compass (rather than random gacha trivia).
        chronicle = self.store.load_kv("evolving_self_chronicle")
        if isinstance(chronicle, dict):
            strivings = [
                str(x).strip()
                for x in (chronicle.get("active_strivings") or [])
                if str(x).strip()
            ][:3]
            if strivings:
                sections.append(
                    "\n【角色当下往前走的个人奔头与小实验（现实演进可自然与之产生推进、惊喜或反预期碰撞）】\n"
                    + "\n".join(f"- {s}" for s in strivings)
                )

        # Surface up to 4 existing semantic repertoire angles so new takeaways can refine/update
        # schemas rather than blindly duplicating/overwriting old views.
        if hasattr(self.store, "all_active_memories_by_kind"):
            recent_sems = self.store.all_active_memories_by_kind(("semantic_repertoire",), limit=6)[-4:]
            if recent_sems:
                sem_bodies = [str(m.text).split("｜来源印象：", 1)[0].strip()[:64] for m in recent_sems]
                sem_bodies = [b for b in sem_bodies if b]
                if sem_bodies:
                    sections.append(
                        "\n【她脑海里已有的一些个人看法/审美角度（若本次见闻撞上同主题可顺势融合升级 semantic_takeaway，无关则忽略）】\n"
                        + "\n".join(f"- {b}" for b in sem_bodies)
                    )

        cues = self.special_date_cues(local)
        if cues:
            sections.append("\n【日历与时间节点】\n" + "\n".join(f"- {c}" for c in cues))

        leads = self.get_user_leads()
        if leads:
            sections.append("\n【对方曾随口安利过的线索（去不去全看自己兴致）】\n" + "\n".join(f"- {ld}" for ld in leads[-5:]))

        # 2. Semi-stable recent state & open arcs (deduped newest-per-thread so storylines never rewind!)
        recent_evs_24 = self.store.recent_world_events(limit=24)
        recent_evs = recent_evs_24[-5:]
        pending_intent = self.get_pending_intention()
        monotony_pause = (not pending_intent) and _detect_single_thread_monotony(recent_evs)

        open_arcs = (
            []
            if monotony_pause
            else _select_active_open_arcs(
                self._active_open_causal_events(local, limit=12),
                now=local,
                limit=3,
                max_age_days=5.0,
            )
        )
        if open_arcs:
            sections.append(
                "\n【尚未尘埃落定的重大生活线（严格向前推进，严禁倒带重演已经做过的旧步骤；已结案或已被新进展替代的旧线请把 event_id 放入 resolved_event_ids）】"
            )
            for arc in open_arcs:
                st = arc.occurred_at.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
                sections.append(
                    f"- ({arc.event_id}) [{st}] {arc.summary[:140]}｜未决边界：{arc.unknown_boundary[:80]}"
                )

        if recent_evs:
            sections.append("\n【最近真实发生的事】")
            for idx, ev in enumerate(recent_evs):
                st = ev.occurred_at.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
                summ = ev.summary if idx >= len(recent_evs) - 2 else (ev.summary[:100] + ("…" if len(ev.summary) > 100 else ""))
                sections.append(f"- [{st}] {summ}")

        fresh_feed_candidates = _filter_unconsumed_feed_items(self.get_passive_feed(), recent_evs_24)
        passive_feed = _select_prompt_feed_items(fresh_feed_candidates, limit=5)
        if passive_feed:
            sections.append(
                "\n【手机后台随手滑到过的内容（可选灵感）】\n"
                + "\n".join(f"- {_compact_feed_item_for_prompt(x, max_chars=84)}" for x in passive_feed)
            )

        sections.extend(
            [
                "\n【近7天生活节奏参考】",
                self.recent_7d_variety_summary(local),
            ]
        )

        nb = self.store.load_notebook()
        mood_bits = [f"当前心境：{nb.current_mood}"]
        prompt_thoughts = list(nb.lingering_thoughts[-6:])
        self._last_prompted_lingering_map = {idx: t for idx, t in enumerate(prompt_thoughts)}
        if prompt_thoughts:
            mood_bits.append(
                "心里挂着的事：\n"
                + "\n".join(f"  [L{idx}] {t}" for idx, t in enumerate(prompt_thoughts))
            )
        recent_chat = self.store.recent_messages(3)
        if recent_chat:
            chat_brief = " / ".join(
                f"{'她' if m.speaker == 'self' else '对方'}：{m.text[:36]}"
                for m in recent_chat
                if not (m.recalled and not m.seen_before_recall)
            )
            if chat_brief:
                mood_bits.append(f"最近聊天动向：{chat_brief}")
        active_threads = self.get_active_personal_threads()
        if active_threads:
            th_lines = [
                f"  - ({th['id']}) [{'暂搁' if th['state'] == 'stalled' else '进行中'}] 《{th['title']}》｜{th['progress']}"
                for th in active_threads
            ]
            mood_bits.append("手头在推进的 3–7 天个人小事（可静默推进、卡壳或完结，无需强造事件）：\n" + "\n".join(th_lines))
        sections.append("\n【角色内心与近期动向参考（只读，保持世界与聊天连贯）】\n" + "\n".join(mood_bits))

        # 3. Volatile tick-specific timestamp & directives LAST (maximizes KV cache hit!)
        sections.extend(
            [
                f"\n【上一个已知旧状态（距目标时刻已过去约 {elapsed_hours:.1f} 小时，请勿当作当前现状照抄！）】",
                f"当时地点与活动：{prev_location or emb.location}｜{prev_activity or emb.current_activity}",
                f"当时穿着与身边人：{emb.appearance}｜{emb.co_presence or '独处'}",
                f"\n【目标推进时刻（你要写的现状是这一刻！）】\n{hhmm}（{wday}·{daypart}，北京时间；{bio['season']}{bio['decade']}）｜天气：{emb.weather}｜已清醒约 {_format_awake_hours(emb.awake_hours)} 小时",
            ]
        )
        if just_woke_up:
            h_txt = f"约 {slept_hours:.1f} 小时" if slept_hours is not None else "一夜"
            sections.append(
                f"\n【睡眠结算提示】她刚刚从睡眠中醒来（睡了{h_txt}），现在可以自然结算早晨醒来后的状态。"
            )
        elif elapsed_hours >= 1.5 and prev_activity:
            sections.append(
                f"\n【时间流逝提示】距离上次世界步进已过去约 {elapsed_hours:.1f} 小时"
                f"（当时在「{prev_location}」，活动是「{prev_activity}」）。"
                "上一段活动早已自然结束，请直接把她推进到符合目标时刻的全新场景、活动与身边人状态，"
                "切勿把几小时前的一顿饭或一个微动作拖延到现在还没做完。"
            )
        if needs_daily_outfit:
            sections.append(
                f"\n【今日换装提示】新的一天开始了（天气：{emb.weather}），"
                "请彻底换一套与昨天不同款式和颜色的日常穿搭与发型/随身包（禁止沿用昨天的外套只改围巾）。"
            )
        if pending_intent:
            sections.append(
                f"\n【角色自主决定的当前行动意图（务必优先承接并演进现实结果：如顺利做成后的踏实/轻松回馈、亲友回复，或客观遇到的真实小波折）】\n- {pending_intent}"
            )
        elif monotony_pause:
            sections.append(
                "\n【防单线黑洞·生活呼吸切换】最近连续两拍都停在同一条琐事线上；她有自己完整丰富的大学日常，"
                "本拍请自然把镜头切到完全不同的生活维度（如刷到的 B 站/豆瓣/知乎内容、和室友周祺或高中老友群的另一件事、"
                "嘉兴父母书店近况、或出门去校园/上海街巷买吃的逛一逛），暂停继续死磕同一件旧事，并优先按平静日常（ambient）推进。"
            )
        elif texture_seed is not None:
            sections.append(
                "\n【本拍偶发生活发散切面（外部现实张力，打破温吞流水账，结合当下时间天气自然演进出客观具体的新事件，切忌连着几拍困在同一张书桌前）】\n"
                f"- {texture_seed[1]}"
            )
        # Anti-dorm-lockin nudge ONLY when consecutive awake ticks truly stayed inside the dorm room (>=3)
        dorm_streak = int(self._load_meta().get("consecutive_dorm_ticks") or 0)
        if (
            9 <= local.hour <= 21
            and dorm_streak >= 3
            and emb.location_kind == "residence"
            and not pending_intent
        ):
            sections.append(
                "\n【空间呼吸提示】近几拍一直待在寝室，此刻是白天/傍晚，请自然安排她走出寝室（食堂、校园、上海街巷、书店、咖啡馆或影院），别一直锁在书桌前。"
            )

        pending = [] if monotony_pause else self.get_pending_world_checks()
        if pending:
            sections.append("\n【聊天后待世界承接/核对的事项】")
            for item in pending:
                sections.append(f"- {item}")

        # Objective physical-world grounding against un-faded historical records in SQLite:
        # Keeps external reality entity names/facts consistent (e.g. a previously visited shop's real name)
        # while the character's subjective MindCore retains 100% authentic FTT memory fading!
        grounding_hints: list[str] = []
        if pending_intent:
            grounding_hints.append(pending_intent)
        grounding_hints.extend(pending)
        for cm in self.store.recent_messages(6):
            if not (cm.recalled and not cm.seen_before_recall) and (cm.text or "").strip():
                grounding_hints.append(cm.text.strip()[:90])
        raw_grounding = self._lookup_raw_grounding_facts(grounding_hints, limit=3)
        if raw_grounding:
            sections.append(
                "\n【客观历史事实底账（只读校对：若本拍承接行动意图或核实过往提过的店铺/人物/物件，"
                "客观现实里的名称与事实必须与此一致，严禁另起新名篡改历史）】"
            )
            for rf in raw_grounding:
                sections.append(f"- {rf}")

        sections.append("\n请基于以上客观现实，推进这一刻的独立世界状态，返回严格 JSON。")
        return "\n".join(sections)

    def _lookup_raw_grounding_facts(self, hints: list[str], *, limit: int = 3) -> list[str]:
        """Deterministically retrieve un-faded raw historical records matching world-step cues."""
        if not hints or not hasattr(self.store, "all_active_memories"):
            return []
        blob = " ".join(str(h or "").strip() for h in hints if str(h or "").strip())
        if len(blob) < 4:
            return []
        clean_q = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", blob)
        if len(clean_q) < 4:
            return []
        # Strip ultra-common Chinese particles before bigram matching so shared content nouns drive hits
        _stop = frozenset("的了着过吧呢嘛呀啊哦嗯哈就都也还又在把被让给和与跟我你他她它这那")
        q_chars = "".join(ch for ch in clean_q if ch not in _stop)
        if len(q_chars) < 2:
            return []
        q_bi = {q_chars[i : i + 2] for i in range(len(q_chars) - 1)}
        if not q_bi:
            return []

        scored: list[tuple[int, float, str]] = []
        try:
            records = self.store.all_active_memories(limit=250)
        except Exception:
            return []
        for rec in records:
            if getattr(rec, "kind", "") in {"semantic_repertoire", "idioculture"}:
                continue
            raw_txt = str(getattr(rec, "text", "") or "").strip()
            if len(raw_txt) < 8:
                continue
            r_clean = "".join(
                ch for ch in re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", raw_txt) if ch not in _stop
            )
            if len(r_clean) < 2:
                continue
            r_bi = {r_clean[i : i + 2] for i in range(len(r_clean) - 1)}
            shared = len(q_bi & r_bi)
            if shared >= 2:
                occ = to_shanghai(getattr(rec, "occurred_at", None))
                ts = occ.timestamp() if occ is not None else 0.0
                stamp = occ.strftime("%m-%d") if occ is not None else ""
                body = raw_txt if len(raw_txt) <= 180 else (raw_txt[:179] + "…")
                scored.append((shared, ts, f"[{stamp}] {body}" if stamp else body))
        scored.sort(key=lambda item: (-item[0], -item[1]))
        out: list[str] = []
        seen: set[str] = set()
        for _, _, line in scored:
            if line not in seen:
                seen.add(line)
                out.append(line)
            if len(out) >= limit:
                break
        return out

    def _apply_npc_updates(self, raw_updates: Any, *, local: datetime) -> None:
        if isinstance(raw_updates, dict):
            updates = [raw_updates]
        elif isinstance(raw_updates, list):
            updates = raw_updates
        else:
            return

        existing_list = self.store.all_npcs()
        by_id = {npc.npc_id: npc for npc in existing_list}
        by_name = {npc.name: npc for npc in existing_list}

        for entry in updates:
            if not isinstance(entry, dict):
                continue
            npc_id = str(entry.get("npc_id") or "").strip()
            name = str(entry.get("name") or "").strip()
            relation = str(entry.get("relation") or "").strip()
            recent_state = str(entry.get("recent_state") or "").strip()

            # Architectural boundary: NEVER register the QQ counterpart (real user) as a Ring 2 NPC,
            # so WorldEngine can never hallucinate offline parcels/actions from the user.
            cp_name = (self.config.counterpart_name or "").strip()
            if (
                name
                and cp_name
                and cp_name not in {"对方", "用户"}
                and (name == cp_name or cp_name in name)
            ):
                continue

            # Guard: never overwrite any relation with "(stranger)" / "stranger".
            if relation.lower() in {"(stranger)", "stranger"}:
                relation = ""

            target = by_id.get(npc_id) if npc_id else None
            if target is None and name:
                target = by_name.get(name)

            if target is None:
                if not name:
                    continue
                new_id = npc_id or f"npc:dyn-{uuid.uuid4().hex[:8]}"
                notes: list[str] = []
                add_note = str(entry.get("add_note") or entry.get("open_note") or "").strip()
                if add_note:
                    notes.append(add_note)
                for extra_n in (entry.get("open_notes") or []):
                    clean_n = str(extra_n).strip()
                    if clean_n and clean_n not in notes:
                        notes.append(clean_n)
                new_npc = NPCProfile(
                    npc_id=new_id,
                    name=name,
                    relation=relation or "近期生活里认识的人",
                    recent_state=recent_state or "刚在近期日常里有了交集",
                    open_notes=notes[-8:],
                    last_updated_at=local,
                )
                self.store.upsert_npc(new_npc)
                by_id[new_npc.npc_id] = new_npc
                by_name[new_npc.name] = new_npc
                continue

            if relation:
                target.relation = relation
            if recent_state:
                target.recent_state = recent_state

            resolve_note = str(entry.get("resolve_note") or "").strip()
            if resolve_note:
                target.open_notes = [
                    n for n in target.open_notes if not matches_resolution_cue(n, resolve_note)
                ]
            add_note = str(entry.get("add_note") or entry.get("open_note") or "").strip()
            if add_note and add_note not in target.open_notes:
                target.open_notes.append(add_note)
            for extra_n in (entry.get("open_notes") or []):
                clean_n = str(extra_n).strip()
                if clean_n and clean_n not in target.open_notes:
                    target.open_notes.append(clean_n)
            target.open_notes = target.open_notes[-8:]
            target.last_updated_at = local
            self.store.upsert_npc(target)

    # -------------------- Macro Life Horizon (Slow-Cycle Fate Axis) --------------------
    def load_macro_horizon(self) -> dict[str, Any]:
        raw = self.store.load_kv("macro_life_horizon")
        return dict(raw) if isinstance(raw, dict) else {}

    def _should_advance_macro_horizon(self, local: datetime, bio: dict[str, Any]) -> bool:
        horizon = self.load_macro_horizon()
        if not horizon:
            # Real runtime (or explicit Day-0 bootstrap): seed authentic ongoing life arcs &
            # undercurrents immediately at Hour 0 so she already lives inside her own story.
            if self._bootstrap_day0_horizon:
                return True
            recent = self.store.recent_world_events(limit=20)
            if len(recent) < 2:
                return False
            earliest = recent[0].occurred_at.astimezone(SHANGHAI_TZ)
            span_hours = (local - earliest).total_seconds() / 3600.0
            earliest_stage = str(compute_biographical_stage(earliest)["life_stage"])
            return span_hours >= 48.0 or earliest_stage != str(bio["life_stage"])
        if str(horizon.get("last_stage") or "") != str(bio["life_stage"]):
            return True
        last_at = to_shanghai(horizon.get("last_updated_at"))
        if last_at is None:
            return True
        return (local - last_at).total_seconds() >= 10.0 * 86400.0

    async def advance_macro_horizon(self, *, now: datetime, force: bool = False) -> dict[str, Any]:
        """Slow-cycle (every ~10-14d or stage change) macro life trajectory update (~¥0.01/month)."""
        local = to_shanghai(now) or self._clock.now()
        bio = compute_biographical_stage(local)
        existing = self.load_macro_horizon()
        if not force and not self._should_advance_macro_horizon(local, bio):
            return existing

        # Auto-archive overdue open causal boundaries so ancient unresolved arcs never jump back as active
        active_cutoff = self._open_causal_since(local)
        for old_arc in self.store.open_causal_events(limit=200):
            if old_arc.occurred_at.astimezone(SHANGHAI_TZ) < active_cutoff:
                self.store.resolve_world_event_boundary(old_arc.event_id)

        if self.llm is None:
            return existing

        recent_evs = self.store.recent_world_events(limit=8)
        open_arcs = self._active_open_causal_events(local, limit=4)
        ev_lines = "\n".join(
            f"- [{e.occurred_at.astimezone(SHANGHAI_TZ).strftime('%Y-%m-%d')}] {e.summary}"
            for e in recent_evs
        ) or "- 暂无近期事件"
        open_lines = "\n".join(
            f"- [{e.occurred_at.astimezone(SHANGHAI_TZ).strftime('%Y-%m-%d')}] {e.summary}（尚未落定：{e.unknown_boundary}）"
            for e in open_arcs
        ) or "- 暂无"
        prev_json = json.dumps(existing, ensure_ascii=False) if existing else "（首次梳理）"
        chronicle = self.store.load_kv("evolving_self_chronicle")
        chronicle_lines: list[str] = []
        if isinstance(chronicle, dict):
            for s in (chronicle.get("active_strivings") or [])[:3]:
                if str(s).strip():
                    chronicle_lines.append(f"- [个人奔头] {str(s).strip()[:84]}")
            for ch in (chronicle.get("post20_chapters") or [])[-3:]:
                if str(ch).strip():
                    chronicle_lines.append(f"- [走过的成长节点] {str(ch).strip()[:96]}")
        chronicle_block = (
            "\n\n【近期个人成长与心里挂着的奔头（保持内外人生主线一致）】\n"
            + "\n".join(chronicle_lines)
            if chronicle_lines
            else ""
        )

        user_prompt = (
            f"当前北京时间：{local.strftime('%Y-%m-%d %H:%M')}（{bio['season']}{bio['decade']}）\n"
            f"当前人生阶段：{bio['age']} 岁｜{bio['life_stage']}\n"
            f"此时段常规据点参考：{bio['typical_base']}\n\n"
            f"【上一次梳理的生活主线】\n{prev_json}"
            f"{chronicle_block}\n\n"
            f"【近期真实经历】\n{ev_lines}\n\n"
            f"【近期还没落定的事】\n{open_lines}\n\n"
            "请自然推进此刻的跨周/跨月人生主线与已落定节点，输出严格 JSON。"
        )
        try:
            payload, _ = await self.llm.complete_json(
                system_prompt=_MACRO_HORIZON_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                purpose="world_macro_horizon",
                temperature=0.5,
                max_tokens=700,
            )
        except Exception as exc:
            _LOG.warning("Macro life horizon step failed (fail-open): %s", exc)
            return existing

        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                return existing
        if not isinstance(payload, dict):
            return existing

        raw_arcs = payload.get("life_arcs")
        clean_arcs: list[dict[str, str]] = []
        if isinstance(raw_arcs, list):
            for item in raw_arcs[:3]:
                if isinstance(item, dict) and str(item.get("arc") or "").strip():
                    clean_arcs.append(
                        {
                            "arc": str(item.get("arc") or "").strip()[:48],
                            "stage": str(item.get("stage") or "").strip()[:140],
                            "next_inflection": str(item.get("next_inflection") or "").strip()[:120],
                        }
                    )
        raw_milestones = payload.get("settled_milestones")
        prev_milestones = list(existing.get("settled_milestones") or []) if isinstance(existing.get("settled_milestones"), list) else []
        milestones: list[str] = list(prev_milestones)
        if isinstance(raw_milestones, list):
            for m in raw_milestones:
                s = str(m or "").strip()[:100]
                if s and s not in milestones:
                    milestones.append(s)

        raw_unders = payload.get("undercurrents")
        clean_unders: list[str] = []
        if isinstance(raw_unders, list):
            for u in raw_unders[:3]:
                s = str(u or "").strip()[:80]
                if s and s not in clean_unders:
                    clean_unders.append(s)

        base_note_clean = str(payload.get("current_base_note") or bio["typical_base"]).strip()[:100]
        horizon_city = normalize_home_city(payload.get("home_city"))
        if horizon_city is None:
            if str(existing.get("last_stage") or "") == str(bio["life_stage"]):
                horizon_city = normalize_home_city(existing.get("home_city"))
            if horizon_city is None:
                horizon_city = normalize_home_city(bio.get("home_city")) or "shanghai"

        updated = {
            "last_updated_at": local.isoformat(),
            "last_stage": str(bio["life_stage"]),
            "home_city": horizon_city,
            "current_base_note": base_note_clean,
            "life_arcs": clean_arcs or list(existing.get("life_arcs") or []),
            "settled_milestones": milestones[-8:],
            "undercurrents": clean_unders,
        }
        self.store.save_kv("macro_life_horizon", updated, at=local)
        return updated

    async def tick(self, *, now: datetime) -> WorldEvent | None:
        """Advance independent world state by one tick.

        - Refreshes Shanghai weather (if `feeds` provided; uses client's TTL cache).
        - Advances circadian awake_hours & sleep/wake transitions cleanly
          (ZERO premature mid-sleep `"一夜安稳"` settlement).
        - Polls fresh external feeds when awake and due (sleep-gated when asleep).
        - Runs one Cold-Writer (temperature=0.7) World Step when `llm` is provided,
          awake, and >=45 min since last world event/step.
        """
        local = to_shanghai(now) or self._clock.now()
        self.last_semantic_takeaway = None
        self.last_resolved_lingering_indices = []
        self.last_resolved_lingering_map = {}
        self.last_resolved_cues = []
        self._last_prompted_lingering_map = {}
        embodied = self.load_embodied()
        meta = self._load_meta()
        prev_emb_updated_at = embodied.updated_at
        prev_step_at = to_shanghai(meta.get("last_world_step_at")) or embodied.updated_at
        prev_location = embodied.location
        prev_activity = embodied.current_activity
        elapsed_hours = (
            max(0.0, (local - prev_step_at).total_seconds() / 3600.0)
            if prev_step_at is not None
            else 0.0
        )

        # 1. Update live Shanghai weather (external physical reality)
        if self.feeds is not None:
            weather = await self.feeds.fetch_shanghai_weather()
            if weather:
                embodied.weather = weather

        # 2. Circadian state & sleep/wake transitions
        just_woke_up, slept_hours = self._update_circadian(embodied, meta, local)
        if just_woke_up:
            meta["last_woke_up_at"] = local.isoformat()
            meta["consecutive_dorm_ticks"] = 0
        elif embodied.asleep:
            meta["consecutive_dorm_ticks"] = 0

        # 3. Poll fresh passive feeds when due (sleep-gated -> [] immediately if asleep)
        if self.feeds is not None:
            if embodied.asleep:
                await self.feeds.poll_fresh_feeds(now=local, asleep=True)
            else:
                last_poll = to_shanghai(meta.get("last_feed_poll_at"))
                poll_interval = timedelta(seconds=float(self.config.feed_poll_interval_seconds))
                if last_poll is None or (local - last_poll) >= poll_interval:
                    fresh_items = await self.feeds.poll_fresh_feeds(now=local, asleep=False)
                    meta["last_feed_poll_at"] = local.isoformat()
                    if fresh_items:
                        self.set_passive_feed(fresh_items, at=local)

        # Save embodied snapshot before any LLM call (and return immediately if asleep)
        embodied.updated_at = local
        self.save_embodied(embodied)
        self._save_meta(meta, at=local)

        if embodied.asleep:
            # Never run awake world events or settle sleep while still asleep.
            return None

        # 4. Deterministic fallback mode when llm is None
        if self.llm is None:
            if just_woke_up:
                h_txt = f"约 {slept_hours:.1f} 小时" if slept_hours is not None else "一夜"
                feel = "精神还不错" if embodied.slept_well else "还有点没睡够"
                wake_ev = WorldEvent(
                    event_id=f"we:{local.strftime('%Y%m%d%H%M%S')}:{uuid.uuid4().hex[:6]}",
                    occurred_at=local,
                    causal_weight="ambient",
                    summary=f"早上醒来，睡了{h_txt}，{feel}，在宿舍慢慢洗漱收拾。",
                    unknown_boundary="",
                    involved_npcs=(),
                    shared_with_user=False,
                    irreversible=False,
                )
                self.add_event(wake_ev)
                meta["last_world_step_at"] = local.isoformat()
                self._save_meta(meta, at=local)
                return wake_ev
            return None

        # 5. Independent Cold-Writer World Step (when awake and enough time has elapsed)
        if not just_woke_up and not self._should_run_world_step(local, meta):
            return None

        # Slow-cycle macro horizon progression (every ~10-14d or on semester/vacation transition)
        bio_now = compute_biographical_stage(local)
        if self._should_advance_macro_horizon(local, bio_now):
            await self.advance_macro_horizon(now=local)

        today_str = local.date().isoformat()
        needs_daily_outfit = just_woke_up or (
            7 <= local.hour <= 20 and meta.get("last_outfit_date") != today_str
        )
        recent_textures = meta.get("recent_texture_domains")
        recent_texture_list = (
            [str(x) for x in recent_textures if str(x)]
            if isinstance(recent_textures, list)
            else []
        )
        # Only sample a sparse abstract angle on ~50% of open ticks (other ~50% stay pure blank canvas!)
        texture_seed: tuple[str, str] | None = None
        if not self.get_pending_intention() and not just_woke_up:
            texture_seed = _pick_ephemeral_texture_seed(
                local,
                recent_texture_list,
                probability=self._texture_seed_probability,
            )

        user_prompt = self._build_world_step_user_prompt(
            local,
            just_woke_up=just_woke_up,
            slept_hours=slept_hours,
            elapsed_hours=elapsed_hours,
            prev_location=prev_location,
            prev_activity=prev_activity,
            needs_daily_outfit=needs_daily_outfit,
            texture_seed=texture_seed,
        )
        try:
            payload, _telemetry = await self.llm.complete_json(
                system_prompt=_WORLD_AUTHOR_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                purpose="world_engine_step",
                temperature=0.7,
                max_tokens=900,
            )
        except Exception as exc:
            _LOG.warning("WorldEngine LLM step failed (fail-open): %s", exc)
            return None

        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                return None
        if not isinstance(payload, dict):
            return None

        # Reload fresh world_meta after the async LLM round-trip so concurrent QQ stalls /
        # self-intentions are never clobbered by stale pre-await state.
        meta = self._load_meta()

        # Apply embodied updates via single-point physical invariant validator
        emb_upd = payload.get("embodied_update") or payload.get("embodied")
        if isinstance(emb_upd, dict):
            self.apply_state_proposal(
                emb_upd,
                now=local,
                embodied=embodied,
                meta=meta,
                save=False,
                stale_reference_at=None if just_woke_up else prev_emb_updated_at,
            )

        # Reload latest core_affect from store so async world LLM round-trip NEVER clobbers
        # concurrent bookkeeper / solitary affect perturbations!
        latest_emb = self.load_embodied()
        embodied.core_affect_valence, embodied.core_affect_arousal = decay_core_affect(
            latest_emb.core_affect_valence,
            latest_emb.core_affect_arousal,
            updated_at=latest_emb.affect_updated_at or latest_emb.updated_at,
            now=local,
        )
        embodied.affect_updated_at = local

        # Equal-treatment autonomic perturbation from objective world events (Zillmann excitation transfer)
        parsed_aff = parse_affect_delta(payload.get("affect_delta"), max_valence=0.50, max_arousal=0.50)
        if parsed_aff is not None:
            dv, da = parsed_aff
            embodied.core_affect_valence = round(max(-1.0, min(1.0, embodied.core_affect_valence + dv)), 4)
            embodied.core_affect_arousal = round(max(0.0, min(1.0, embodied.core_affect_arousal + da)), 4)
            embodied.affect_updated_at = local

        embodied.updated_at = local
        self.save_embodied(embodied)

        resolved_cues: list[str] = []
        embed_fn = getattr(self.memory, "embed_text", None) if self.memory is not None else None

        # Apply dynamic NPC updates (zero >=3 occurrence gate!)
        if "npc_updates" in payload:
            raw_npc_upd = payload.get("npc_updates")
            self._apply_npc_updates(raw_npc_upd, local=local)
            upd_list = [raw_npc_upd] if isinstance(raw_npc_upd, dict) else (
                raw_npc_upd if isinstance(raw_npc_upd, list) else []
            )
            for entry in upd_list:
                if not isinstance(entry, dict):
                    continue
                r_note = str(entry.get("resolve_note") or "").strip()
                if not r_note:
                    continue
                resolved_cues.append(r_note)
                if embed_fn is not None:
                    npc_id = str(entry.get("npc_id") or "").strip()
                    npc_name = str(entry.get("name") or "").strip()
                    for npc in self.store.all_npcs():
                        if (npc_id and npc.npc_id == npc_id) or (npc_name and npc.name == npc_name):
                            kept_notes = await filter_unresolved_by_cues(
                                npc.open_notes, [r_note], embed_fn=embed_fn
                            )
                            if len(kept_notes) != len(npc.open_notes):
                                npc.open_notes = kept_notes
                                npc.last_updated_at = local
                                self.store.upsert_npc(npc)

        # Consume picked-up user world lead if any
        consumed_lead = payload.get("consumed_user_lead")
        if isinstance(consumed_lead, str) and consumed_lead.strip():
            clean_lead = consumed_lead.strip()
            self._consume_user_lead(clean_lead, at=local)
            if embed_fn is not None:
                leads_now = self.get_user_leads()
                kept_leads = await filter_unresolved_by_cues(leads_now, [clean_lead], embed_fn=embed_fn)
                if len(kept_leads) != len(leads_now):
                    self.store.save_kv("world_leads", kept_leads, at=local)
            resolved_cues.append(clean_lead)

        # Resolve fulfilled pending speech reconciliation checks & settled causal fate arcs
        resolved_checks = payload.get("resolved_pending_checks")
        if isinstance(resolved_checks, list):
            check_needles = [str(x).strip() for x in resolved_checks if str(x).strip()]
            self._resolve_pending_checks(check_needles, at=local)
            if embed_fn is not None and check_needles:
                checks_now = self.get_pending_world_checks()
                kept_checks = await filter_unresolved_by_cues(checks_now, check_needles, embed_fn=embed_fn)
                if len(kept_checks) != len(checks_now):
                    self.store.save_kv("pending_world_checks", kept_checks, at=local)
            resolved_cues.extend(check_needles)
        # Auto-expire stale pending_world_checks after 3 untouched world ticks to prevent black-hole loops
        remaining_checks = self.get_pending_world_checks()
        if remaining_checks:
            ticks_seen = int(meta.get("pending_check_ticks") or 0) + 1
            if ticks_seen >= 3:
                self.store.save_kv("pending_world_checks", remaining_checks[1:], at=local)
                meta["pending_check_ticks"] = 0
            else:
                meta["pending_check_ticks"] = ticks_seen
        else:
            meta["pending_check_ticks"] = 0

        resolved_ev_ids = payload.get("resolved_event_ids")
        if isinstance(resolved_ev_ids, list):
            open_summary_by_id = {
                ev.event_id: ev.summary for ev in self.store.open_causal_events(limit=50)
            }
            for eid in resolved_ev_ids:
                clean_eid = str(eid or "").strip()
                if clean_eid:
                    if clean_eid in open_summary_by_id:
                        resolved_cues.append(open_summary_by_id[clean_eid])
                    self.store.resolve_world_event_boundary(clean_eid)

        raw_prosp_cues = payload.get("resolved_prospective_cues")
        if isinstance(raw_prosp_cues, list):
            resolved_cues.extend(str(x).strip() for x in raw_prosp_cues if str(x).strip())

        if resolved_cues:
            self.last_resolved_cues = list(dict.fromkeys(resolved_cues))
            if self.memory is not None and hasattr(self.memory, "complete_matching_prospective"):
                cue_embs: dict[str, list[float] | None] = {}
                if embed_fn is not None:
                    for c_txt in self.last_resolved_cues:
                        try:
                            cue_embs[c_txt] = await embed_fn(c_txt)
                        except Exception:
                            cue_embs[c_txt] = None
                try:
                    self.memory.complete_matching_prospective(
                        self.last_resolved_cues, now=local, cue_embeddings=cue_embs
                    )
                except TypeError:
                    self.memory.complete_matching_prospective(self.last_resolved_cues, now=local)

        raw_res_lingering = payload.get("resolved_lingering_indices")
        if isinstance(raw_res_lingering, list):
            parsed_idx: list[int] = []
            seen_idx: set[int] = set()
            for item in raw_res_lingering:
                idx_val: int | None = None
                if isinstance(item, int) and not isinstance(item, bool):
                    idx_val = item
                elif isinstance(item, str):
                    m = re.fullmatch(r"\[?\s*[Ll]?(\d+)\s*\]?", item.strip())
                    if m:
                        idx_val = int(m.group(1))
                if (
                    idx_val is not None
                    and idx_val >= 0
                    and idx_val in self._last_prompted_lingering_map
                    and idx_val not in seen_idx
                ):
                    seen_idx.add(idx_val)
                    parsed_idx.append(idx_val)
            self.last_resolved_lingering_indices = parsed_idx
            self.last_resolved_lingering_map = {
                idx: self._last_prompted_lingering_map[idx] for idx in parsed_idx
            }

        # Single-direction living slang intake from external feeds ONLY (never self-echo!)
        raw_slang = payload.get("fresh_slang")
        if isinstance(raw_slang, dict) and str(raw_slang.get("term") or "").strip():
            record_living_lexicon_entry(
                self.store,
                term=str(raw_slang.get("term") or "").strip(),
                vibe=str(raw_slang.get("vibe") or "").strip(),
                source="feed",
                now=local,
            )

        # Silent TTT semantic takeaway distilled directly from world observation/culture (0 extra LLM calls!)
        raw_takeaway = payload.get("semantic_takeaway")
        if isinstance(raw_takeaway, dict) and str(raw_takeaway.get("takeaway") or "").strip():
            self.last_semantic_takeaway = {
                "takeaway": str(raw_takeaway.get("takeaway") or "").strip()[:120],
                "origin_hint": str(raw_takeaway.get("origin_hint") or "").strip()[:40],
                "replaces": str(raw_takeaway.get("replaces") or "").strip()[:40],
            }

        # Commit optional WorldEvent using general causal-weight resolution
        committed_event: WorldEvent | None = None
        ev_raw = payload.get("event")
        if isinstance(ev_raw, dict):
            summary = str(ev_raw.get("summary") or "").strip()
            if summary:
                # Hard invariant: never commit premature completed-sleep narration while asleep!
                if embodied.asleep and _contains_premature_sleep_settlement(summary):
                    _LOG.info("Blocked premature mid-sleep settlement narration while asleep.")
                else:
                    raw_weight = str(ev_raw.get("causal_weight") or "ambient").strip().lower()
                    weight = "causal" if raw_weight == "causal" else "ambient"
                    unknown_boundary = str(ev_raw.get("unknown_boundary") or "").strip()
                    npcs_raw = ev_raw.get("involved_npcs")
                    involved = (
                        tuple(str(x).strip() for x in npcs_raw if str(x).strip())
                        if isinstance(npcs_raw, list)
                        else ()
                    )
                    committed_event = WorldEvent(
                        event_id=f"we:{local.strftime('%Y%m%d%H%M%S')}:{uuid.uuid4().hex[:6]}",
                        occurred_at=local,
                        causal_weight=weight,
                        summary=summary,
                        unknown_boundary=unknown_boundary,
                        involved_npcs=involved,
                        shared_with_user=False,
                        irreversible=bool(ev_raw.get("irreversible", False)),
                    )
                    self.add_event(committed_event)

        # Reload fresh world_meta again after any async BGE awaits before updating personal threads!
        live_meta = self._load_meta()
        live_meta["pending_check_ticks"] = int(meta.get("pending_check_ticks") or 0)
        for k in ("sleep_started_at", "last_woke_up_at", "last_sleep_window"):
            if k in meta:
                live_meta[k] = meta[k]
            else:
                live_meta.pop(k, None)
        meta = live_meta

        # Personal life threads (bidirectional top-down progress + bottom-up distress/low-energy stalling)
        touched_threads: set[str] = set()
        if "personal_thread_updates" in payload:
            touched_threads = self.apply_personal_thread_updates(
                payload.get("personal_thread_updates"),
                local=local,
                meta=meta,
            )
        nb_live = self.store.load_notebook()
        has_distress_tide = any(
            d in ACUTE_TENSION_AFFECT_DIMS
            for d in infer_active_affect_dims(nb_live.current_mood, nb_live.dominant_tide)
        )
        if (
            not embodied.asleep
            and (
                embodied.energy_level < 0.35
                or embodied.core_affect_valence <= -0.25
                or has_distress_tide
            )
        ):
            self.stall_active_personal_threads(
                now=local,
                reason="精力偏低或心里压着事，先放一边",
                exclude_ids=touched_threads,
                meta=meta,
            )

        # Record consumed daily outfit date & non-repeating texture domain history
        if needs_daily_outfit:
            meta["last_outfit_date"] = today_str
        if texture_seed is not None:
            recent_texture_list.append(texture_seed[0])
            meta["recent_texture_domains"] = recent_texture_list[-8:]

        # Clear consumed self-intention once reality has acted on it
        if self.get_pending_intention():
            self.store.save_kv("pending_life_intention", "", at=local)

        if not embodied.asleep and embodied.location_kind == "residence":
            meta["consecutive_dorm_ticks"] = int(meta.get("consecutive_dorm_ticks") or 0) + 1
        else:
            meta["consecutive_dorm_ticks"] = 0
        meta["last_world_step_at"] = local.isoformat()
        self._save_meta(meta, at=local)
        return committed_event

    # -------------------- Lossless Present-World Renderer --------------------
    def render_present_world(
        self,
        now: datetime,
        *,
        compact_inbound: bool = False,
        query_hint: str = "",
        phasic_jolt: bool = False,
    ) -> str:
        """Render pure CST objective world reality for Mind Core.

        When `compact_inbound=True`, trims untouched default NPC bios and unread passive-feed
        walls (already anchored in static 20y atlas / proactive wakeups) so active inbound turns
        stay focused and cut ~40-50% of uncached volatile tail tokens without memory loss.
        """
        local = to_shanghai(now) or self._clock.now()
        hhmm = local.strftime("%Y-%m-%d %H:%M")
        wday = _WEEKDAYS_ZH[local.weekday()]
        daypart = _daypart_zh(local.hour)

        e = self.load_embodied()
        phys = self.live_physiology_snapshot(local)
        stale_min = (
            max(0.0, (local - e.updated_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0)
            if e.updated_at is not None
            else 0.0
        )
        is_late_night_meal_mismatch = (
            (not e.asleep)
            and (local.hour >= 22 or local.hour < 6)
            and e.location_kind == "dining"
        )
        is_stale_scene = (
            (not e.asleep)
            and (
                (e.updated_at is not None and stale_min >= 75.0)
                or is_late_night_meal_mismatch
            )
        )
        live_awake_hours = float(phys["awake_hours"])
        somatic_note = describe_raw_somatic_substrate(
            energy_level=float(phys["energy_level"]),
            core_affect_valence=float(phys["core_affect_valence"]),
            core_affect_arousal=float(phys["core_affect_arousal"]),
            phasic_jolt=phasic_jolt,
            asleep=bool(e.asleep),
        )

        if e.asleep:
            status_clause = "睡眠中（尚未醒来）"
        else:
            status_clause = f"清醒，已醒约 {_format_awake_hours(live_awake_hours)} 小时"

        bio = compute_biographical_stage(local)
        # Atomic staleness quarantine: when an awake embodied snapshot is >=75m old, suppress ALL five
        # transient scene fields (location, current_activity, co_presence, physical_feel, physical_friction)
        # together so no model ever acts out a 2-hour-old canteen crowd or library desk as happening right now.
        _DEFAULT_APPEARANCE_STRS = {
            "",
            "穿干净舒服的日常卫衣",
            "穿干净舒服的日常卫衣，自然黑色中长发松松披着或扎低马尾",
        }
        def _query_probes_text(text: str) -> bool:
            q = (query_hint or "").strip()
            t = (text or "").strip()
            if len(q) < 2 or len(t) < 2:
                return False
            q_cbi = _prehistory_content_bigrams(q)
            t_cbi = _prehistory_content_bigrams(t)
            if not q_cbi or not t_cbi:
                return False
            min_hits = 1 if len(q_cbi) <= 3 else 2
            return len(q_cbi & t_cbi) >= min_hits

        def _query_probes_embodied() -> bool:
            q = (query_hint or "").strip()
            if len(q) < 2:
                return False
            if any(tok in q for tok in _EMBODIED_PROBE_CUES):
                return True
            cp_text = (e.co_presence or "").strip()
            if cp_text and any(k in q for k in ("语音", "打电话", "连麦")):
                return True
            if cp_text and any(
                alias in q and ((_CORE_NPC_NAME_BY_ID.get(tid) or "") in cp_text or alias in cp_text)
                for alias, tid in _NPC_RELATION_ALIASES.items()
            ):
                return True
            return any(
                _query_probes_text(fld)
                for fld in (
                    e.location,
                    e.appearance,
                    e.current_activity,
                    e.weather,
                    e.physical_friction,
                    e.co_presence,
                )
            )

        raw_scene_anchor = self.store.load_kv("embodied_scene_anchor")
        norm_loc_cur = (e.location or "").strip()
        norm_app_cur = (e.appearance or "").strip()
        norm_cp_cur = (e.co_presence or "").strip()
        if (
            isinstance(raw_scene_anchor, dict)
            and str(raw_scene_anchor.get("location") or "").strip() == norm_loc_cur
            and str(raw_scene_anchor.get("appearance") or "").strip() == norm_app_cur
            and str(raw_scene_anchor.get("co_presence") or "").strip() == norm_cp_cur
        ):
            scene_changed_at = (
                to_shanghai(raw_scene_anchor.get("changed_at"))
                or to_shanghai(e.updated_at)
                or local
            )
        else:
            scene_changed_at = to_shanghai(e.updated_at) or local
        scene_dwell_min = max(0.0, (local - scene_changed_at).total_seconds() / 60.0)

        recent_self_turns: list[tuple[str, set[str], set[str]]] = []
        settled_self_turns = 0
        visible_self_all_clean: list[str] = []
        visible_self_all_cbi: set[str] = set()
        if compact_inbound and (
            hasattr(self.store, "recent_messages") or hasattr(self.store, "messages_from_id")
        ):
            visible_msgs = select_visible_chat_messages(
                self.store,
                now_cst=local,
                is_inbound=True,
                allow_unanchored_self=True,
            )
            cur_turn_at: datetime | None = None
            cur_parts: list[str] = []
            cur_stop_bi: set[str] = set()
            cur_cbi: set[str] = set()
            for m in visible_msgs:
                if getattr(m, "speaker", "") != "self":
                    continue
                raw_txt = str(getattr(m, "text", "") or "").strip()
                if not raw_txt:
                    continue
                clean_txt = strip_prompt_line_tags(raw_txt)
                m_chars = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", raw_txt)
                if len(m_chars) < 2:
                    continue
                m_stop_bi = {
                    m_chars[i : i + 2]
                    for i in range(len(m_chars) - 1)
                    if m_chars[i : i + 2] not in _AMBIENT_STOP_BI
                }
                m_cbi = _prehistory_content_bigrams(clean_txt)
                if not m_stop_bi and not m_cbi:
                    continue
                if clean_txt:
                    visible_self_all_clean.append(clean_txt)
                visible_self_all_cbi.update(m_cbi)
                m_at = to_shanghai(getattr(m, "at", None))
                if (
                    cur_turn_at is not None
                    and m_at is not None
                    and abs((m_at - cur_turn_at).total_seconds()) <= 120
                ):
                    if clean_txt:
                        cur_parts.append(clean_txt)
                    cur_stop_bi.update(m_stop_bi)
                    cur_cbi.update(m_cbi)
                else:
                    if cur_stop_bi or cur_cbi:
                        recent_self_turns.append((" ".join(cur_parts), cur_stop_bi, cur_cbi))
                        if cur_turn_at is not None and cur_turn_at >= scene_changed_at:
                            settled_self_turns += 1
                    cur_turn_at = m_at
                    cur_parts = [clean_txt] if clean_txt else []
                    cur_stop_bi = set(m_stop_bi)
                    cur_cbi = set(m_cbi)
            if cur_stop_bi or cur_cbi:
                recent_self_turns.append((" ".join(cur_parts), cur_stop_bi, cur_cbi))
                if cur_turn_at is not None and cur_turn_at >= scene_changed_at:
                    settled_self_turns += 1

        def _embodied_field_voiced(field_text: str) -> bool:
            if not compact_inbound or not recent_self_turns:
                return False
            clean = strip_prompt_line_tags(field_text)
            if len(clean) < 4 or _query_probes_text(clean):
                return False
            cand_bi = _prehistory_content_bigrams(clean)
            if len(cand_bi) < 2:
                return False
            min_sh = min(6, max(2, (len(cand_bi) * 2) // 3))
            return asymmetric_content_covered(
                clean,
                visible_self_all_cbi,
                visible_self_all_clean,
                min_shared=min_sh,
            )

        is_default_appearance = (e.appearance or "").strip() in _DEFAULT_APPEARANCE_STRS
        appearance_voiced = (not is_default_appearance) and _embodied_field_voiced(e.appearance)
        compact_omit_appearance = compact_inbound and (is_default_appearance or appearance_voiced)
        somatic_suffix = f"；{somatic_note}" if somatic_note else ""
        weather_display = _render_sensory_weather(e.weather) if compact_inbound else e.weather

        is_settled_scene = (scene_dwell_min >= 45.0) or (settled_self_turns >= 2)
        has_unvoiced_friction = bool((e.physical_friction or "").strip()) and not _embodied_field_voiced(
            e.physical_friction
        )
        feel_str = (e.physical_feel or "").strip()
        has_notable_feel = (
            bool(feel_str)
            and (feel_str not in _NEUTRAL_FEEL_STRS)
            and not _embodied_field_voiced(feel_str)
        )
        sensory_adapted = bool(
            compact_inbound
            and not e.asleep
            and not is_stale_scene
            and is_settled_scene
            and not somatic_note
            and not has_notable_feel
            and not has_unvoiced_friction
            and not _query_probes_embodied()
        )

        # Test/deterministic check: check existing `test_render_present_world_cst_and_calendar_cues`
        # expects "2026-04-12 14:15 (周日·下午，北京时间)" exact substring — keep exact format!
        if sensory_adapted:
            loc_head = (e.location or "").strip() or "宿舍"
            act_head = (e.current_activity or "").strip() or "待着"
            coord_tail = f"{act_head}｜{weather_display}" if weather_display else act_head
            lines = [
                f"当前时间：{hhmm} ({wday}·{daypart}，北京时间)｜阶段：{bio['age']}岁·{bio['season']}{bio['decade']}（{bio['life_stage']}）",
                f"此刻坐标：{loc_head}（{coord_tail}）",
            ]
        else:
            if is_stale_scene and e.updated_at is not None:
                prev_hm = e.updated_at.astimezone(SHANGHAI_TZ).strftime("%H:%M")
                h_ago = round(stale_min / 60.0, 1)
                h_str = str(int(h_ago)) if h_ago.is_integer() else f"{h_ago:.1f}"
                loc_act_line = (
                    f"上一次地点与活动快照（记录于 {prev_hm}，距此刻已过去约 {h_str} 小时，"
                    f"那段活动早已自然结束、人早已离开当时场所；此刻暂无新快照，"
                    f"请按此刻 {local.strftime('%H:%M')}（{wday}·{daypart}）的真实大学日常自然衔接，切勿把几小时前的旧地点说成正在发生）"
                )
                env_line = weather_display
                if compact_omit_appearance:
                    appearance_row = (
                        f"此刻状态：{status_clause}{somatic_suffix}"
                        if somatic_suffix
                        else f"此刻状态：{status_clause}"
                    )
                else:
                    appearance_row = f"外观与体感：{e.appearance}{somatic_suffix}（{status_clause}）"
            else:
                act_voiced = bool((e.current_activity or "").strip()) and _embodied_field_voiced(
                    e.current_activity
                )
                act_suffix = "（刚才聊过，现场未变）" if act_voiced else ""
                loc_str = (e.location or "").strip()
                loc_act_line = (
                    f"地点与活动：{loc_str}｜{e.current_activity}{act_suffix}"
                    if loc_str
                    else f"此刻活动：{e.current_activity}{act_suffix}"
                )
                env_line = f"{weather_display}；{e.co_presence}" if e.co_presence else weather_display
                feel_text = feel_str
                if somatic_note and somatic_note not in feel_text:
                    if feel_text in {"", "精力正常", "状态自然"}:
                        feel_text = somatic_note
                    else:
                        feel_text = f"{feel_text}；{somatic_note}"
                if compact_omit_appearance:
                    appearance_row = f"此刻体感：{feel_text}（{status_clause}）"
                else:
                    appearance_row = f"外观与体感：{e.appearance}；{feel_text}（{status_clause}）"

            lines = [
                f"当前时间：{hhmm} ({wday}·{daypart}，北京时间)",
                f"当前人生阶段：{bio['age']} 岁｜{bio['season']}{bio['decade']}｜{bio['life_stage']}",
                loc_act_line,
                f"天气与身边环境：{env_line}",
                appearance_row,
            ]
            if e.physical_friction and not is_stale_scene:
                fric_suffix = (
                    "（刚才聊过，现场未变）" if _embodied_field_voiced(e.physical_friction) else ""
                )
                lines.append(f"当下现实限制：{e.physical_friction}{fric_suffix}")

        cues = self.special_date_cues(local)
        if cues:
            lines.append("\n日历与时间节点：")
            for cue in cues:
                lines.append(f"- {cue}")

        active_threads = self.get_active_personal_threads()
        if active_threads:
            lines.append("\n手头近几天在推进或暂搁的小事：")
            for th in active_threads:
                st_lbl = "暂搁" if th["state"] == "stalled" else "推进中"
                prog = f"｜{th['progress']}" if th["progress"] else ""
                lines.append(f"- {th['title']}（{st_lbl}{prog}）")

        cp = self.config.counterpart_name
        # Weight-split query: keep 48h `causal` events immune to ambient flooding while bounding today's ambient to 2.
        since_48h = local - timedelta(hours=48)
        if hasattr(self.store, "recent_world_events_by_weight"):
            causal_pool = list(
                self.store.recent_world_events_by_weight(
                    causal_weight="causal", since=since_48h, limit=8
                )
            )
            ambient_pool = list(
                self.store.recent_world_events_by_weight(
                    causal_weight="ambient", since=since_48h, limit=8
                )
            )
        else:
            raw_evs = [
                ev
                for ev in self.store.recent_world_events(limit=16)
                if ev.occurred_at.astimezone(SHANGHAI_TZ) >= since_48h
                or str(ev.event_id or "").startswith("we:ix:")
            ]
            causal_pool = [
                ev
                for ev in raw_evs
                if ev.causal_weight == "causal" or str(ev.event_id or "").startswith("we:ix:")
            ]
            ambient_pool = [
                ev
                for ev in raw_evs
                if ev.causal_weight != "causal" and not str(ev.event_id or "").startswith("we:ix:")
            ]

        # Collect latest <=18h solitary impression/thought keyed by event_id so each digested WorldEvent
        # carries its subjective 1st-person trace inline (single landing spot, zero duplicate section).
        latest_sol_by_event: dict[str, str] = {}
        sol_refs = self.store.load_kv("solitary_reflections")
        if isinstance(sol_refs, list):
            for item in sol_refs:
                if not isinstance(item, dict):
                    continue
                eid = str(item.get("event_id") or "").strip()
                if not eid:
                    continue
                at_dt = to_shanghai(item.get("at"))
                if at_dt is None:
                    continue
                age_s = (local - at_dt).total_seconds()
                if age_s < 0.0 or age_s > 18.0 * 3600.0:
                    continue
                raw_note = str(item.get("impression") or "").strip() or str(item.get("thought") or "").strip()
                if not raw_note:
                    continue
                latest_sol_by_event[eid] = _soft_hazy_clip(raw_note, max_chars=75)

        def _ambient_already_voiced(ev_obj: WorldEvent) -> bool:
            if not recent_self_turns:
                return False
            raw_sum = str(ev_obj.summary or "")
            s_chars = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", raw_sum)
            if len(s_chars) < 6:
                return False
            ev_bi = {
                s_chars[i : i + 2]
                for i in range(len(s_chars) - 1)
                if s_chars[i : i + 2] not in _AMBIENT_STOP_BI
            }
            if not ev_bi:
                return False
            clauses = [
                re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", part)
                for part in re.split(r"[。！？；，,、—\-]+", raw_sum)
            ]
            clause_bis = [
                {
                    c[i : i + 2]
                    for i in range(len(c) - 1)
                    if c[i : i + 2] not in _AMBIENT_STOP_BI
                }
                for c in clauses
                if len(c) >= 6
            ]
            for _turn_clean, turn_stop_bi, _turn_cbi in recent_self_turns:
                shared = len(ev_bi & turn_stop_bi)
                if shared >= 6:
                    return True
                if shared >= 5 and (shared / len(ev_bi)) >= 0.40:
                    return True
                for c_bi in clause_bis:
                    if not c_bi:
                        continue
                    c_shared = len(c_bi & turn_stop_bi)
                    if c_shared >= 4 and (c_shared / len(c_bi)) >= 0.45:
                        return True
            return False

        def _causal_already_voiced_and_settled(ev_obj: WorldEvent) -> bool:
            if not compact_inbound or not recent_self_turns:
                return False
            if ev_obj.causal_weight != "causal" or str(ev_obj.event_id or "").startswith("we:ix:"):
                return False
            # IRON REDLINE: NEVER suppress unresolved causal events (non-empty `unknown_boundary`)
            # or events not yet shared & thoroughly covered in the visible chat window!
            if (ev_obj.unknown_boundary or "").strip() or not ev_obj.shared_with_user:
                return False
            if _query_probes_text(f"{ev_obj.summary} {ev_obj.unknown_boundary}"):
                return False
            if any(
                asymmetric_content_covered(ev_obj.summary, turn_cbi, (turn_clean,))
                for turn_clean, _turn_stop_bi, turn_cbi in recent_self_turns
            ):
                return True
            return bool(visible_self_all_cbi) and asymmetric_content_covered(
                ev_obj.summary,
                visible_self_all_cbi,
                visible_self_all_clean,
            )

        ambient_bg_events: list[WorldEvent] = []
        probed_or_ix_ambient: list[WorldEvent] = []
        if compact_inbound:
            # Single-point projection aligned with visible chat window (post-sleep_reset &
            # `native_history_anchor_id`, ZERO fixed 30m cutoff): suppress already-voiced routine
            # ambient traces (and settled shared causal arcs thoroughly covered in visible chat),
            # while ALWAYS surfacing anything probed by `query_hint` and NEVER hiding open causal arcs!
            for ev in ambient_pool:
                is_ix = str(ev.event_id or "").startswith("we:ix:")
                if is_ix or _query_probes_text(f"{ev.summary} {ev.unknown_boundary}"):
                    probed_or_ix_ambient.append(ev)
                elif (
                    ev.occurred_at.astimezone(SHANGHAI_TZ).date() == local.date()
                    and not _ambient_already_voiced(ev)
                ):
                    ambient_bg_events.append(ev)
            ambient_bg_events = ambient_bg_events[-2:]
        else:
            today_ambient = [
                ev
                for ev in ambient_pool
                if ev.occurred_at.astimezone(SHANGHAI_TZ).date() == local.date()
                or str(ev.event_id or "").startswith("we:ix:")
            ][-2:]
            probed_or_ix_ambient = today_ambient

        active_causal_pool = [
            ev for ev in causal_pool if not _causal_already_voiced_and_settled(ev)
        ]
        today_event_ids = {
            ev.event_id
            for ev in [*causal_pool, *probed_or_ix_ambient, *ambient_bg_events]
            if ev.occurred_at.astimezone(SHANGHAI_TZ).date() == local.date()
        }
        older_open_arcs = [
            arc
            for arc in _select_active_open_arcs(
                self._active_open_causal_events(local, limit=10),
                now=local,
                limit=1 if compact_inbound else 3,
                max_age_days=5.0,
            )
            if arc.event_id not in today_event_ids
        ]
        rendered_arc_ids = {arc.event_id for arc in older_open_arcs}
        events = sorted(
            [
                *[ev for ev in active_causal_pool if ev.event_id not in rendered_arc_ids],
                *[ev for ev in probed_or_ix_ambient if ev.event_id not in rendered_arc_ids],
            ],
            key=lambda ev: ev.occurred_at,
        )[-6:]
        if older_open_arcs:
            lines.append("\n前几天尚未尘埃落定的事（仍在心上）：")
            for arc in older_open_arcs:
                st = arc.occurred_at.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
                arc_tag = "【已聊过】" if arc.shared_with_user else f"【私下发生·尚未向{cp}提过】"
                lines.append(f"- [{st}]{arc_tag} {arc.summary}")
                if (arc.unknown_boundary or "").strip():
                    lines.append(f"  （客观未知边界：{arc.unknown_boundary}）")
                arc_sol = latest_sol_by_event.get(str(arc.event_id or "").strip())
                if arc_sol:
                    lines.append(f"  （当时心里记着：{arc_sol}）")
        if events:
            has_prior_day = any(
                ev.occurred_at.astimezone(SHANGHAI_TZ).date() < local.date()
                for ev in events
            )
            all_past_hour = all(
                max(0.0, (local - ev.occurred_at.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0) >= 60.0
                for ev in events
            )
            if has_prior_day:
                lines.append("\n近期真实发生的事：")
            elif is_stale_scene or all_past_hour:
                lines.append("\n今天早些时候的事（已结束）：")
            else:
                lines.append("\n今天与近期真实发生的事：")
            for ev in events:
                ev_cst = ev.occurred_at.astimezone(SHANGHAI_TZ)
                ev_age_m = max(0.0, (local - ev_cst).total_seconds() / 60.0)
                if ev_age_m >= 60.0:
                    ev_h = round(ev_age_m / 60.0, 1)
                    ev_h_s = str(int(ev_h)) if ev_h.is_integer() else f"{ev_h:.1f}"
                    st = f"{ev_cst.strftime('%m-%d %H:%M')} · 约{ev_h_s}小时前"
                else:
                    st = ev_cst.strftime("%m-%d %H:%M")
                is_ix = str(ev.event_id or "").startswith("we:ix:")
                if is_ix:
                    tag = "【刚刚收到】"
                elif ev.shared_with_user:
                    tag = "【已聊过】"
                else:
                    tag = f"【私下发生·尚未向{cp}提过】"
                ev_sum = (
                    ev.summary
                    if (ev.causal_weight == "causal" or is_ix or not compact_inbound)
                    else _soft_hazy_clip(ev.summary, max_chars=140)
                )
                lines.append(f"- [{st}]{tag} {ev_sum}")
                if (ev.unknown_boundary or "").strip():
                    lines.append(f"  （客观未知边界：{ev.unknown_boundary}）")
                ev_sol = latest_sol_by_event.get(str(ev.event_id or "").strip())
                if ev_sol:
                    lines.append(f"  （当时心里记着：{ev_sol}）")

        if ambient_bg_events:
            bg_snippets: list[str] = []
            for bg_ev in ambient_bg_events:
                bg_hm = bg_ev.occurred_at.astimezone(SHANGHAI_TZ).strftime("%H:%M")
                bg_txt = bg_ev.summary.strip()
                if len(bg_txt) > 72:
                    bg_txt = bg_txt[:71] + "…"
                bg_sol = latest_sol_by_event.get(str(bg_ev.event_id or "").strip())
                if bg_sol:
                    bg_snippets.append(f"{bg_hm} {bg_txt}（心里记着：{bg_sol}）")
                else:
                    bg_snippets.append(f"{bg_hm} {bg_txt}")
            lines.append("\n今日日常足迹：" + "；".join(bg_snippets))

        npcs = self.store.all_npcs()
        if npcs:
            if compact_inbound:
                default_npc_states = {row[0]: row[3] for row in _CORE_NPCS}
                q_str = str(query_hint or "")
                scene_blob = " ".join(
                    [
                        "" if is_stale_scene else str(e.co_presence or ""),
                        "" if is_stale_scene else str(e.current_activity or ""),
                    ]
                )

                def _npc_hit(npc_obj: Any, blob: str) -> bool:
                    return bool(npc_obj.name and npc_obj.name in blob) or any(
                        alias in blob and target_id == npc_obj.npc_id
                        for alias, target_id in _NPC_RELATION_ALIASES.items()
                    )

                active_npcs = []
                for npc in npcs:
                    if _npc_hit(npc, q_str):
                        active_npcs.append(npc)
                    elif _npc_hit(npc, scene_blob):
                        # Only expand background co-present NPC bio on compact_inbound when they have
                        # active open_notes or an evolved recent_state (skip untouched static bios!).
                        has_updates = (
                            npc.npc_id not in default_npc_states
                            or bool(npc.open_notes)
                            or (npc.recent_state or "").strip() != default_npc_states[npc.npc_id]
                        )
                        if has_updates:
                            active_npcs.append(npc)
            else:
                active_npcs = list(npcs)
            if active_npcs:
                lines.append(f"\n身边熟悉的人（除非聊过否则{cp}并不认识）：")
                for npc in active_npcs:
                    extra = (
                        f"；近期挂念：{' / '.join(npc.open_notes[-3:])}"
                        if npc.open_notes
                        else ""
                    )
                    lines.append(f"- {npc.name}（{npc.relation}）：{npc.recent_state}{extra}")

        passive_feed = self.get_passive_feed()
        if passive_feed:
            qh = str(query_hint or "")
            feed_relevant = (not compact_inbound) or any(
                k in qh
                for k in ("B站", "b站", "视频", "书", "新闻", "热搜", "刷到", "无聊", "干嘛", "看啥", "推荐", "电影")
            )
            if feed_relevant:
                if compact_inbound:
                    shown = _select_prompt_feed_items(passive_feed, limit=1)
                    max_c = 52
                else:
                    shown = _select_prompt_feed_items(passive_feed, limit=5)
                    max_c = 84
                lines.append(f"\n手机后台随手滑到过的内容（{len(shown)}/{len(passive_feed)} 条，仅作非强制背景见闻）：")
                for item in shown:
                    lines.append(f"- {_compact_feed_item_for_prompt(item, max_chars=max_c)}")

        leads = self.get_user_leads()
        if leads:
            lines.append("\n之前聊天里对方提过/安利过的线索：")
            for ld in leads[-5:]:
                lines.append(f"- {ld}")

        return "\n".join(lines)


__all__ = [
    "WorldEngine",
    "compute_borbely_energy",
    "decay_core_affect",
    "effective_activity_absorption",
    "describe_raw_somatic_substrate",
]
