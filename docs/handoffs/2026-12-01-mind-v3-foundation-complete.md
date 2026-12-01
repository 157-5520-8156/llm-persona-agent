# Mind v3 阶段 0–3 收尾与阶段 4 交接（2026-12-01）

> 对应基线提交：`1d7acef0`（相对基线标签 `baseline-2026-11-30` / `6e333dda`）。  
> 适用范围：`/Users/geoff/Projects/Girl-Agent`（`main` 分支），交接至新会话开启 **阶段 4（造人核心推进）**。

---

## 1. 目标与阶段

本轮会话完成了 Mind v3 的 **阶段 0–3（基础止血、结构收敛与召回减负）**，当前已准备开启新会话进入 **阶段 4（造人核心推进）**：

- **阶段 0（止血与防漂移对齐）**：将未审核的调参分支冻结在停车分支 `parking/gemini-track-a-wave7-wip`，对齐 `README.md`、`CLAUDE.md` 与 `docs/operations/architecture-map-and-scars.md` 的 Mind v3 现行真源，并以 AST 白名单锁定 `mind_v3` 对 `world_v2` 的直接导入边界。
- **阶段 1（统一时钟与可复现评测基建）**：新增并全模块注入可测试 `Clock` 抽象，将 `MindCore.think()` 前台采样与惩罚默认参数迁入 `MindV3Config`（支持 `MIND_V3_FG_*` 环境变量覆写），搭建离线回放、采样评测、时间压缩沙盒、绊线诊断与配对盲审脚本（`scripts/eval/`）。
- **阶段 2（上下文单点投影与结构化具身状态）**：将 `macro_life_horizon` 与 `life_chapters` 收敛为 Tier-1 单点投影；统一世界事件、独处余波、内心主线与睡醒心境单点路径；废除 `recent_facts` 永久墙并统一可见窗非对称去重；用结构化 `location_kind` 与 `EmbodiedTransitionProposal` 取代自由文本关键词状态启发式。
- **阶段 3（跨天闭环修复、常驻清单减负与召回断奶）**：关闭跨天事件消解、长期整理并发守卫与后台 Schema 对齐问题；引入结构化 `home_city` 修复秋季睡醒住处瞬移；对齐 `semantic_repertoire` 召回门禁并将 `idioculture` 从前台常驻手账迁入 `MemoryRiver` 按需召回；将世界事件与具身去重统一限定至可见聊天窗口，并收紧后台写入器语义/默契准入标准。

---

## 2. 已做决定

### 2.1 架构与确定性变更（`baseline-2026-11-30..1d7acef0`，按时间顺序列出全部 22 个提交）

| 提交哈希 | 决定内容 | 主要改动/实证路径 |
|---|---|---|
| `483476c9` | 对齐文档与血泪坑清单至 Mind v3，为历史文档加过时提示 | `README.md`、`CLAUDE.md`、`docs/operations/architecture-map-and-scars.md` |
| `7cfe0d36` | 新增 AST 导入边界测试，锁定 14 条 `world_v2` 直接导入白名单 | `tests/mind_v3/test_import_boundary.py` |
| `0e7f5d5f` | 新增 `Clock` / `SystemClock` / `FakeClock` 并注入全部 `mind_v3` 模块 | `src/companion_daemon/mind_v3/clock.py` 及各模块构造注入 |
| `43897c8c` | 补齐直接系统时间棘轮检测与 `FakeClock` 跨天回归测试 | `tests/mind_v3/test_clock_ratchet.py`、`tests/mind_v3/test_fake_clock_regressions.py` |
| `aa55cb48` | 搭建回放语料提取、多场景采样评测与时间压缩长程沙盒 | `scripts/eval/extract_replay_corpus.py`、`run_eval.py`、`longitudinal.py`、`data/eval/seeds/seed_real_world_v1.json` |
| `3b4c878d` | 补齐离线绊线统计、盲审打包、统计裁决脚本与 `tests/eval/` 单测 | `scripts/eval/tripwires.py`、`make_blind_pack.py`、`score_blind.py`、`tests/eval/` |
| `d646e156` | 将 `think()` 前台温度与惩罚参数迁入 `MindV3Config`（`MIND_V3_FG_*`） | `src/companion_daemon/mind_v3/config.py`、`src/companion_daemon/mind_v3/mind_core.py` |
| `c7c4f5bf` | 评测 runner 按场景增量落盘，避免预算上限或中断丢数据 | `scripts/eval/run_eval.py` |
| `13197966` | 修复确定性缺陷与睡眠场所不变量 | `src/companion_daemon/mind_v3/memory_river.py`、`mind_core.py`、`world_engine.py` |
| `d8a115d9` | 收敛 `macro_life_horizon` 与 `life_chapters` 至 Tier-1 单点投影 | `src/companion_daemon/mind_v3/mind_core.py`、`world_engine.py`、`store.py` |
| `a4c20135` | 统一世界事件、独处余波、内心线索与睡醒心境单点路径 | `src/companion_daemon/mind_v3/mind_core.py`、`runtime.py`、`world_engine.py` |
| `76419a3a` | 废除 `recent_facts` 永久墙并统一 `asymmetric_content_covered` 可见窗去重 | `src/companion_daemon/mind_v3/memory_river.py`、`mind_core.py` |
| `6f3d4e28` | 修复审计发现的独处印象、内心线索与 Tier-1 生长线 P0 缺口 | `src/companion_daemon/mind_v3/mind_core.py`、`world_engine.py` |
| `69038c91` | 用 `VALID_LOCATION_KINDS` 与 `EmbodiedTransitionProposal` 取代关键词状态启发式 | `src/companion_daemon/mind_v3/models.py`、`world_engine.py`、`scripts/eval/longitudinal.py` |
| `c1f1a41b` | 闭环跨天事件消解、整理并发守卫与召回传导（语义门限部分后由 `3979a939` 修正） | `src/companion_daemon/mind_v3/llm_client.py`、`memory_river.py`、`mind_core.py`、`world_engine.py` |
| `be4f827c` | 对齐后台世界引擎、记账、长期整理与独处反思 Schema | `src/companion_daemon/mind_v3/mind_core.py`、`world_engine.py` |
| `26b9957f` | 清理 `deep_a` 评测中已废除的 `set_pending_inner_thoughts` 调用 | `scripts/eval/run_eval.py` |
| `61af4f19` | 在 `EmbodiedTransitionProposal.from_dict` 中过滤字符串 `"null"` / `"none"` 字面量 | `src/companion_daemon/mind_v3/models.py` |
| `c49f95f4` | 新增结构化 `home_city` 与 `normalize_home_city`，消除 `current_base_note` 子串劫持导致的秋季嘉兴瞬移 | `src/companion_daemon/mind_v3/models.py`、`world_engine.py`（实证对照：`data/eval/longitudinal/week1_hy4/day_04.md`、`week1_post_arch_hy4/day_05.md`） |
| `3979a939` | 将 `MemoryRiver` 语义召回对齐 `0.58 / 0.50` 门禁 + 分句排除，并将 `idioculture` 从前台常驻手账迁入按需召回 | `src/companion_daemon/mind_v3/memory_river.py`、`mind_core.py`（实证：`data/eval/runs/post_arch_hy4/metrics.json`） |
| `822529f7` | 在 `store.py` 抽取可见聊天窗单一边界（`select_visible_chat_messages`、`latest_sleep_reset_at`），统一对齐世界事件与具身状态去重作用域 | `src/companion_daemon/mind_v3/store.py`、`mind_core.py`、`world_engine.py` |
| `1d7acef0` | 收紧 `bookkeeper` 与 `consolidate_long_term_memory` 对 `semantic_repertoire` 与 `idioculture` 的准入标准 | `src/companion_daemon/mind_v3/mind_core.py`、`world_engine.py` |

### 2.2 运行路由决定

- `.env` 主角色配置已切回 `MIND_V3_PROVIDER=tokenhub`、`MIND_V3_TOKENHUB_MODEL=hy4`、`MIND_V3_OUTPUT_MODE=plain_tags`，保留 `GIRL_AGENT_MIND_ENGINE=v3`，并以 `.env` 与 `src/companion_daemon/mind_v3/config.py:MindV3Config` 为唯一实时真源（实证：`data/eval/runs/baseline_hy4/cost.json`、`data/eval/runs/post_arch_hy4/cost.json`）。

---

## 3. 被否决的方案及原因

1. **继续在 `parking/gemini-track-a-wave7-wip`（`a2c2e396`）上微调 `prehistory` `0.58 / 0.52 / 0.50` 浮点门槛**
   - **原因**：属于对同一类召回门槛的第 4 次参数微调，触发 `girl-agent-iteration-discipline` §4 停止规则（同一类阈值调参超过 2 次即熔断），改以先收敛上下文结构再做统一校准；该分支保留于 `parking/gemini-track-a-wave7-wip` 供对照，不合入 `main`。
2. **在 `channel_qq.py` 输出端静默吞掉表情包或拍照动作**
   - **原因**：违背 `AGENTS.md` 单一连续主体与表里一致边界；若在渠道传输层静默丢弃角色已发出的模态动作，会造成“角色以为自己发了但对方没收到”的记忆分裂。模态节奏问题应在认知与上下文供给侧治理。
3. **向 `solitary_reflect()` 注入假 QQ 聊天历史以凑 TokenHub `hy4` 隐式前缀缓存**
   - **原因**：虽然 TokenHub `hy4` 仅在 `len(messages) >= 4` 时命中隐式缓存，但 `solitary_reflect()` 是纯私密独处反思；伪造 QQ 对话消息塞入该调用会污染私密反思上下文边界，属不可接受的边界破坏。
4. **本轮直接物理删除或归档 `src/companion_daemon/world_v2/`**
   - **原因**：`tests/mind_v3/test_import_boundary.py` 实测 `mind_v3` 对 `world_v2` 的 14 条直接依赖在传递闭包下仍涉及 494 / 679 个 `world_v2` 模块；本轮改为以 AST 白名单测试锁死边界，后续再分批剥离实际依赖，避免盲目归档破坏运行。

---

## 4. 当前基线

- **代码基准提交哈希**：`1d7acef0`（本次仅追加更新 `docs/operations/architecture-map-and-scars.md` 与本交接文档，代码与测试保持与 `1d7acef0` 一致）。
- **改动预算普查（`heuristics_census.py --base baseline-2026-11-30`）**：
  - `wall_clock`：`101 -> 2`（Delta `-99`，仅保留于 `clock.py`）
  - `thresholds`：`101 -> 71`（Delta `-30`）
  - `time_windows`：`38 -> 35`（Delta `-3`）
  - `clips`：`225 -> 218`（Delta `-7`）
  - `sections`：`83 -> 82`（Delta `-1`）
- **单元测试（`1d7acef0` 实测通过）**：
  - `pytest tests/mind_v3 -q`：`121 passed`（272.61s）
  - `pytest tests/eval -q`：`9 passed`（0.20s）
  - 合计：`130 passed`
- **既有实测基线与产物路径（均为 `tokenhub/hy4` 实跑）**：
  - **结构收敛前横截面**：`data/eval/runs/baseline_hy4/`（12 场景 × `k=3`，192 轮，花销 `¥1.90337`，热入站 KV 命中 `73.3%`，`avg_bubbles_per_turn=3.68`，`median_chars_per_bubble=20`）
  - **结构收敛前 7 天沙盒**：`data/eval/longitudinal/week1_hy4/`（7 天 × 6 轮/天，花销 `¥0.841533`，存在秋季嘉兴住处误判与 `repertoire` 冗余）
  - **结构收敛后横截面（未含 `c49f95f4`–`1d7acef0` 修复）**：`data/eval/runs/post_arch_hy4/`（12 场景 × `k=3`，192 轮，花销 `¥1.941158`，热入站 KV 命中 `74.1%`，`avg_bubbles_per_turn=3.94`，`median_chars_per_bubble=21`；`tripwires.py --compare` 显示 `bubbles_per_turn_p50=4.0`、`bubbles_per_turn_p90=6.0`、`non_text_turn_rate=0.2396`）与深聊切片 `data/eval/runs/post_arch_hy4_deep/`（5 场景 × `k=3`，48 轮，花销 `¥0.417607`，热入站 KV 命中 `83.8%`）
  - **结构收敛后 7 天沙盒（未含 `c49f95f4`–`1d7acef0` 修复）**：`data/eval/longitudinal/week1_post_arch_hy4/`（7 天 × 6 轮/天，花销 `¥0.883839`，0 errors；暴露出 `mind_v3_solitary_reflection` 11 次调用 `cache_hit_pct=0.0%`、单周独处占比 `¥0.343434` 及语义召回膨胀问题）
  - **配对盲审包与结果**：`data/eval/blind/baseline_vs_post_arch_hy4/blind_pack.md`（配合 `key.json` 与 `verdicts_research.txt`，`score_blind.py` 统计有效对数 `n=29`，`post_arch_hy4` 胜 `12` / 负 `17` / 平 `7`，单侧符号检验 `p=0.8675`，未检出差异，证实阶段 2 结构减重未损伤对话质感、但尚未打破 4 泡工整陪聊惯性）
- **并行评测占位（待补录）**：
  - `data/eval/longitudinal/week1_weaned_hy4/`：`[待补录：见并行评测结果]`
  - `r7_probe_hy4` / `r7_probe_ds`：`[待补录：见并行评测结果]`

---

## 5. 未决问题与观察清单

1. **停车分支清理**：本地分支 `parking/gemini-track-a-wave7-wip`（`a2c2e396`）仍保留在仓库，待确认无须回取后执行删除或归档。
2. **`solitary_reflect` 在 TokenHub `hy4` 下的缓存降本路线**：当前单轮 `[system, user]` 在 TokenHub `hy4` 上稳定 `0.0%` 缓存命中（`week1_post_arch_hy4` 中 11 次消耗 `¥0.343434`）。后续两条合规候选路线均不伪造 QQ 历史：
   - 路线 A：利用角色自身的真实 `solitary_reflections` 日记构造原生多轮独处历史（使 `len(messages) >= 4` 命中网关隐式缓存）；
   - 路线 B：将后台纯私密 `solitary_reflect` 切换至低价模型路径，并以 T1/T3 对照验证日记质量与成本。
3. **已知 P1 非阻断观察项**（先记入观察，按 `girl-agent-iteration-discipline` 分诊后再改）：
   - **`consolidate_long_term_memory` 中 `idioculture` 全空保护**：`src/companion_daemon/mind_v3/mind_core.py` 第 4003–4008 行 `if new_idio and (user_new_count > 0 or force):` 将 `[]` 视作假值跳过更新；当后台整理显式输出 `"idioculture": []` 意图清空全部过期老梗时无法生效（需明确区分 `raw_out.get("idioculture") is not None` 与误清空保护）。
   - **2 字极短追问展开 `appearance`**：`src/companion_daemon/mind_v3/world_engine.py` 第 2372–2379 行 `_query_probes_text` 要求 `len(q_cbi & t_cbi) >= 2`；用户仅发 2 字极短追问（如“穿啥”“发型”）时 `_prehistory_content_bigrams` 最多产 1 个 bigram，无法穿透 `compact_omit_appearance` 重新展开已聊过的外观描写。
4. **本地提交积压提醒**：当前 `main` 领先 `origin/main` 212+ 个提交，阶段收尾请项目负责人尽快执行 `git push` 备份远端（Agent 不自行执行推送）。

---

## 6. 下一步（阶段 4，新会话开局）

新会话建议在补录并核对 `week1_weaned_hy4` 与 `r7_probe_hy4/ds` 结果后，围绕以下三项推进阶段 4：

1. **主攻方向 ①：打破 4 泡工整陪聊惯性，让生活重心牵动节奏**
   - **关注文件**：`src/companion_daemon/mind_v3/mind_core.py`（`build_static_character_prefix`、`_build_native_chat_history`、`<想>` 与动态上下文权重）、`src/companion_daemon/mind_v3/world_engine.py`（`render_present_world` 生活重心与占用度表达）、`src/companion_daemon/mind_v3/outreach_governor.py`。
   - **验收方式**：先对照 `week1_weaned_hy4` 与 `r7_probe_hy4/ds` 确认问题主要来自 Harness/供给侧还是底座先验（R2–R6 vs R7）；改动后跑 `scripts/eval/run_eval.py`（T1/T2，`k >= 3`）+ `scripts/eval/tripwires.py --compare`（观察 `bubbles_per_turn_p50` / 分布宽度、`low_info_silence_rate`、`non_text_turn_rate`），并通过 `make_blind_pack.py` + `score_blind.py` 满足 `girl-agent-iteration-discipline` §2.1 显著性门槛。
2. **主攻方向 ②：14 天沙盒验证跨周塑形与关系张力积累**
   - **关注文件**：`scripts/eval/longitudinal.py`（`--days 14 --turns-per-day 6`）、`src/companion_daemon/mind_v3/mind_core.py`（`consolidate_long_term_memory`）、`src/companion_daemon/mind_v3/world_engine.py`（`advance_macro_horizon`）、`src/companion_daemon/mind_v3/memory_river.py`。
   - **验收方式**：T3 跑满 14 天沙盒，逐天核查 `data/eval/longitudinal/<label>/summary.json`、`day_XX.md` 与 `dialogue_only.md` 中 `evolving_chronicle`、`semantic_repertoire`、`idioculture`、`undercurrents` 与关系张力的跨周演进，以及结构化 `home_city` 与 `MemoryRiver` 去重的稳定性。
3. **主攻方向 ③：负责人盲评与实机体验**
   - **关注文件**：`data/eval/blind/<pair>/blind_pack.md`（仅喂入原始 `dialogue_only.md`）、`scripts/eval/score_blind.py`、实机服务 `com.girl-agent.napcat`（或 `src/companion_daemon/mind_v3/cli.py` / `dashboard_ui.py`）。
   - **验收方式**：按 `girl-agent-research-and-eval` 三维度（心理学真实度、故事性与长程弧光、文学性与去文字恐怖谷）由项目负责人亲自盲评阶段 4 候选包并结合 QQ 实机对话体验定版（T4）。
