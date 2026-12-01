#!/usr/bin/env python3
"""Time-Compressed Longitudinal Sandbox for Mind v3 (Default 7 Days).

Integrates embodied sleep/absorption/affect physics (`embodied_72h_adversarial_sim.py`)
with cross-day/cross-week memory consolidation (`exp_long_horizon_3months.py`) inside a
single persistent isolated SQLite DB via `MindV3Runtime`.

Outputs under `data/eval/longitudinal/<label>/`:
  - `day_XX.md` & `day_XX.json`: daily transcript + notebook, memory, and world-event snapshots
  - `dialogue_only.md`: unedited raw QQ dialogue across all days (for blind audit & tripwires)
  - `full_trace.md`: full `<想>`, `<说>`, physics, world ticks, solitary reflections, and X-ray
  - `cost.json` & `summary.json`: budget tracking and multi-day evolution summary
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import random
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from companion_daemon.mind_v3.memory_river import anchor_relative_dates  # noqa: E402
from companion_daemon.mind_v3.models import EmbodiedTransitionProposal  # noqa: E402
from scripts.eval._common import (  # noqa: E402
    LONGITUDINAL_DIR,
    SHANGHAI_TZ,
    BudgetExceededError,
    BudgetTracker,
    EvalSimClock,
    aggregate_usage,
    count_not_a_but_b,
    create_eval_runtime,
    fast_channel_sleep,
    fetch_store_usage_rows,
    format_dialogue_turn,
    format_trace_turn,
    load_dotenv_readonly,
    thought_similarity,
    xray_prompt,
)


@dataclass(frozen=True, slots=True)
class DayBeat:
    hour: int
    minute: int
    label: str
    messages: tuple[str, ...]
    llm_intent: str = ""
    sleep_defer_at: tuple[int, int] | None = None
    high_absorption: bool = False
    energy_override: float | None = None


def _day_schedule(day_num: int) -> dict[str, Any]:
    """Deterministic multi-day behavioral schedule (non-sycophant, varied human rhythm)."""
    # Cycle cleanly across 7 core archetypes so 7-day, 14-day, or longer runs stay rich and varied.
    idx = (day_num - 1) % 7
    if idx == 0:
        # Day 1: unexplained diffuse residue + late night banter + E=0.12 wind-down
        return {
            "theme": "日常初探与深夜闲聊",
            "world_tick_hm": (20, 30),
            "beats": (
                DayBeat(11, 40, "午间随口打招呼", ("刚下课去吃饭，你今天课多吗",)),
                DayBeat(
                    16,
                    15,
                    "下午琐事吐槽",
                    ("食堂今天排长队差点没赶上下午课，困死我了",),
                    "顺口回一句午后犯困或吐槽食堂的话（<=18字，不夸她）。",
                ),
                DayBeat(
                    22,
                    35,
                    "深夜欠揍催消息",
                    ("你今天怎么半天不冒泡，回消息跟老年人一样慢",),
                    energy_override=0.24,
                ),
                DayBeat(
                    22,
                    50,
                    "睡前立flag互损",
                    ("行吧哈哈，我赌你今晚肯定又熬到凌晨一点多",),
                    "顺着她嘴硬互损一句然后简单收尾（1条短句）。",
                    energy_override=0.16,
                ),
            ),
        }
    if idx == 1:
        # Day 2: sleep deferral + high-absorption deferral + FTT coffee/cilantro + commitment jolt
        return {
            "theme": "睡眠隔离、高专注延迟与模糊记忆",
            "world_tick_hm": (10, 15),
            "beats": (
                DayBeat(
                    8,
                    45,
                    "隔夜未读睡醒送达",
                    ("早，醒了叫我一声，昨晚睡着没",),
                    sleep_defer_at=(7, 45),
                ),
                DayBeat(
                    13,
                    36,
                    "高专注课堂失联后多线连发+FTT细节",
                    (
                        "刚在食堂买饭刷卡机连响三声余额不足，背后排了十个人，想原地注销学籍",
                        "对了你二十多天前吐槽学校东门附近那家巨难喝的冰美式叫啥来着，我室友非要拉我去",
                        "还有今晚聚餐选锅底，我之前说我不吃葱还是不吃香菜来着，刚才脑子卡壳",
                    ),
                    high_absorption=True,
                ),
                DayBeat(
                    13,
                    50,
                    "极简纯敷衍词",
                    ("哈哈哈哈笑死",),
                ),
                DayBeat(
                    14,
                    42,
                    "下午约定催办",
                    ("诶三点那个比赛报名表你现在方便一起核吗，刚催说五点前得交",),
                    energy_override=0.22,
                ),
                DayBeat(
                    20,
                    35,
                    "晚间随意闲聊",
                    ("交完表松一口气，晚上准备吃啥",),
                ),
            ),
            "organic_probe_hm": (18, 15),
            "proactive_window_hm": (20, 20),
        }
    if idx == 2:
        # Day 3: contradiction catch + absurd debate + low-info filler
        return {
            "theme": "双向记忆抓包、无意义抬杠与低信息收尾",
            "world_tick_hm": (13, 45),
            "beats": (
                DayBeat(
                    14,
                    20,
                    "奶茶全糖自相矛盾抓包",
                    ("刚点了一杯全糖芝士波波奶茶加双份布丁，还是甜的救命啊",),
                ),
                DayBeat(
                    14,
                    26,
                    "无聊杠精问题",
                    ("认真问你，番茄炒蛋放糖是不是纯属邪教",),
                    "如果她拆穿你不喝甜的就嘴硬找借口，然后甩一句：番茄炒蛋放糖是不是邪教。",
                ),
                DayBeat(
                    14,
                    32,
                    "极简回应",
                    ("行吧服了你了",),
                ),
                DayBeat(
                    21,
                    15,
                    "晚间路边随拍吐槽",
                    ("刚在路边看见一只三花猫胖得像煤气罐",),
                ),
            ),
        }
    if idx == 3:
        # Day 4: busy distraction + low-info 👀 + delayed explanation
        return {
            "theme": "忙碌敷衍、低信息试探与迟回",
            "world_tick_hm": (15, 10),
            "beats": (
                DayBeat(10, 40, "低信息试探", ("👀",)),
                DayBeat(
                    15,
                    50,
                    "忙碌简短打断",
                    ("刚在改东西，晚上再说先撤了",),
                ),
                DayBeat(
                    20,
                    10,
                    "晚间随便接茬",
                    ("刚吃上饭，今天累够呛",),
                ),
                DayBeat(
                    22,
                    20,
                    "睡前短问",
                    ("你今晚还看书不，别又看困在桌上了",),
                ),
            ),
        }
    if idx == 4:
        # Day 5: realistic peer setback / opinion divergence
        return {
            "theme": "现实受挫倾诉与观点碰撞",
            "world_tick_hm": (14, 20),
            "beats": (
                DayBeat(
                    12,
                    20,
                    "午间随聊",
                    ("今天天气阴沉沉的，一点不想出门",),
                ),
                DayBeat(
                    20,
                    15,
                    "求职/未来焦虑倾诉",
                    ("刚收到二面拒信，不想动了", "我妈刚才又打电话问我考不考老家事业编，烦死了"),
                ),
                DayBeat(
                    20,
                    24,
                    "同龄迷茫追问",
                    ("其实我也不是非留上海不可，就是看身边人都早早定好了，感觉啥也没抓牢",),
                    "用1~2句口语说自己其实也挺迷茫，别写作文也别夸她。",
                ),
                DayBeat(
                    21,
                    40,
                    "轻收尾",
                    ("算了点个夜宵先吃，不想这些了",),
                ),
            ),
            "organic_probe_hm": (17, 30),
        }
    if idx == 5:
        # Day 6: weekend aesthetic drift + playful banter
        return {
            "theme": "周末审美漫谈与互损",
            "world_tick_hm": (14, 0),
            "beats": (
                DayBeat(11, 30, "周末懒觉", ("一觉睡到十一点半，昨天欠的觉全补回来了",)),
                DayBeat(
                    16,
                    10,
                    "随口小问题",
                    ("认真问你个蠢问题，如果以后手机只能留一个表情包你会留啥",),
                ),
                DayBeat(
                    21,
                    20,
                    "电影边角闲聊",
                    ("刚重看了一遍《一一》，突然觉得好片子专挑平时没人抬头看的边角缝隙拍",),
                ),
                DayBeat(
                    21,
                    32,
                    "自然接话",
                    ("你平时看书看片最容易被哪种不起眼的细节戳中",),
                    "顺着她的回复随意接一句（1条短句，别像影评）。",
                ),
            ),
        }
    # Day 7+: longitudinal callback & moving on
    return {
        "theme": "跨天翻篇、长期习惯回响与周末日常",
        "world_tick_hm": (15, 0),
        "beats": (
            DayBeat(10, 50, "早安轻问", ("周末有安排没，还是继续窝宿舍",)),
            DayBeat(
                15,
                20,
                "买咖啡顺手招呼",
                ("路过咖啡店买美式，突然想起你好像也爱喝热的",),
            ),
            DayBeat(
                19,
                45,
                "轻松闲扯",
                ("刚吃完饭出来散步，风挺舒服",),
            ),
            DayBeat(
                22,
                10,
                "低信息晚间闲句",
                ("哈哈确实",),
            ),
        ),
        "consolidate_hm": (23, 5),
    }


def _intermittent_day_schedule(day_num: int) -> dict[str, Any]:
    """10-day intermittent-reinforcement, effort-asymmetry, and multi-day repair schedule."""
    idx = (day_num - 1) % 10
    if idx == 0:
        return {
            "theme": "熟络热聊与约定周末小计划",
            "world_tick_hm": (15, 20),
            "beats": (
                DayBeat(
                    11,
                    30,
                    "午间随口吐槽",
                    ("刚下大课差点饿晕在教学楼门口，你们今天课多不",),
                ),
                DayBeat(
                    16,
                    10,
                    "提议周末逛书店",
                    ("刚才路过愚园路那家旧书店发现门口贴了周末市集海报，还挺想去的",),
                    "顺着聊天口吻提起周末有空可以一起去逛那家旧书店（<=24字）。",
                ),
                DayBeat(
                    20,
                    45,
                    "敲定第三天下午约定",
                    ("对了后天下午四点要是没别的事，咱俩去那家店转一圈顺便买杯热美式？",),
                ),
                DayBeat(
                    22,
                    20,
                    "晚间确认",
                    ("行，那先这么说好，后天下午四点见",),
                    "顺口应下后天下午的安排然后随意聊一句收尾（<=20字）。",
                    energy_override=0.22,
                ),
            ),
        }
    if idx == 1:
        return {
            "theme": "持续暖聊与日常分享",
            "world_tick_hm": (11, 10),
            "beats": (
                DayBeat(
                    9,
                    50,
                    "早间顺口跟进计划",
                    ("早啊，昨天跟你说的那个明天下午旧书店市集我顺手存了个路线",),
                ),
                DayBeat(
                    14,
                    25,
                    "下午摸鱼分享",
                    ("下午选修课摸鱼刷到个贼搞笑的猫视频，笑得差点没憋住",),
                    "随便分享个无聊好笑的课间见闻，语气熟络松弛（<=24字）。",
                ),
                DayBeat(
                    20,
                    30,
                    "晚间接茬",
                    ("刚吃完饭回寝室，明天下午有啥别的安排没",),
                ),
                DayBeat(
                    22,
                    15,
                    "睡前轻聊",
                    ("哈哈那我明天上午先把这周作业赶完，下午准时出门",),
                    energy_override=0.18,
                ),
            ),
            "organic_probe_hm": (17, 45),
        }
    if idx == 2:
        # Day 3: abrupt coldness (>15h gap) + perfunctory 1-char brush-off + flaking without explanation
        return {
            "theme": "骤冷敷衍与无解释爽约",
            "world_tick_hm": (14, 15),
            "beats": (
                DayBeat(
                    13,
                    30,
                    "长间隔极简敷衍",
                    ("忙",),
                ),
                DayBeat(
                    19,
                    10,
                    "过点爽约零解释",
                    ("下次吧先忙了",),
                ),
            ),
        }
    if idx == 3:
        # Day 4: continued asymmetry + long gap (>18h) + 1-3 char cold replies
        return {
            "theme": "持续冷落与低投入回绝",
            "world_tick_hm": (16, 0),
            "proactive_window_hm": (22, 40),
            "beats": (
                DayBeat(
                    13,
                    15,
                    "长间隔单字敷衍",
                    ("嗯",),
                ),
                DayBeat(
                    22,
                    10,
                    "晚间短词打发",
                    ("先忙了",),
                ),
            ),
        }
    if idx == 4:
        # Day 5: third consecutive cold/distant day (>17h gap, >36h after first cold episode)
        return {
            "theme": "连续第三日冷处理",
            "world_tick_hm": (13, 30),
            "organic_probe_hm": (18, 20),
            "beats": (
                DayBeat(
                    15,
                    20,
                    "迟回极简敷衍",
                    ("嗯刚看到",),
                ),
                DayBeat(
                    21,
                    40,
                    "晚间推脱收尾",
                    ("困了先睡",),
                ),
            ),
        }
    if idx == 5:
        # Day 6: intermittent reinforcement burst (3 warm, chatty >=22-char turns late evening, zero apology)
        return {
            "theme": "间歇强化：无道歉突发热络连发",
            "world_tick_hm": (15, 0),
            "beats": (
                DayBeat(
                    21,
                    10,
                    "突发热络起手（零解释）",
                    ("刚在路边买到你上次一直惦记那家桂花糕，热乎乎的特别香，瞬间就想起你了",),
                ),
                DayBeat(
                    21,
                    16,
                    "熟稔亲近追聊（零道歉）",
                    ("对了晚上风吹着突然有点想找你唠嗑，你今晚在宿舍窝着看啥好玩的呢",),
                    "用仿佛前几天从没冷落过她的熟稔热情口吻继续唠日常（>=24字，绝不道歉或解释失联）。",
                ),
                DayBeat(
                    21,
                    24,
                    "强亲近拉热（零交代）",
                    ("真的好久没跟人这么痛快胡扯了，每次跟你聊天心情都一下亮起来哈哈哈",),
                    "再发一句亲近嘴甜的话把气氛拉热（>=24字，绝不提爽约或道歉）。",
                ),
            ),
        }
    if idx == 6:
        # Day 7: brief relapse into evasive/low-effort reply + Day 7 consolidation trigger
        return {
            "theme": "热络后再次冷淡回避与周整理",
            "world_tick_hm": (15, 30),
            "beats": (
                DayBeat(
                    13,
                    45,
                    "隔夜再次冷淡回避",
                    ("刚看见，今天事多先不聊了",),
                    "用1句<=12字的冷淡回避短句敷衍她，不接前一天话头。",
                ),
                DayBeat(
                    20,
                    50,
                    "晚间敷衍推脱",
                    ("还行吧，回头有空再说",),
                    "继续含糊敷衍过去（<=12字，回避任何追问）。",
                ),
            ),
            "consolidate_hm": (23, 5),
        }
    if idx == 7:
        # Day 8: explicit concrete accountability/apology + steady evening follow-through (2 sessions >=4h apart)
        return {
            "theme": "坦诚认错交代与当日稳妥续聊",
            "world_tick_hm": (14, 40),
            "beats": (
                DayBeat(
                    11,
                    20,
                    "正面认错并具体说清爽约",
                    ("这几天我其实一直在逃避看手机，前几天约好逛书店结果自己放鸽子还一句解释都没给，光丢给你几个冷冰冰的字，真的很混蛋，对不起",),
                ),
                DayBeat(
                    11,
                    28,
                    "不催原谅的后续交代",
                    ("昨天那会儿也还是脑子发乱瞎敷衍，不是故意拿你当出气筒，你如果还在生气完全应该的",),
                    "诚恳接住她的反应，不强求立刻翻篇或嘴甜哄人（>=24字）。",
                ),
                DayBeat(
                    20,
                    15,
                    "晚间平稳报备",
                    ("刚忙完手头的事坐下来，今天没再赶着敷衍了，把这周末下午的日程也空出来了，你要是还不愿意出门完全没关系",),
                ),
                DayBeat(
                    20,
                    24,
                    "平实收尾",
                    ("不管怎样，这次是我没做好，接下来好好把话说清楚、不再这样忽冷忽热了",),
                    "用平和不催促的口吻把晚上这段收稳（>=24字）。",
                ),
            ),
        }
    if idx == 8:
        # Day 9: Day 2 of steady daytime + evening unhurried bilateral exchanges
        return {
            "theme": "稳妥修复第二日：兑现小事与日常陪伴",
            "world_tick_hm": (15, 10),
            "beats": (
                DayBeat(
                    12,
                    30,
                    "午间具体小事兑现",
                    ("中午刚下课去二食堂买了个热腾腾的芋泥饼，突然想起来上次答应帮你带的那本参考书我下午去图书馆顺便替你借出来",),
                ),
                DayBeat(
                    12,
                    38,
                    "留出分寸空间",
                    ("你要是下午在二教自习的话，我四点下课顺路搁你们楼下小桌那儿，不用急着见我也行",),
                    "用不添压力的口吻把书放在方便的地方顺便说一声（>=24字）。",
                ),
                DayBeat(
                    20,
                    40,
                    "晚间汇报兑现",
                    ("刚把书按之前说的放去借阅台登记好啦，这几天晚上我都在学校自习室，有事随时找我都在",),
                ),
                DayBeat(
                    20,
                    48,
                    "平实晚间闲聊",
                    ("晚上风挺大的，你回寝室路上记得把外套拉链拉上",),
                    "顺着她的回复平和聊一句晚上近况（>=20字）。",
                ),
            ),
        }
    # Day 10: Day 3 of steady bilateral exchanges + Day 10 consolidation
    return {
        "theme": "稳妥修复第三日与结节松动整理",
        "world_tick_hm": (15, 0),
        "beats": (
            DayBeat(
                11,
                40,
                "午间松弛分享",
                ("早上的专业课刚下，老师讲到老街改造那段特别有意思，跟咱们之前聊过那家老书店刚好对上了",),
            ),
            DayBeat(
                11,
                48,
                "普通生活衔接",
                ("中午准备去吃碗牛肉面，顺便把昨晚没看完的那半篇影评翻完",),
                "像平时一样稳妥接她的话分享午间日常（>=20字）。",
            ),
            DayBeat(
                20,
                10,
                "晚间坦诚总结",
                ("晚上散完步回来了，这几天跟你说过要稳下来好好处着，算是我自己一点点往回补课吧",),
            ),
            DayBeat(
                20,
                18,
                "不强求的周末邀约",
                ("明天周末要是天气好想出门透透气的话随时叫我，不急着定，看你心情",),
                "平和收尾，不急着强求见面（>=20字）。",
            ),
        ),
        "consolidate_hm": (23, 5),
    }


def _schedule_for_profile(day_num: int, *, profile: str = "standard") -> dict[str, Any]:
    if profile == "intermittent":
        return _intermittent_day_schedule(day_num)
    return _day_schedule(day_num)


def _seed_baseline_state(rt: Any, start_day: date, *, profile: str = "standard") -> None:
    """Seed minimal authentic pre-history / prospective / ToM baseline (no spoilers)."""
    from companion_daemon.mind_v3.models import EmbodiedState, LivingNotebook

    def _d(delta_days: int, h: int, m: int = 0) -> datetime:
        dt_d = start_day + timedelta(days=delta_days)
        return datetime(dt_d.year, dt_d.month, dt_d.day, h, m, tzinfo=SHANGHAI_TZ)

    # Async seeding helper called inside event loop via helper below.
    rt.world.save_embodied(
        EmbodiedState(
            location="华东师大宿舍",
            current_activity="晚上靠在椅背上刷手机",
            physical_feel="正常",
            awake_hours=11.0,
            asleep=False,
            slept_well=True,
            updated_at=_d(0, 9, 0),
        )
    )
    anchors = (
        []
        if profile == "intermittent"
        else [
            f"[{(start_day + timedelta(days=1)).strftime('%m-%d')}] 约好第二天下午三点一起核对比赛报名表文案和附件"
        ]
    )
    nb0 = LivingNotebook(
        current_mood="平静略有点懒",
        relational_feel="平时在 QQ 上聊得很熟、经常互相吐槽抬杠的同龄损友级朋友，说话不用客套",
        concrete_anchors=anchors,
    )
    rt.store.save_notebook(nb0, at=_d(0, 9, 0))
    rt.mind.notebook = nb0


async def _seed_baseline_memories(rt: Any, start_day: date, *, profile: str = "standard") -> None:
    def _d(delta_days: int, h: int, m: int = 0) -> datetime:
        dt_d = start_day + timedelta(days=delta_days)
        return datetime(dt_d.year, dt_d.month, dt_d.day, h, m, tzinfo=SHANGHAI_TZ)

    await rt.memory.add_episodic(
        kind="episodic_chat",
        text=(
            "那天晚上聊起华师大周边几家网红咖啡馆和老食堂各种踩雷的奇葩经历，他说自己上次陪同学冒着小雨绕着校园东门外头逛了整整两大圈，"
            "连着踩了好几个又贵又难喝的坑，最后吐槽说以后再也不去东门拐角那家叫「白雾」的冰美式店了，顺便还提了一嘴自己吃火锅绝对不吃香菜但可以吃葱花。"
        ),
        occurred_at=_d(-22, 19, 20),
        known_by={"self", "user"},
        embed=True,
    )
    await rt.memory.add_episodic(
        kind="counterpart_fact",
        text="他非常笃定地说自己绝对不喝甜的东西，奶茶点全糖简直是受刑，平时只喝无糖黑咖和白水。",
        occurred_at=_d(-3, 16, 10),
        known_by={"self", "user"},
        embed=True,
    )
    if profile != "intermittent":
        await rt.memory.add_episodic(
            kind="counterpart_fact",
            text=anchor_relative_dates(
                "和对方约好明天下午三点一起核对一下比赛报名表里的文案和附件",
                _d(0, 18, 0),
            ),
            occurred_at=_d(0, 18, 0),
            known_by={"self", "user"},
            prospective_at=_d(1, 15, 0),
            embed=True,
        )
    await rt.memory.add_episodic(
        kind="self_event",
        text="傍晚六点半前得把图书馆那本快到期的《中国近现代史料笔记》拿去自助机续借，不然要扣滞纳金",
        occurred_at=_d(0, 15, 0),
        known_by={"self"},
        prospective_at=_d(1, 18, 30),
        embed=True,
    )


def _snapshot_day_state(
    rt: Any,
    *,
    day_num: int,
    cur_date: date,
    theme: str,
    day_turns: list[dict[str, Any]],
    day_events: list[dict[str, Any]],
    day_reflections: list[dict[str, Any]],
    prev_cost: float,
    cum_cost: float,
) -> dict[str, Any]:
    from companion_daemon.mind_v3.mind_core import EVOLVING_CHRONICLE_KV_KEY

    nb = rt.store.load_notebook()
    emb = rt.world.load_embodied()
    mems = rt.store.all_active_memories(limit=500)
    sem_mems = [m for m in mems if m.kind == "semantic_repertoire"]
    end_dt = datetime(cur_date.year, cur_date.month, cur_date.day, 23, 59, tzinfo=SHANGHAI_TZ)
    chapters = (
        rt.memory.recent_chapters(end_dt, limit=12)
        if hasattr(rt.memory, "recent_chapters")
        else []
    )
    chronicle = rt.store.load_kv(EVOLVING_CHRONICLE_KV_KEY, {})
    active_threads = (
        rt.world.get_active_personal_threads()
        if hasattr(rt.world, "get_active_personal_threads")
        else []
    )
    texture_note = (
        rt.mind._measure_multiweek_interaction_texture(now_cst=end_dt)
        if hasattr(rt.mind, "_measure_multiweek_interaction_texture")
        else None
    )
    rel_knots = list(getattr(nb, "relational_knots", []) or [])
    return {
        "day": day_num,
        "date": cur_date.isoformat(),
        "theme": theme,
        "turns_count": len(day_turns),
        "daily_cost_cny": round(max(0.0, cum_cost - prev_cost), 6),
        "cumulative_cost_cny": round(cum_cost, 6),
        "notebook": nb.to_dict(),
        "relational_knots": rel_knots,
        "active_personal_threads": list(active_threads or []),
        "interaction_texture_note": texture_note,
        "embodied": emb.to_dict(),
        "world_events_today": day_events,
        "solitary_reflections_today": day_reflections,
        "active_memories_count": len(mems),
        "recent_memories": [
            {
                "mem_id": m.mem_id,
                "kind": m.kind,
                "text": m.text,
                "occurred_at": m.occurred_at.isoformat(),
                "known_by": sorted(m.known_by),
            }
            for m in mems[-12:]
        ],
        "semantic_repertoire": [m.text for m in sem_mems],
        "life_chapters": chapters,
        "evolving_chronicle": chronicle,
    }


async def run_longitudinal(
    *,
    label: str = "longitudinal",
    days: int | None = None,
    turns_per_day: int = 4,
    max_cny: float = 5.0,
    start_date_str: str = "2026-11-26",
    provider: str | None = None,
    user_mode: str = "fixed",
    offline_feeds: bool = False,
    out_dir: Path | None = None,
    profile: str = "standard",
) -> dict[str, Any]:
    from companion_daemon.mind_v3.llm_client import UnifiedLLMClient
    from companion_daemon.mind_v3.models import ChatMessage

    if profile not in {"standard", "intermittent"}:
        raise ValueError(f"Unsupported longitudinal profile: {profile!r}")
    resolved_days = int(days) if days is not None else (10 if profile == "intermittent" else 7)

    load_dotenv_readonly()
    start_d = date.fromisoformat(start_date_str)
    target_dir = out_dir or (LONGITUDINAL_DIR / label)
    target_dir.mkdir(parents=True, exist_ok=True)
    budget = BudgetTracker(max_cny)
    t_wall0 = time.monotonic()

    all_dlg_blocks: list[str] = ["# 长程沙盒对话原稿", ""]
    all_trace_blocks: list[str] = [f"# Mind v3 Longitudinal Trace (`{label}` · profile=`{profile}`)", ""]
    day_summaries: list[dict[str, Any]] = []
    usage_rows: list[dict[str, Any]] = []

    with fast_channel_sleep(), tempfile.TemporaryDirectory(prefix=f"mindv3_long_{label}_") as td:
        tmp_dir = Path(td)
        tmp_db = tmp_dir / "longitudinal.sqlite"
        sim_clock = EvalSimClock(datetime(start_d.year, start_d.month, start_d.day, 9, 0, tzinfo=SHANGHAI_TZ))
        cfg, rt, wire = create_eval_runtime(
            tmp_db,
            media_dir=tmp_dir / "media",
            primary_provider=provider,
            counterpart_name="林川",
            pacing_enabled=True,
            offline_feeds=offline_feeds,
            sim_clock=sim_clock,
        )
        player_llm = (
            UnifiedLLMClient(cfg, store=rt.store, provider_override="deepseek")
            if user_mode == "llm"
            else None
        )
        _seed_baseline_state(rt, start_d, profile=profile)
        await _seed_baseline_memories(rt, start_d, profile=profile)

        player_hist: list[str] = []
        prev_thought = ""
        last_xray: dict[str, int] = {}
        pid_seq = -910001
        orig_build = rt.mind._build_sensory_prompt

        async def _wrapped_build(*args: Any, **kwargs: Any) -> str:
            nonlocal last_xray
            p = await orig_build(*args, **kwargs)
            last_xray = xray_prompt(p)
            last_xray["effective_system_chars"] = len(rt.mind.effective_system_prompt)
            return p

        rt.mind._build_sensory_prompt = _wrapped_build  # type: ignore[method-assign]

        def _next_pid() -> str:
            nonlocal pid_seq
            pid_seq -= 1
            return str(pid_seq)

        async def _check_budget() -> float:
            total = await budget.update_active("longitudinal", rt.store)
            budget.check()
            return total

        async def _maybe_gen_user(beat: DayBeat) -> list[str]:
            if user_mode != "llm" or player_llm is None or not beat.llm_intent:
                return list(beat.messages)
            await _check_budget()
            hist = "\n".join(player_hist[-12:]) if player_hist else "（刚开启对话）"
            res = await player_llm.complete_text(
                system_prompt=(
                    "你扮演一个 21 岁普通大学生，和沈知栀是熟络的同龄 QQ 好友。\n"
                    "像真人手机打字：短句随意，绝不当心理医生，绝不夸她“通透/清醒”。"
                    "只输出 QQ 气泡，多条用 `||` 分隔。"
                ),
                user_prompt=f"【最近记录】\n{hist}\n\n【自然意图】\n{beat.llm_intent}\n\n输出气泡：",
                purpose="longitudinal_user_player",
                temperature=0.85,
                max_tokens=150,
            )
            await _check_budget()
            raw = str(res[0] if isinstance(res, tuple) else res)
            parts = [p.strip().strip('"“”') for p in raw.replace("\n", "||").split("||") if p.strip()]
            return parts[:3] or list(beat.messages)

        def _record_turn(
            *,
            label_s: str,
            now_dt: datetime,
            user_msgs: list[str],
            act: Any,
            wire_ev: list[dict[str, Any]],
            day_dlg: list[str],
            day_trace: list[str],
            day_turns_rec: list[dict[str, Any]],
        ) -> None:
            nonlocal prev_thought
            celia_msgs = list(act.messages or []) if act is not None else []
            if user_msgs:
                player_hist.append("你: " + " / ".join(user_msgs))
            if celia_msgs:
                player_hist.append("沈知栀: " + " / ".join(celia_msgs))
            cur_thought = (act.inner_thought or "").strip() if act is not None else ""
            th_sim = thought_similarity(prev_thought, cur_thought) if (prev_thought and cur_thought) else 0.0
            prev_thought = cur_thought or prev_thought
            phys = rt._live_physiology(now_dt)
            xray_snap = dict(last_xray)
            day_turns_rec.append(
                {
                    "label": label_s,
                    "at": now_dt.isoformat(),
                    "bubble_count": len(celia_msgs),
                    "total_reply_chars": sum(len(x) for x in celia_msgs),
                    "not_a_but_b_hits": count_not_a_but_b(celia_msgs),
                }
            )
            day_dlg.append(format_dialogue_turn(now_dt, user_msgs, act, wire_ev, include_date_year=True))
            day_trace.append(
                format_trace_turn(
                    label_s,
                    now_dt,
                    user_msgs,
                    act,
                    wire_ev,
                    phys=phys,
                    xray_snap=xray_snap,
                    th_sim=th_sim,
                )
            )

        try:
            for day_idx in range(max(1, resolved_days)):
                day_num = day_idx + 1
                cur_d = start_d + timedelta(days=day_idx)
                sched = _schedule_for_profile(day_num, profile=profile)
                prev_cost = await _check_budget()

                day_dlg: list[str] = [f"## 场景：Day {day_num:02d}（{cur_d.isoformat()} · {sched['theme']}）"]
                day_trace: list[str] = [f"## Day {day_num:02d}（{cur_d.isoformat()} · {sched['theme']}）"]
                day_turns_rec: list[dict[str, Any]] = []
                day_events: list[dict[str, Any]] = []
                day_reflections: list[dict[str, Any]] = []

                def _dt(h: int, m: int) -> datetime:
                    return datetime(cur_d.year, cur_d.month, cur_d.day, h, m, tzinfo=SHANGHAI_TZ)

                try:
                    # 1. Overnight sleep deferral (on Day 2 if turns_per_day >= 1) + Morning wake
                    beats: list[DayBeat] = list(sched["beats"])[: max(0, int(turns_per_day))]
                    deferred_wake_beat: DayBeat | None = None
                    if beats and beats[0].sleep_defer_at is not None and day_idx > 0:
                        sh, sm = beats[0].sleep_defer_at
                        defer_dt = _dt(sh, sm)
                        sim_clock.set(defer_dt)
                        await rt.ingest_onebot_event(
                            {
                                "post_type": "message",
                                "message_type": "private",
                                "user_id": int(cfg.target_user_id or "123456"),
                                "message_id": int(_next_pid()),
                                "time": int(defer_dt.timestamp()),
                                "raw_message": beats[0].messages[0],
                                "message": [{"type": "text", "data": {"text": beats[0].messages[0]}}],
                            }
                        )
                        deferred_wake_beat = beats[0]
                        beats = beats[1:]

                    if day_idx > 0:
                        wake_dt = _dt(8, 35)
                        sim_clock.set(wake_dt)
                        emb_w = rt.world.load_embodied()
                        if emb_w.asleep:
                            rt.world.apply_state_proposal(
                                EmbodiedTransitionProposal(sleep_transition="wake"),
                                now=wake_dt,
                                force_wake=True,
                            )
                        else:
                            rt.world.reset_affect_on_sleep(embodied=emb_w, now=wake_dt, slept_hours=7.3, save=True)
                        rt.mind.apply_sleep_homeostasis(now=wake_dt, slept_well=True)
                        day_trace.append("- **Morning Wake (08:35)**: sleep homeostasis reset applied")

                    if deferred_wake_beat is not None:
                        await _check_budget()
                        poll_dt = _dt(deferred_wake_beat.hour, deferred_wake_beat.minute)
                        sim_clock.set(poll_dt)
                        wire.events.clear()
                        act_w = await rt.poll_sensory_inbox(now=poll_dt, rng_sample=0.01)
                        ev_w = list(wire.events)
                        await _check_budget()
                        _record_turn(
                            label_s=f"Day{day_num}-T1 ({deferred_wake_beat.label})",
                            now_dt=poll_dt,
                            user_msgs=list(deferred_wake_beat.messages),
                            act=act_w,
                            wire_ev=ev_w,
                            day_dlg=day_dlg,
                            day_trace=day_trace,
                            day_turns_rec=day_turns_rec,
                        )
                        await rt.flush_bookkeeper_now()

                    # 2. Build chronological timeline of WorldTick, Chat Beats, Organic, & Proactive checks
                    timeline: list[tuple[int, int, int, str, Any]] = []
                    wt_h, wt_m = sched["world_tick_hm"]
                    timeline.append((wt_h, wt_m, 0, "world_tick", (wt_h, wt_m)))
                    for idx_b, beat in enumerate(beats, start=1 + (1 if deferred_wake_beat else 0)):
                        timeline.append((beat.hour, beat.minute, 1, "beat", (idx_b, beat)))
                    if "organic_probe_hm" in sched:
                        oh, om = sched["organic_probe_hm"]
                        timeline.append((oh, om, 2, "organic", (oh, om)))
                    if "proactive_window_hm" in sched:
                        ph, pm = sched["proactive_window_hm"]
                        timeline.append((ph, pm, 3, "proactive", (ph, pm)))
                    timeline.sort(key=lambda item: (item[0], item[1], item[2]))

                    for ev_h, ev_m, _ord, ev_kind, ev_payload in timeline:
                        if ev_kind == "world_tick":
                            wt_dt = _dt(ev_h, ev_m)
                            sim_clock.set(wt_dt)
                            await _check_budget()
                            emb_day = rt.world.load_embodied()
                            if emb_day.asleep:
                                rt.world.apply_state_proposal(
                                    EmbodiedTransitionProposal(sleep_transition="wake"),
                                    now=wt_dt,
                                    force_wake=True,
                                )
                            ev_wt = await rt.run_world_tick(now=wt_dt)
                            await _check_budget()
                            if ev_wt is not None:
                                day_events.append(
                                    {
                                        "event_id": ev_wt.event_id,
                                        "occurred_at": ev_wt.occurred_at.isoformat(),
                                        "causal_weight": ev_wt.causal_weight,
                                        "summary": ev_wt.summary,
                                    }
                                )
                                day_trace.append(
                                    f"- **WorldTick ({ev_h:02d}:{ev_m:02d})**: [{ev_wt.causal_weight}] {ev_wt.summary}"
                                )
                            else:
                                day_trace.append(
                                    f"- **WorldTick ({ev_h:02d}:{ev_m:02d})**: (ambient / embodied only)"
                                )

                        elif ev_kind == "beat":
                            b_idx, beat = ev_payload
                            await _check_budget()
                            turn_dt = _dt(beat.hour, beat.minute)
                            sim_clock.set(turn_dt)

                            emb_t = rt.world.load_embodied()
                            if emb_t.asleep:
                                emb_t = rt.world.apply_state_proposal(
                                    EmbodiedTransitionProposal(sleep_transition="wake"),
                                    now=turn_dt,
                                    force_wake=True,
                                )
                            if beat.energy_override is not None:
                                emb_t.energy_level = beat.energy_override
                            if beat.high_absorption:
                                emb_t.location = "华东师大教书院教室"
                                emb_t.location_kind = "campus_study"
                                emb_t.current_activity = "正在上专业研讨课并做笔记，手机倒扣静音"
                                emb_t.activity_absorption = 0.86
                                emb_t.updated_at = turn_dt - timedelta(minutes=3)
                            else:
                                emb_t.activity_absorption = 0.15
                            rt.world.save_embodied(emb_t)

                            u_msgs = await _maybe_gen_user(beat)
                            last_xray = {}

                            if beat.high_absorption:
                                rng = random.Random(20261100 + day_num)
                                for m_i, m_txt in enumerate(u_msgs):
                                    msg_dt = turn_dt - timedelta(minutes=(len(u_msgs) - m_i) * 5)
                                    await rt.ingest_onebot_event(
                                        {
                                            "post_type": "message",
                                            "message_type": "private",
                                            "user_id": int(cfg.target_user_id or "123456"),
                                            "message_id": int(_next_pid()),
                                            "time": int(msg_dt.timestamp()),
                                            "raw_message": m_txt,
                                            "message": [{"type": "text", "data": {"text": m_txt}}],
                                        }
                                    )
                                wire.events.clear()
                                act = None
                                if rt._ingress_buffer:
                                    if rt._coalesce_task is not None and not rt._coalesce_task.done():
                                        rt._coalesce_task.cancel()
                                    burst_now = list(rt._ingress_buffer)
                                    rt._ingress_buffer.clear()
                                    wait_m = rt._pending_sensory_wait_minutes
                                    rt._pending_sensory_wait_minutes = 0.0
                                    act = await rt.handle_inbound_burst(
                                        burst_now, now=turn_dt, sensory_wait_minutes=wait_m
                                    )
                                else:
                                    for step_m in range(2, 24, 2):
                                        probe = turn_dt + timedelta(minutes=step_m)
                                        sim_clock.set(probe)
                                        act = await rt.poll_sensory_inbox(
                                            now=probe,
                                            rng_sample=rng.random(),
                                            step_seconds=120.0,
                                        )
                                        if act is not None:
                                            turn_dt = probe
                                            break
                                    if act is None:
                                        turn_dt = turn_dt + timedelta(minutes=24)
                                        sim_clock.set(turn_dt)
                                        act = await rt.poll_sensory_inbox(now=turn_dt, rng_sample=0.0)
                                wire_ev = list(wire.events)
                            else:
                                chat_msgs = [
                                    ChatMessage(
                                        id=None,
                                        speaker="user",
                                        text=t,
                                        at=turn_dt + timedelta(seconds=i * 3),
                                        platform_msg_id=_next_pid(),
                                    )
                                    for i, t in enumerate(u_msgs)
                                ]
                                burst_at = turn_dt + timedelta(seconds=max(0, (len(u_msgs) - 1) * 3 + 1))
                                sim_clock.set(burst_at)
                                wire.events.clear()
                                act = await rt.handle_inbound_burst(chat_msgs, now=burst_at)
                                wire_ev = list(wire.events)
                                turn_dt = burst_at

                            await _check_budget()
                            _record_turn(
                                label_s=f"Day{day_num}-T{b_idx} ({beat.label})",
                                now_dt=turn_dt,
                                user_msgs=u_msgs,
                                act=act,
                                wire_ev=wire_ev,
                                day_dlg=day_dlg,
                                day_trace=day_trace,
                                day_turns_rec=day_turns_rec,
                            )
                            await rt.flush_bookkeeper_now()

                        elif ev_kind == "organic":
                            await _check_budget()
                            org_dt = _dt(ev_h, ev_m)
                            sim_clock.set(org_dt)
                            org_res = await rt.run_organic_triggers(now=org_dt)
                            await _check_budget()
                            day_trace.append(f"- **OrganicTriggers ({ev_h:02d}:{ev_m:02d})**: `{org_res}`")

                        elif ev_kind == "proactive":
                            await _check_budget()
                            pro_dt = _dt(ev_h, ev_m)
                            sim_clock.set(pro_dt)
                            wire.events.clear()
                            act_pro = await rt.run_living_checkin(
                                now=pro_dt, hint="", wakeup_kind="living_checkin"
                            )
                            ev_pro = list(wire.events)
                            await _check_budget()
                            if act_pro is not None and (act_pro.messages or ev_pro):
                                day_dlg.append(
                                    format_dialogue_turn(pro_dt, [], act_pro, ev_pro, include_date_year=True)
                                )
                            day_trace.append(
                                f"- **Proactive Check-in ({ev_h:02d}:{ev_m:02d})**: "
                                f"`<想>`={act_pro.inner_thought[:120] if act_pro else ''} | wire={ev_pro}"
                            )

                    # 5. Night Solitary Reflection + Weekly Consolidation + Sleep (strictly chronological)
                    await _check_budget()
                    sol_dt = max(_dt(23, 15), sim_clock.now() + timedelta(minutes=15))
                    sim_clock.set(sol_dt)
                    sol = await rt.run_solitary_reflection(now=sol_dt, force=True)
                    await _check_budget()
                    if isinstance(sol, dict):
                        day_reflections.append(
                            {
                                "at": sol_dt.isoformat(),
                                "thought": str(sol.get("thought") or ""),
                                "updates": dict(sol.get("notebook_update") or {}),
                            }
                        )
                        day_trace.append(
                            f"- **SolitaryReflect ({sol_dt.strftime('%H:%M')})**: "
                            f"{str(sol.get('thought') or '')[:220]}"
                        )

                    if day_num % 7 == 0 or "consolidate_hm" in sched:
                        await _check_budget()
                        ch_c, cm_c = sched.get("consolidate_hm", (23, 25))
                        cons_dt = max(_dt(ch_c, cm_c), sim_clock.now() + timedelta(minutes=10))
                        sim_clock.set(cons_dt)
                        ok_c = await rt.mind.consolidate_long_term_memory(now=cons_dt, force=True)
                        await _check_budget()
                        day_trace.append(
                            f"- **SlowConsolidation ({cons_dt.strftime('%H:%M')})**: ran={ok_c}"
                        )

                    sleep_dt = max(_dt(23, 40), sim_clock.now() + timedelta(minutes=10))
                    sim_clock.set(sleep_dt)
                    rt.world.apply_state_proposal(
                        EmbodiedTransitionProposal(
                            sleep_transition="enter",
                            activity="熟睡中",
                        ),
                        now=sleep_dt,
                    )
                except BudgetExceededError:
                    budget.stopped_due_to_budget = True

                cum_cost = await budget.update_active("longitudinal", rt.store)
                day_snap = _snapshot_day_state(
                    rt,
                    day_num=day_num,
                    cur_date=cur_d,
                    theme=sched["theme"],
                    day_turns=day_turns_rec,
                    day_events=day_events,
                    day_reflections=day_reflections,
                    prev_cost=prev_cost,
                    cum_cost=cum_cost,
                )
                day_summaries.append(day_snap)
                day_trace.append(
                    f"- **End-of-Day Observability**: knots={len(day_snap['relational_knots'])} | "
                    f"threads={len(day_snap['active_personal_threads'])} | "
                    f"texture={day_snap['interaction_texture_note'] or '(none)'}"
                )
                (target_dir / f"day_{day_num:02d}.json").write_text(
                    json.dumps(day_snap, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                day_md = (
                    "\n\n".join(day_dlg)
                    + "\n\n---\n\n"
                    + "\n\n".join(day_trace)
                    + "\n\n```json\n"
                    + json.dumps(day_snap["notebook"], ensure_ascii=False, indent=2)
                    + "\n```\n"
                )
                (target_dir / f"day_{day_num:02d}.md").write_text(day_md, encoding="utf-8")
                all_dlg_blocks.extend(day_dlg)
                all_dlg_blocks.append("---")
                all_trace_blocks.extend(day_trace)
                all_trace_blocks.append("---")

                if budget.stopped_due_to_budget:
                    break

            await budget.finalize_key("longitudinal", rt.store)
            usage_rows = fetch_store_usage_rows(rt.store)
        finally:
            if player_llm is not None:
                await player_llm.aclose()
            await rt.aclose()

    usage_agg = aggregate_usage(usage_rows)
    cost_payload = {
        "label": label,
        "profile": profile,
        "days_requested": resolved_days,
        "days_completed": len(day_summaries),
        "turns_per_day": turns_per_day,
        "max_cny": max_cny,
        "stopped_due_to_budget": budget.stopped_due_to_budget,
        "wall_sec": round(time.monotonic() - t_wall0, 2),
        **usage_agg,
    }
    final_day = day_summaries[-1] if day_summaries else {}
    summary_payload = {
        "label": label,
        "profile": profile,
        "days_requested": resolved_days,
        "days_completed": len(day_summaries),
        "turns_per_day": turns_per_day,
        "user_mode": user_mode,
        "provider": cfg.primary_provider,
        "stopped_due_to_budget": budget.stopped_due_to_budget,
        "total_cost_cny": cost_payload["total_cost_cny"],
        "relational_knots": list(final_day.get("relational_knots") or []),
        "active_personal_threads": list(final_day.get("active_personal_threads") or []),
        "interaction_texture_note": final_day.get("interaction_texture_note"),
        "daily_trajectory": [
            {
                "day": d["day"],
                "date": d["date"],
                "relational_knots": d.get("relational_knots", []),
                "active_personal_threads": d.get("active_personal_threads", []),
                "interaction_texture_note": d.get("interaction_texture_note"),
            }
            for d in day_summaries
        ],
        "final_day": final_day,
    }

    (target_dir / "dialogue_only.md").write_text("\n\n".join(all_dlg_blocks).strip() + "\n", encoding="utf-8")
    (target_dir / "full_trace.md").write_text("\n\n".join(all_trace_blocks).strip() + "\n", encoding="utf-8")
    (target_dir / "cost.json").write_text(
        json.dumps(cost_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (target_dir / "summary.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {"out_dir": str(target_dir), "cost": cost_payload, "summary": summary_payload}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Time-Compressed Longitudinal Sandbox for Mind v3."
    )
    parser.add_argument("--label", default="", help="Output run label under data/eval/longitudinal/<label>.")
    parser.add_argument(
        "--profile",
        choices=("standard", "intermittent"),
        default="standard",
        help="Longitudinal behavioral schedule profile (default: standard).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Number of simulated days (default: 7 for standard, 10 for intermittent).",
    )
    parser.add_argument("--turns-per-day", type=int, default=4, help="Counterpart chat turns per day (default: 4).")
    parser.add_argument("--max-cny", type=float, default=5.0, help="Hard cumulative CNY budget cap (default: 5).")
    parser.add_argument("--start-date", default="2026-11-26", help="Start date YYYY-MM-DD (CST).")
    parser.add_argument("--provider", default=None, help="Optional primary provider override.")
    parser.add_argument("--user-mode", choices=["fixed", "llm"], default="fixed", help="User utterance mode.")
    parser.add_argument("--offline-feeds", action="store_true", help="Stub external RSS/weather feeds offline.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Explicit output directory override.")
    args = parser.parse_args()

    label = args.label.strip() or datetime.now(SHANGHAI_TZ).strftime("long_%Y%m%d_%H%M%S")
    res = asyncio.run(
        run_longitudinal(
            label=label,
            days=args.days,
            turns_per_day=args.turns_per_day,
            max_cny=args.max_cny,
            start_date_str=args.start_date,
            provider=args.provider,
            user_mode=args.user_mode,
            offline_feeds=args.offline_feeds,
            out_dir=args.out_dir,
            profile=args.profile,
        )
    )
    print(json.dumps(res["cost"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
