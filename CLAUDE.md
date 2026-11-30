# Girl-Agent 代码库索引

本地优先的具身虚拟伴侣项目（沈知栀 / Celia Shen），通过 QQ 私聊与用户互动。协作宗旨见 [`AGENTS.md`](AGENTS.md)（受控高随机：角色模型拥有语义与表达决定权，确定性代码只守硬边界）。

**真源优先级**（冲突时按 [`girl-agent-docs-and-session-hygiene`](.agents/skills/girl-agent-docs-and-session-hygiene/SKILL.md) §1 顺位采信）：
1. 代码 + `.env` + `configs/character.yaml`（实时运行行为唯一真源）
2. `git log` / `git diff`
3. `AGENTS.md` + `.agents/skills/`
4. `docs/operations/architecture-map-and-scars.md`（注意区分条目适用 Mind v3 还是 World V2）
5. 其余 `docs/**`（多为 World V2 时期设计或阶段证据）

---

## 架构全景：Mind v3（现行主线）与 World V2（回退 + 前史数据源）

- **Mind v3**（`src/companion_daemon/mind_v3/`，截至 2026-11-30 为现行生产引擎）：通过 `.env` 中 `GIRL_AGENT_MIND_ENGINE=v3` 激活。采用“连续时间三环心智模型”：Ring 1 心智内核与记忆河（`MindCore`、`MemoryRiver`、`UnifiedLLMClient`）、Ring 2 独立外部世界（`WorldEngine`、`ExternalFeedsClient`）、Ring 3 具身渠道与协调调度（`MindV3Runtime`、`QQChannelPlugin`、`OutreachGovernor`、`MediaPlugin`、`interactions`、`MindV3Store`）。可写生产库为 `data/mind_v3.sqlite`（8 张业务表 + `kv_state`）。
- **World V2**（`src/companion_daemon/world_v2/`）：**回退引擎 + 20 年前史数据源**。当 `GIRL_AGENT_MIND_ENGINE` 非 `v3` 时，`napcat_cli.py` 回退至 `world_v2/qq_c2c_onebot_app.py`（可写库 `data/companion.epoch2.sqlite`）；HTTP 全量服务 `companion-daemon`（`app.py`，8765 端口）及 `companion-sim` 也留在 v2 体系。v3 运行模式下，`data/companion.epoch2.sqlite` 严格以 `?mode=ro` 只读供应 20 年前史文档与 1024 维 `bge-m3` 向量；同时 `mind_v3` 暂通过受控白名单直接复用 14 处 `world_v2` 媒体/卫生/回填模块（传递闭包涉及 494/679 个 v2 模块，暂不物理归档，由 `tests/mind_v3/test_import_boundary.py` 防止新增依赖）。

---

## 入口与命令

### 生产与本地服务入口
| 入口 | 模块 / 脚本 | 说明 |
|---|---|---|
| 生产 LaunchAgent | `com.girl-agent.napcat` → `run-production-napcat.sh` → `companion_daemon.napcat_cli` | 端口 `8787`；读 `.env` 的 `GIRL_AGENT_MIND_ENGINE=v3` 路由 `create_mind_v3_app` |
| `companion-napcat` / `scripts/run_napcat_adapter.sh` | `companion_daemon.napcat_cli:main` | QQ 小号 NapCat (OneBot v11) 入口（受 `QQOutboundOwnerLease` 单实例锁保护） |
| `companion-onebot` / `scripts/run_onebot_adapter.sh` | `companion_daemon.napcat_cli:onebot_main` | 通用 OneBot v11 入口 |
| `python -m companion_daemon.mind_v3.cli` | `mind_v3/cli.py` | 独立 Mind v3 FastAPI 服务（支持 `--provider`、`--db-path`、`--no-scheduler`） |
| `companion-daemon` / `scripts/run_daemon.sh` | `companion_daemon.app:main` | World V2 HTTP/Dashboard 服务（端口 `8765`，非当前 QQ 生产主线） |
| `companion-sim` / `companion-world-v2-*` | `cli.py` / `world_v2/*_cli.py` | World V2 离线模拟与评估入口 |

### Mind v3 HTTP 路由（`mind_v3/app.py:create_mind_v3_app`）
- `POST /onebot/event` — 校验 `onebot_event_token`，快速忽略 `meta_event` 与群消息，调用 `MindV3Runtime.ingest_onebot_event` 非阻塞入队
- `GET /health` — `MindV3Runtime.health_snapshot()`（引擎、主/后台模型、输出模式、待记账轮数、调度器状态、24h 用量、`outreach_governor`、`embodied`）
- 以下路由严格限本机回环（`_require_loopback`：`127.0.0.1` / `::1` / `localhost` / `testclient`）：
  - `GET /dashboard` — Mind v3 单页观察面板 HTML（`dashboard_ui.py:render_mind_v3_dashboard_html`）
  - `GET /mind-v3/dashboard/data` — `MindV3Runtime.dashboard_snapshot()`（生物阶段、近期 `<想>`+气泡、宏观主线、生活照、语音、交互、7 日分项费用）
  - `GET /mind-v3/snapshot` — `MindV3Runtime.state_snapshot()`（手账、具身、近期消息、世界事件、NPC、待唤醒列表）
  - `POST /mind-v3/interactions`、`/mind-v3/interactions/{id}/deliver`、`/receive` — 双向现实交互（转账、外卖、邮递、自定义事件）
  - `GET /mind-v3/media/{asset_id}` & `/mind-v3/voice/{filename}` — 本地媒体与语音文件只读访问

### LoRA 视觉资产脚本（保留勿删）
`scripts/` 下的 `celia_v3` / `.cmd` / `.ps1` / `train_celia_*` 是角色身份 LoRA 训练流水线，对应根目录下未跟踪的 `Celia.safetensors`（Krea2 DiT，Civitai AIR `urn:air:krea2:lora:civitai:2868686@3240992`）；`scripts/inspect_local_celia_loras.py` 与 `scripts/upload_celia_krea2_lora.py` 为同链只读盘点与上传工具，不要当无关脚本删除。

---

## Mind v3 核心管线与模块地图

### 入站与异步唤醒主流程
1. **入站接收与聚合**：NapCat 推送 `POST /onebot/event` → `QQChannelPlugin.parse_onebot_event()` 解析文本/图片/语音/B 站卡片/戳一戳/撤回 → `MindV3Runtime.ingest_onebot_event()` 写库 `messages` 后按物理状态分流：
   - 活跃期或刚回复窗口内走防抖聚合 `_coalesce_and_dispatch()`；
   - 睡眠或高专注（`activity_absorption`）时入 `kv_state["pending_sensory_inbox"]`，由 5s `_scheduler_loop` 调用 `poll_sensory_inbox()` → `OutreachGovernor.evaluate_sensory_arrival()` 按连续渗透压决定何时“拿起手机看见消息”。
   - 生成期间如用户新发气泡，`_ingress_epoch` 递增并在发送前抢占丢弃过期回复、回滚中止轮次的 `active_inner_thread`。
2. **上下文组装与思考**：`MindV3Runtime.handle_inbound_burst()` 加载 `MediaPlugin` 富媒体（直传多模态图片、转写语音、解析 B 站/转发/文件）与 `compute_stimulus_salience`（VAN 突显度熔断）→ `WorldEngine.render_present_world(compact_inbound=True)` + `QQChannelPlugin.render_sensory_feed()` → `MindCore.think()`。
   - 若返回 `web_search_query`，由 `MediaPlugin.search_web()`（最多 1 次重入，保留至多 1600 字）后再次调用 `MindCore.think()`。
3. **投递与后台异步记账**：
   - `QQChannelPlugin.deliver_action()` 执行贴表情、120s 窗口内撤回、拍一拍、BV 号真实性校验、90s 去重及分泡延迟打字投递（`_compute_bubble_cadence_delays`），并同步更新 `shared_with_user`。
   - **Bookkeeper（零阻塞后台归档）**：在 `plain_tags` 模式下，`_enqueue_bookkeep_turn()` 缓冲刚结束的轮次（含 `<想>` 独白、发出消息与非文字动作），按 `MindV3Config.bookkeeper_debounce_seconds` / `bookkeeper_max_pending_turns` 聚合后触发 `flush_bookkeeper_now()` → `MindCore.bookkeep_turns()`（单飞锁 + Cold-Writer 严格 JSON，温度以 `mind_core.py:MindCore.bookkeep_turns` 为准），更新 `LivingNotebook`、`affect_delta`、`life_intention`、余波唤醒（`aftermath_seconds` / `afterglow`）、单向活词及 TTT `semantic_takeaway`。
4. **独立世界与内生触发**：
   - `MindV3Runtime.run_world_tick()`（周期以 `MindV3Config.world_tick_interval_seconds` 为准）：推进 `WorldEngine.tick()`（Open-Meteo 天气、Borbély 精力/昼夜节律、睡眠门控公开流、Cold-Writer 产出 `ambient`/`causal` 事件与 NPC 变更、必要时 `advance_macro_horizon()`）；唤醒后触发睡醒稳态重置并排空过夜未读消息；真实 `causal` 事件优先送入 `solitary_reflect()` 纯私密第一人称消化。
   - `MindV3Runtime.run_organic_triggers()`（周期以 `MindV3Config.organic_trigger_interval_seconds` 为准）：触发 `consolidate_long_term_memory()` 慢周期整合、晨醒节点、前瞻倒计时、被动信息流 6D CCRT 触景生情、深夜困意收尾、热聊骤停 `hot_lull`、长期沉默反刍与状态驱动独处反思 `solitary_reflect()`。

### 各核心模块职责
| 模块（`src/companion_daemon/mind_v3/`） | 核心符号与职责 |
|---|---|
| `config.py` | `MindV3Config`、`load_mind_v3_config`：解析 `MIND_V3_*` 与公共 `Settings`，定义主供应商/输出模式/库路径/防抖与轮询间隔 |
| `models.py` | `ChatMessage`、`WorldEvent`、`EpisodicMemory`、`NPCProfile`、`EmbodiedState`、`LivingNotebook`、`ScheduledWake`、`MindAction`、`CallTelemetry`（全量 CST `Asia/Shanghai`） |
| `store.py` | `MindV3Store`：管理 `data/mind_v3.sqlite` 8 张表（`messages`、`world_events`、`episodic_memories`、`npcs`、`living_notebook`、`scheduled_wakes`、`media_assets`、`model_usage`）及 `kv_state` |
| `mind_core.py` | `MindCore`：Tier-0 不可变前缀（`build_static_character_prefix`）+ Tier-1 慢成长（`render_evolving_chronicle` / `render_macro_horizon_tier1`）；`think()`、`bookkeep_turns()`、`consolidate_long_term_memory()`、`solitary_reflect()`、VAN 熔断 `compute_stimulus_salience`、`<想>/<说>` 解析器 `parse_plain_tag_action` |
| `world_engine.py` | `WorldEngine`：Borbély 精力（`compute_borbely_energy`）、情绪底噪衰减（`decay_core_affect`）、确定性人生阶段（`compute_biographical_stage`）、`tick()`、`advance_macro_horizon()`、`render_present_world()` |
| `memory_river.py` | `MemoryRiver`：`?mode=ro` 装载 `companion.epoch2.sqlite` 前史与 1024 维 `bge-m3` 向量；`spontaneous_recall()`（6D CCRT + BGE + 词法 + Ebbinghaus 衰减）、TTT `add_semantic_repertoire()`、`detect_prior_knowledge_mismatch()`、`detect_organic_resonance()`、`prospective_trigger_candidates()` |
| `llm_client.py` | `UnifiedLLMClient`：适配 `openrouter`（双断点缓存）、`deepseek`、`tokenhub`（`hy4` 温度封顶）、`gemini`；`T > 1.05` `top_p` 护栏（`_resolve_top_p`）；成本估算 `estimate_cost_cny` |
| `channel_qq.py` | `QQChannelPlugin`：OneBot v11 收发解析、时间线与 `Fuzzy-Trace` 折叠（`render_sensory_feed`）、多泡节奏延迟（`_compute_bubble_cadence_delays`）、120s 撤回、BV 号真实性校验 |
| `outreach_governor.py` | `OutreachGovernor`：仅调控自动后台唤醒（4 级优先级、3h 半衰期社交压力、2 阶段 Attention Afterglow 与连续物理感官到达阻尼） |
| `media_plugin.py` | `MediaPlugin`：表情包金库、豆包 Seed-ICL 2.0 语音、联网搜索、生活照生成、B 站与富附件理解（复用部分 `world_v2` 工具） |
| `external_feeds.py` | `ExternalFeedsClient`：Open-Meteo 上海天气缓存与睡眠门控公开流（B 站热门、豆瓣书评/热映电影、知乎日报、中新文化 RSS） |
| `interactions.py` | 双向现实交互（`transfer`、`instant_delivery`、`counterpart_parcel`、`custom`、`companion_parcel`），提交客观 `causal` 事件与 `unknown_boundary` |
| `entropy_observer.py` & `living_lexicon.py` | 0ms 低信息熵观察器（带情感/关系三重豁免）与单向活词采集（仅接收 `"feed"` / `"user"`） |
| `dashboard_ui.py` & `critic_audit.py` | 本地回环 Dashboard HTML 渲染与 48h 零成本健康检查 / AI Human-Life Critic CLI |

---

## 配置与关键边界

### 实时配置说明（以 `.env` 与 `mind_v3/config.py` 为准）
- **引擎与主路由**：`GIRL_AGENT_MIND_ENGINE`、`MIND_V3_PROVIDER`（`openrouter` / `deepseek` / `tokenhub` / `gemini`）、`MIND_V3_OUTPUT_MODE`（`plain_tags` / `json`）。
- **后台 Cold-Writer 分流**：`MindV3Runtime.__init__` 在 `primary_provider` 为 `openrouter` 或 `tokenhub` 且存在 `DEEPSEEK_API_KEY` 时，自动将 `background_llm`（供 `bookkeeper`、`consolidate_long_term_memory`、`WorldEngine` 使用）切至 `deepseek`；具体路由以 `src/companion_daemon/mind_v3/runtime.py:MindV3Runtime.__init__` 为准。
- **采样温度与惩罚参数**：Mind v3 前台表达温度（`fg_temp` 等）、`frequency_penalty`/`presence_penalty` 及后台写入器温度目前在 `src/companion_daemon/mind_v3/mind_core.py` 与 `world_engine.py` 源码中按供应商/域设定（不读取 `.env`）；`top_p` 保护阈值见 `mind_v3/llm_client.py:_resolve_top_p`。World V2 回退路径模型与温度以 `.env` `WORLD_V2_CHARACTER_*` 及 `src/companion_daemon/config.py:Settings` / `src/companion_daemon/llm.py` 为准。

### 运行与操作红线
- **只读排查生产库**：`com.girl-agent.napcat` 运行期间，排查 `data/mind_v3.sqlite` 与 `data/companion.epoch2.sqlite` **必须加 `?mode=ro`**，严禁外部脚本创建可写连接抢锁。
- **禁止擅动线上状态**：未经明确指令，不改 `.env`、不启停 `com.girl-agent.napcat`、不执行 `git push`、不触碰根目录未跟踪个人文件（如 `真题练习7.31.m4a`）。
- **World V2 依赖守门**：`tests/mind_v3/test_import_boundary.py` 锁定 `mind_v3/*.py` 对 `world_v2` 的直接 import 白名单；修改或新增跨边界依赖前必须先讨论。

---

## 测试、审计与日常自检

- **Mind v3 单元测试**：
  - `.venv/bin/python -m pytest tests/mind_v3/ -q -p no:cacheprovider`
  - 依赖边界专项：`.venv/bin/python -m pytest tests/mind_v3/test_import_boundary.py -q -p no:cacheprovider`
- **Mind v3 运行库审计与长程基准**：
  - 机械健康检查（零 LLM 成本）：`.venv/bin/python -m companion_daemon.mind_v3.critic_audit`
  - 90 天动态仿真基准（使用临时库，不污染生产库）：`scripts/bench_mind_v3_90day.py`
- **World V2 与全量回归**：
  - `uv run python scripts/test_fast.py --tier smoke|character|host|full`
  - World V2 只读诊断：`scripts/chat_with_world_v2.py`、`scripts/inspect_current_mind.py`、`scripts/audit_context_truth.py`
- **开工 / 收尾漂移自检**：运行 `.agents/skills/girl-agent-docs-and-session-hygiene/SKILL.md` §4 的三组核对命令。

---

## 文档指引

- **现行最高规范**：`AGENTS.md`、`.agents/skills/`
- **现行真源地图与血泪坑**：`docs/operations/architecture-map-and-scars.md`（必读，分清 v3 与 v2）
- **协作与线上排查习惯**：`docs/operations/collaboration-and-operation-habits.md`
- **活人感北极星验收清单**：`docs/roadmap/living-presence-north-star.md`
- **架构原则 ADR-0010**：`docs/adr/0010-controlled-high-variance-character-agency.md`
- **历史/回退参考（World V2）**：`CONTEXT.md`、`docs/design/girl-agent-design-intent.md`、`docs/design/harness-restructure-execution-plan.md` 及 `docs/` 根目录下标注了历史警示的旧计划/修复文档
