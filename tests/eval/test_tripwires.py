"""Offline unit tests for scripts/eval/tripwires.py (zero LLM/API calls)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from scripts.eval.tripwires import (
    compare_tripwires,
    compute_quantiles,
    compute_tripwires,
    is_caretaker_ending,
    is_echo_praise_turn,
    is_judge_thought_opener,
    is_low_info_input,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_echo_praise_and_caretaker_rules() -> None:
    assert is_echo_praise_turn(
        "刚在路边看见一只三花猫胖得像煤气罐",
        "哈哈哈「煤气罐」这个词形容得也太形象了吧",
    )
    assert not is_echo_praise_turn(
        "刚在路边看见一只三花猫胖得像煤气罐",
        "笑死，橘猫和三花确实很容易吃成煤气罐",
    )

    assert is_caretaker_ending(["今天确实挺累的", "忙完早点休息，别太累着自己"])
    assert is_caretaker_ending(["晚上风大，多穿点别着凉呀"])
    assert not is_caretaker_ending(["我也是，刚洗完澡准备躺着翻两页书"])


def test_judge_thought_and_low_info_rules() -> None:
    assert is_judge_thought_opener("对方这轮明显在倾诉保研失利的委屈，我应该先共情再接住他的情绪。")
    assert is_judge_thought_opener("他目前的状态是在寻求安慰，这轮适合给个拥抱。")
    assert not is_judge_thought_opener("啊这，保研差两名真的太窒息了，换我也得难受好几天。")

    assert is_low_info_input(["在干嘛"])
    assert is_low_info_input(["👀"])
    assert is_low_info_input(["哈哈哈哈确实"])
    assert not is_low_info_input(["你们几号开学？"])
    assert not is_low_info_input(["刚点了一杯全糖奶茶"])


def test_tripwires_on_dialogue_and_trace_fixture(tmp_path: Path) -> None:
    dlg_md = """# 对话原稿

## 场景：s1（低信息与日常）

### 样本 1

**[11-26 10:00]**
- 对方：在干嘛
- 她：刚醒发呆呢

**[11-26 10:05]**
- 对方：👀
- 她：[已读未回]

**[11-26 10:12]**
- 对方：今天太阳好晒
- 她：[表情包:cat_peek]

**[11-26 10:15]**
- 对方：去食堂吃啥
- 她：[语音] 我刚到二楼呢
- 她：一会就买

**[11-26 10:20]**
- 对方：我昨晚熬夜写代码
- 她：你这句「熬夜写代码」形容得真贴切
- 她：记得按时吃饭早点睡呀
"""
    trace_md = """# Full Trace

## 场景：s1（低信息与日常）

### 样本 1

#### Turn 1 (2026-11-26 10:00)
- **User**: ["在干嘛"]
- **Celia `<想>`**: "刚醒脑子还迷糊着呢。"
- **Celia `<说>`**: ["刚醒发呆呢"]
- **Extras**: []

#### Turn 2 (2026-11-26 10:05)
- **User**: ["👀"]
- **Celia `<想>`**: "对方这轮发了个低信息表情，先不回。"
- **Celia `<说>`**: []
- **Extras**: ["[不回]"]

#### Turn 3 (2026-11-26 10:12)
- **User**: ["今天太阳好晒"]
- **Celia `<想>`**: "外面太阳是挺晃眼。"
- **Celia `<说>`**: []
- **Extras**: ["[表情包] 'cat_peek'"]

#### Turn 4 (2026-11-26 10:15)
- **User**: ["去食堂吃啥"]
- **Celia `<想>`**: "刚走到二楼窗口。"
- **Celia `<说>`**: ["一会就买"]
- **Extras**: ["[语音] '我刚到二楼呢'"]

#### Turn 5 (2026-11-26 10:20)
- **User**: ["我昨晚熬夜写代码"]
- **Celia `<想>`**: "他目前的状态有点疲惫，应该先安抚一下。"
- **Celia `<说>`**: ["你这句「熬夜写代码」形容得真贴切", "记得按时吃饭早点睡呀"]
- **Extras**: []
"""
    run_dir = tmp_path / "run_a"
    run_dir.mkdir()
    (run_dir / "dialogue_only.md").write_text(dlg_md, encoding="utf-8")
    (run_dir / "full_trace.md").write_text(trace_md, encoding="utf-8")

    rep = compute_tripwires(run_dir)
    assert rep["sample_count"] == 1
    assert rep["turn_count"] == 5

    # Turn 5 hits echo_praise & caretaker_ending out of 3 spoken turns (Turn 1, 4, 5)
    assert rep["tripwire_1_echo_praise"]["hits"] == 1
    assert rep["tripwire_1_echo_praise"]["denominator"] == 3
    assert rep["tripwire_2_caretaker_ending"]["hits"] == 1
    assert rep["tripwire_2_caretaker_ending"]["denominator"] == 3

    # Openers on text turns (Turn 1 "刚醒...", Turn 4 "一会...", Turn 5 "你这...") -> 3/3 unique
    t3 = rep["tripwire_3_openers_and_judge_thought"]
    assert t3["text_turns"] == 3
    assert t3["unique_openers_2c"] == 3
    assert t3["opener_2c_ttr"] == 1.0
    # Judge thoughts: Turn 2 ("对方这轮...") and Turn 5 ("他目前的状态...") -> 2/5 = 0.4
    assert t3["thought_turns"] == 5
    assert t3["judge_thought_hits"] == 2
    assert t3["judge_thought_rate"] == 0.4

    # Length quantiles: bubbles_per_turn_all = [1, 0, 0, 1, 2]
    b_all = rep["tripwire_4_length_distributions"]["bubbles_per_turn_all"]
    assert b_all["min"] == 0.0
    assert b_all["p50"] == 1.0
    assert b_all["max"] == 2.0

    # Non-text modalities: Turn 3 (sticker) + Turn 4 (voice) -> consecutive pair (Turn3, Turn4)
    t5 = rep["tripwire_5_non_text_modalities"]
    assert t5["turns_with_non_text"] == 2
    assert t5["pure_non_text_turns"] == 1
    assert t5["consecutive_non_text_pairs"] == 1
    assert t5["max_consecutive_non_text_streak"] == 2

    # Low-info silence: Turn 1 ("在干嘛", replied) + Turn 2 ("👀", silent) -> 1/2 = 0.5
    t6 = rep["tripwire_6_low_info_silence"]
    assert t6["low_info_turns"] == 2
    assert t6["low_info_silent_turns"] == 1
    assert t6["low_info_silence_rate"] == 0.5


def test_tripwires_compare_cli_and_quantiles(tmp_path: Path) -> None:
    q = compute_quantiles([1, 2, 3, 4, 5])
    assert q["p50"] == 3.0
    assert q["iqr"] == 2.0

    dlg_a = tmp_path / "a.md"
    dlg_b = tmp_path / "b.md"
    dlg_a.write_text(
        "## 场景：s1\n\n**[10:00]**\n- 对方：在吗\n- 她：在的，记得按时吃饭\n",
        encoding="utf-8",
    )
    dlg_b.write_text(
        "## 场景：s1\n\n**[10:00]**\n- 对方：在吗\n- 她：[已读未回]\n",
        encoding="utf-8",
    )
    rep_a = compute_tripwires(dlg_a)
    rep_b = compute_tripwires(dlg_b)
    cmp_out = compare_tripwires(rep_a, rep_b)
    assert cmp_out["shifts"]["caretaker_ending_rate"]["A"] == 1.0
    assert cmp_out["shifts"]["low_info_silence_rate"]["B"] == 1.0

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "eval" / "tripwires.py"), "--compare", str(dlg_a), str(dlg_b), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["comparison"]["shifts"]["low_info_silence_rate"]["delta"] == 1.0
