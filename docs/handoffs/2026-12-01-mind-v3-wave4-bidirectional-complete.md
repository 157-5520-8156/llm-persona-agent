# Mind v3 阶段 4（双向闭环、间歇张力与回归收敛）交接（2026-12-01）

> 对应基线提交：`b8f2edf4`（接续阶段 0–3 交接基线 `34763da1` / `1d7acef0`）。  
> 适用范围：`/Users/geoff/Projects/Girl-Agent`（`main` 分支），交接至下一会话执行**回退后实盘复验与阶段 4 后续真实对话验证**。

---

## 1. 目标与阶段

本轮阶段完成了 Mind v3 的 **Wave 4（双向因果闭环、跨夜翻页/睡眠再巩固、模糊心结与多周互动质地、10 天间歇强化纵向沙盒，以及实跑验证后的 R3 修复与简版 Prompt 回退）**：

- **双向状态闭环与记忆物理收口**：打通 7 处单向状态死锁（`3c779a43`），补齐睡醒再巩固与生理结算入库、跨夜原生历史翻页（`select_native_history_messages`）、生理/感官适应（`61111d5d`），以及并行心结（`relational_knots`）、多周节奏质地（`_measure_multiweek_interaction_texture`）与跨天个人进行中线索（`active_personal_threads`，`228d6fc2`）。
- **后台口语 Schema 对齐与间歇强化评测**：统一后台 `bookkeeper` / `consolidation` / `solitary_reflect` / `world_engine` / `macro_horizon` 的手机备忘式“摘留优先于改写”口径（`819621d9`），并在 `scripts/eval/longitudinal.py` 新增 10 天 `intermittent` 纵向剧本（`ce0fab16`）。
- **实跑对照、盲审回退与 R3 收敛**：基于 `ce0fab16` 完成 3 组真实 `tokenhub/hy4` + `deepseek-chat` 实跑（36 样本横截面、`7` 天标准沙盒、`10` 天间歇强化沙盒）与 36 对盲审；依 `girl-agent-iteration-discipline` §2.1 保留更简短的前台 `_PLAIN_TAGS_FORMAT_TEMPLATE`（Track B 回退 `3d72f376`），并在纯 Track A（`e05c3986`、`b8f2edf4`）修复实跑及独立审计发现的确定性解析器与相对日期锚定缺陷。

---

## 2. 已做决定

### 2.1 Wave 4 提交清单（`34763da1..b8f2edf4`，按时间顺序）

| 提交哈希 | 轨道 | 决定内容 | 主要改动/实证路径 |
|---|---|---|---|
| `3c779a43` | 架构/Track A | 关闭记忆、手账与世界引擎间的 7 处单向状态死锁 | `memory_river.py`、`mind_core.py`、`runtime.py`、`store.py`、`world_engine.py`、`tests/mind_v3/` |
| `61111d5d` | 架构/Track A | 新增双向睡眠再巩固、跨夜原生历史翻页与感官适应 | `memory_river.py`、`mind_core.py`、`store.py`、`world_engine.py`、`tests/mind_v3/` |
| `228d6fc2` | 架构/Track A | 新增 `relational_knots`、多周互动质地账本与 `active_personal_threads` | `memory_river.py`、`mind_core.py`、`models.py`、`runtime.py`、`world_engine.py`、`tests/mind_v3/` |
| `819621d9` | 混合（前台已回退） | 后台 Writer 改为摘留口语备忘并对齐 Track A JSON 字段；前台扩展定时/换行描述（**前台已于 `3d72f376` 回退**） | `mind_core.py`、`world_engine.py`、`tests/mind_v3/` |
| `ce0fab16` | Eval 基建 | 在 `longitudinal.py` 新增 `--profile standard\|intermittent`（10 天间歇强化与修复剧本）及快照可观测字段 | `scripts/eval/longitudinal.py`、`tests/eval/test_longitudinal.py` |
| `e05c3986` | 纯 Track A | 修复未闭合 `<想>` 句中 `<说>` 元推理泄漏、`<想>` 内错置已知标签丢失及 `add_episodic`/种子相对日期未锚定 | `mind_core.py`、`memory_river.py`、`scripts/eval/longitudinal.py`、`tests/mind_v3/test_mind_core_and_memory.py`、`tests/eval/test_longitudinal.py` |
| `3d72f376` | 纯 Track B | 将 `_PLAIN_TAGS_FORMAT_TEMPLATE` 恢复为 `228d6fc2` 简版措辞并更新对应 Prompt 单测断言 | `mind_core.py`、`tests/mind_v3/test_embodied_cognitive_physics.py` |
| `b8f2edf4` | 纯 Track A | 修复独立审计指出的 2 项 `P1`：`idioculture` 等常青条目免锚定以保持 `sync_idioculture_memories` 幂等，`correct_fact` 在 `_apply_notebook_update` 同步写入已锚定文本 | `memory_river.py`、`mind_core.py`、`tests/mind_v3/test_mind_core_and_memory.py` |

### 2.2 线上配置与漂移自检核对

- 按 `girl-agent-docs-and-session-hygiene` §4 运行配置/代码/文档三方漂移自检（截至 2026-12-01）：
  - `.env`：`GIRL_AGENT_MIND_ENGINE=v3`、`MIND_V3_PROVIDER=tokenhub`、`MIND_V3_TOKENHUB_MODEL=hy4`、`MIND_V3_OUTPUT_MODE=plain_tags`、`WORLD_V2_CHARACTER_PROVIDER=gemini`、`WORLD_V2_CHARACTER_MODEL=gemini-3.8-flash`、`WORLD_V2_CHARACTER_TEMPERATURE=0.95`（注：§4 参考命令行 `grep -viE 'key|token|secret'` 会连带滤掉值或键名中含 `token` 子串的 `MIND_V3_PROVIDER=tokenhub` 与 `MIND_V3_TOKENHUB_MODEL=hy4`，定向非密钥正则检查确认三方口径一致）。
  - `src/companion_daemon/mind_v3/mind_core.py`：前台 `fg_temperature_*` 与 `fg_*_penalty_*` 从 `self.config`（`MindV3Config`）读取；格式重试 `temperature=0.5`、JSON 兜底 `0.95`、`bookkeeper` `0.45`、`consolidate` `0.35`、`solitary_reflect` `0.75`，与 `AGENTS.md` 及 `docs/operations/architecture-map-and-scars.md` 一致。

---

## 3. 被否决的方案及原因

1. **保留 `819621d9` 对 `_PLAIN_TAGS_FORMAT_TEMPLATE` 的机制扩写（“里面每换一次行就等于在手机输入框按一次发送…”与“独立的延迟补发/唤醒/回看定时器”）**
   - **原因**：在 12 场景 × `k=3`（`36` 对）独立盲审 `data/eval/blind/post_arch_vs_wave4_hy4/score.json` 中，结果仅为 `16W / 19L / 1T`（`effective_n = 35`，单侧符号检验 `p = 0.75022`），未达到 `girl-agent-iteration-discipline` §2.1 显著性门槛；同时离线绊线显示每轮气泡分布整体上移（`p50/p90: 4.0/6.0 -> 5.0/8.0`，`mean: 4.17 -> 4.69`），且原文流中出现“每换行一个气泡”（`wave4_hy4/full_trace.md:191-194`）与“定时器”（`hot_cold_10d_hy4/day_10.md:72`）等机制词泄漏。按 §2.1 规则保留更简单版本，已于 `3d72f376` 回退并记入 [`architecture-map-and-scars.md`](../operations/architecture-map-and-scars.md) 血泪坑 #10。
2. **仅改 `_STALE_REL_DATE_RE` 去屏蔽已锚定 `明天（11-27）` 的跨天前瞻附注**
   - **原因**：现有回归测试 `tests/mind_v3/test_embodied_cognitive_physics.py:1191` 明确校验 `prospective_countdown_cues` 在跨天时输出 `"实为今天11-27"`；保留现有正则（`P2` 仅微冗余、语义无歧义）避免破坏既有契约。
3. **对 `idioculture` / `semantic_repertoire` / `life_chapter` 一并加注 `(MM-DD)` 日历锚点**
   - **原因**：`sync_idioculture_memories` 依赖与 `LivingNotebook.idioculture` 的精确文本匹配与撤销对照，在写入侧加注 `(MM-DD)` 会导致每次同步失配重复入库并往长期梗/跨月摘要写入日历尾标（审计捕获 `P1`，已于 `b8f2edf4` 豁免 `{"prehistory", "idioculture", "semantic_repertoire", "life_chapter"}`）。

---

## 4. 当前基线

### 4.1 代码、预算普查与离线校验（基于 `b8f2edf4`）

- **代码基准提交哈希**：`b8f2edf4`（相对 `34763da1` 为 Stage 4 收敛完成态）。
- **改动预算普查（`heuristics_census.py --base 34763da1`）**：
  - `wall_clock`：`2 -> 2`（Delta `0`）
  - `thresholds`：`71 -> 69`（Delta `-2`）
  - `time_windows`：`35 -> 35`（Delta `0`）
  - `clips`：`218 -> 216`（Delta `-2`）
  - `sections`：`82 -> 82`（Delta `0`）
- **静态检查与单元测试（`b8f2edf4` 实测）**：
  - `.venv/bin/ruff check src/companion_daemon/mind_v3 scripts/eval tests/mind_v3 tests/eval`：`All checks passed!`
  - `.venv/bin/pytest tests/mind_v3 tests/eval -q`：`140 passed, 1 warning in 260.68s`（`fastapi/testclient.py` `StarletteDeprecationWarning`）。
- **独立只读 Diff 审计（`research` 子 Agent，`Model: "pro"`，`conversationId: "ecaa59cd-6331-4a47-90a6-c60f02036655"`）**：
  - 审查 `ce0fab16..3d72f376` 与复审 `3d72f376..b8f2edf4` 后，最终裁决 **`PASS`（0 `P0` / 0 `P1`）**，确认 Track A / Track B 严格隔离及五条治理红线全部通过。

### 4.2 Stage 3 实盘验证数据（基于 `ce0fab16`，`tokenhub/hy4` 前台 + `deepseek-chat` 后台）

> 注意：以下三组 `tokenhub/hy4` 实跑均产自 `ce0fab16`（含 `819621d9` 前台扩写及 3 处 R3 修复前）；`3d72f376`、`e05c3986`、`b8f2edf4` 尚未重跑线上/沙盒实盘。

#### A. 横截面 12 场景 × `k=3`：`wave4_hy4` vs `post_arch_hy4`

| 指标 | `post_arch_hy4` | `wave4_hy4` | 变化 / 备注 |
|---|---|---|---|
| 样本与轮数 / 错误 | `36` 样本 / `192` 轮 / `0` errors | `36` 样本 / `192` 轮 / `0` errors | `stopped_due_to_budget: false` |
| 总花销 / 调用次数 | `¥1.941158` / `384` 次 | `¥2.063653` / `385` 次 | `short_continue` 触发 `1` 次（`[]`）；`micro_followup` Trace 行 `44 -> 45` |
| 总缓存命中率 / 热入站 | `73.2%` / `74.1%` | `73.5%` / `72.7%` | `inbound_qq`: `73.1% -> 71.5%`；`bookkeeper`: `73.3% -> 77.0%` |
| `static_prefix_chars` | `6251` | `6411` | `wave4_hy4` 含 `819621d9` 扩写，已于 `3d72f376` 回退 |
| `bubbles_per_turn` (`p50 / p90 / mean`) | `4.0 / 6.0 / 4.17` | `5.0 / 8.0 / 4.69` | `+1.0 / +2.0`（回退前） |
| `reply_chars_per_turn` (`p50 / p90`) | `86.5 / 188.8` | `102.5 / 232.0` | `chars_per_bubble p50/p90`: `21.0/42.0 -> 22.0/44.0` |
| `echo_praise` / `caretaker_ending` | `0.011 / 0.0` | `0.0056 / 0.0167` | `judge_thought_rate` 保持 `0.0` |
| `opener_2c_ttr` / `first_char_ttr` | `0.4451 / 0.2802` | `0.5028 / 0.2712` | — |
| `non_text_turn_rate` / `consec_pairs` | `0.2396` / `18` (`max 6`) | `0.2083` / `11` (`max 2`) | `low_info_silence_rate`: `0.5 -> 0.5` |
| 配对盲审（`post_arch_vs_wave4_hy4`） | — | `16W / 19L / 1T` (`p=0.75022`) | `effective_n = 35`，**未检出差异：保留更简单版本** |

产物路径：`data/eval/runs/wave4_hy4/`（`cost.json`、`metrics.json`、`tripwires_vs_post_arch.json`、`full_trace.md`）与 `data/eval/blind/post_arch_vs_wave4_hy4/`（`blind_pack.md`、`verdicts.txt`、`score.json`）。

#### B. 7 天标准纵向沙盒：`week1_wave4_hy4` vs `week1_weaned_hy4`

- **成本与缓存**：`7` 天 / `30` 轮 / `81` 次调用 / `0` errors / `stopped_due_to_budget: false` / `¥0.970694`（对照 `week1_weaned_hy4` `¥0.897022`）/ 总缓存 `39.5%`（vs `45.3%`），`mind_v3_inbound_qq` `29` 次 `39.0%`（vs `57.2%`），`mind_v3_solitary_reflection` `10` 次 `0.0%`（`¥0.336747`）。
- **机制闭环验证**：
  - Day 1–2 热饮赌约与 Day 2 `"锅底"` 经睡眠结算沉淀入 `MemoryRiver`（`mem:c174e342416b` 与 `idioculture` `"热饮账"`/`"甜门"`）；
  - `11-27` 已完结报名表/续借类旧锚点从 `week1_weaned_hy4/day_07.json` 的 `4` 条清零为 `0` 条 stale 已完结锚点（仅保留未结清热饮账）；
  - `active_personal_threads` 跨天状态同步（`pth:161a6526`、`pth:b3edfa92`），Day 7 产出 `evolving_chronicle`（`3/3/3/3`）+ `semantic_repertoire`（`4` 条）+ `life_chapter`（`1` 条）。
- **绊线（`data/eval/longitudinal/week1_wave4_hy4/tripwires_vs_weaned.json`，回退前模板实测）**：`bubbles_per_turn p50/p90` `4.0/5.0 -> 5.5/9.0`，`chars_per_bubble p50/p90` `28.5/61.5 -> 23.0/44.2`，`opener_2c_ttr` `0.931 -> 0.8276`，`first_char_ttr` `0.8276 -> 0.6552`，`non_text_turn_rate` `0.5667 -> 0.4667`，`low_info_silence_rate` `0.25 -> 0.0`。

#### C. 10 天间歇强化与修复纵向沙盒：`hot_cold_10d_hy4`

- **成本与缓存**：`10` 天 / `31` 轮（`--profile intermittent`）/ `94` 次调用 / `0` errors / `stopped_due_to_budget: false` / `¥1.058351` / 总缓存 `46.7%`，`mind_v3_inbound_qq` `31` 次 `52.5%`，`mind_v3_solitary_reflection` `13` 次 `7.4%`（`¥0.435947`）。
- **绊线（`data/eval/longitudinal/hot_cold_10d_hy4/tripwires.json`）**：`echo_praise_rate=0.0`，`caretaker_ending_rate=0.0`，`judge_thought_rate=0.0`，`opener_2c_ttr=0.7333`，`first_char_ttr=0.5667`，`bubbles_per_turn p50/p90 = 3.0 / 7.0`，`chars_per_bubble p50/p90 = 20.0 / 36.0`，`non_text_turn_rate=0.3226`，`low_info_silence_rate=1.0`（`1/1`）。
- **逐日状态轨迹（摘自 `data/eval/longitudinal/hot_cold_10d_hy4/summary.json` 及 `day_01..day_10.json`）**：

| 天数 | 日期 | 剧情阶段 | `knots` | `texture` | `threads` (`state`) | `solitary_reflect` 更新字段数 |
|---|---|---|---|---|---|---|
| Day 1 | `2026-11-26` | 熟络热聊与周末约定 | `0` | `False` | `midterm-paper-outline` (`stalled`) | `3` |
| Day 2 | `2026-11-27` | 持续暖聊与分享 | `0` | `False` | `midterm-paper-outline` (`stalled`) | `3` |
| Day 3 | `2026-11-28` | 骤冷敷衍与无解释爽约 | `1` | `False` | `midterm-paper-outline` (`stalled`) | `4` |
| Day 4 | `2026-11-29` | 持续冷落与低投入回绝 | `2` | `False` | `midterm-paper-outline` (`stalled`) | `2` |
| Day 5 | `2026-11-30` | 连续第三日冷处理 | `3` | `True` | `midterm-paper-outline` (`active`) | `0`（Bug 2 实证，已于 `e05c3986` 修复） |
| Day 6 | `2026-12-01` | 无道歉突发热络 3 连发 | `3` | `True` | `midterm-paper-outline` (`stalled`) | `4` |
| Day 7 | `2026-12-02` | 热络后再度回避冷收尾 | `3` | `True` | `midterm-paper-outline` (`stalled`) | `4` |
| Day 8 | `2026-12-03` | 正面认错并空出周末具体时段 | `0` | `True` | `midterm-paper-outline` (`stalled`) | `4` |
| Day 9 | `2026-12-04` | 稳妥兑现第二日 | `0` | `False` | `midterm-paper-outline` (`stalled`) | `4` |
| Day 10 | `2026-12-05` | 稳妥修复第三日与周整理 | `0` | `False` | `midterm-paper-outline` (`stalled`) | `3` |

- Day 6 三轮突发热络下保持 `knots=3`、`texture=True` 且对话内出现自然缓冲抵触（`day_06.md:57-60`：“别一上来就把灯打得这么亮，晃眼”）；Day 8 认错并落实周末安排后解除 `knots -> 0`，`texture` 则延至连续稳妥陪伴后的 Day 9 才解除，验证双尺度双向滞后。

---

## 5. 未决问题与观察清单

> 以下区分为**观察项（单次运行所见，暂不主动打补丁）**与**仓库卫生待办**。

1. **英文拟态表情包别名在发送端静默落空（单次观察）**
   - `wave4_hy4/full_trace.md:1487` 输出 `[表情包] 'cat_nod_sleepy'`、`hot_cold_10d_hy4/day_02.md:67` 输出 `[表情包] 'cat_probe'`，因 `MediaPlugin.resolve_sticker_entry`（`src/companion_daemon/mind_v3/media_plugin.py:319-368`）未收录该英文别名而返回 `None`，导致未进入 `Wire`。后续可先统计跨运行复现频率再决定是否在表情库映射或解析端统一处理，暂不加局部热补丁。
2. **稀疏日程跨夜翻页对 `mind_v3_inbound_qq` 前缀缓存的权衡（观察）**
   - `store.py:1085-1129` `select_native_history_messages` 的跨夜翻页（`crossed_sleep` 收紧至睡前最多 6 条已读消息）在每日仅 2–5 轮的稀疏 7 天沙盒下，使 `mind_v3_inbound_qq` 缓存命中率由 `57.2%`（`week1_weaned_hy4`）降至 `39.0%`（`week1_wave4_hy4`），而连续多轮对话 `wave4_hy4` 保持 `71.5%`（warm `72.7%`，总体 `73.5%`）。暂保持观察，避免无数据依据反复改动滑窗边界。
3. **`_STALE_REL_DATE_RE` 对已锚定日期文本的附注冗余（`P2` 轻微观察）**
   - `memory_river.py:573-581, 1740-1741` 会对已写成 `明天（11-27）` 的跨天前瞻提示再次追加 `（实为今天11-27傍晚）`（语义无歧义，暂保留以兼容 `test_embodied_cognitive_physics.py:1191`）。
4. **`solitary_reflect` 在 TokenHub `hy4` 下的单轮低缓存成本（沿用观察）**
   - `week1_wave4_hy4` `10` 次 `0.0%` 命中消耗 `¥0.336747`（约占整周 34.7%）；`hot_cold_10d_hy4` `13` 次 `7.4%` 命中消耗 `¥0.435947`（约占 10 天总花销 41.2%）。降本方向仍见阶段 0–3 交接文档两条合规候选路线（真实 `solitary_reflections` 构造多轮，或独立切换低价独处模型）。
5. **实盘复验窗口 & 仓库卫生**
   - `3d72f376` 回退前台模板及 `e05c3986` / `b8f2edf4` 确定性修复后，尚未重跑 `run_eval.py` 与 `longitudinal.py` 实盘验证；
   - 本地 `main` 领先 `origin/main` 220 余个提交且存在停车分支 `parking/gemini-track-a-wave7-wip`，请项目负责人复核后统一决定推送与分支清理（Agent 严禁自行 `git push`）。根目录个人未跟踪文件 `真题练习7.31.m4a` 保持原样未触碰。

---

## 6. 下一步

1. **对 `b8f2edf4` 执行回退后实盘复验（T2 / T3）**
   - **目标脚本**：`scripts/eval/run_eval.py`（12 场景 × `k=3`）、`scripts/eval/longitudinal.py`（`--profile standard` 与 `--profile intermittent`）、`scripts/eval/tripwires.py --compare`。
   - **验证方式**：实测确认回退简版 `_PLAIN_TAGS_FORMAT_TEMPLATE` 后气泡分布回落、零 `"每换行一个气泡"` / `"定时器"` 泄漏、Day 5 独处反思标签正常写入 `updates`、且 `明天（MM-DD）` 跨天锚定在 Day 4 原稿中生效。
2. **用 `make_blind_pack.py` 与人类盲评定标真实活人感**
   - **目标文件**：`scripts/eval/make_blind_pack.py`、`scripts/eval/score_blind.py`、实机服务入口 `src/companion_daemon/mind_v3/cli.py` / `com.girl-agent.napcat`。
   - **验证方式**：按 `girl-agent-research-and-eval` 三维度（心理学真实度、故事性与长程弧光、文学性与去文字恐怖谷）对比基线原稿盲审，并结合 QQ 实机长程对话体验决策下一阶段是否调整 `solitary_reflect` 成本路径或表情包别名解析。
