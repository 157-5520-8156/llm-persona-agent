# Girl Agent — Mind v3

**以连续时间三环心智架构（Mind v3）为核心的本地优先具身虚拟伴侣引擎（角色：沈知栀 / Celia Shen）。**

本项目遵循 [`AGENTS.md`](AGENTS.md) 确立的“受控高随机”原则：角色模型拥有动机、态度、情绪表达、措辞、节奏、追问、主动联系与保持沉默的决定权；确定性代码只负责客观世界推进、隐私与双向信息差（ToM）边界、物理时钟与传输幂等。

截至 2026-11-30，生产路径通过 `.env` 中的 `GIRL_AGENT_MIND_ENGINE=v3` 运行 **Mind v3**（[`src/companion_daemon/mind_v3/`](src/companion_daemon/mind_v3/)）；**World V2**（[`src/companion_daemon/world_v2/`](src/companion_daemon/world_v2/)）保留为**回退引擎 + 20 年前史只读数据源**（`data/companion.epoch2.sqlite`）。

---

## 一、 三环心智架构（Mind v3）

```mermaid
flowchart TD
    subgraph Ring3["Ring 3: 渠道具身与异步调度 (channel_qq / runtime / outreach_governor / media_plugin)"]
        QQ["QQ OneBot v11 入站消息 / 语音 / 表情包 / 卡片 / 撤回"]
        RT["MindV3Runtime: 聚合与插话抢占 + 5s 调度环 + 感官到达阻尼"]
        Out["QQChannelPlugin: 拇指打字节奏 + 引用/贴表情/撤回/语音/生活照"]
        QQ --> RT
    end

    subgraph Ring2["Ring 2: 独立外部世界 (world_engine / external_feeds)"]
        Feeds["ExternalFeedsClient: 上海天气 + B站/豆瓣/知乎/文化RSS (睡眠门控)"]
        WE["WorldEngine: Borbély 精力 + 昼夜节律 + 生物阶段时钟 + ambient/causal 事件 + NPC"]
        Feeds --> WE
    end

    subgraph Ring1["Ring 1: 连续心智内核与记忆河 (mind_core / memory_river / llm_client)"]
        MR["MemoryRiver: 20年前史(只读 epoch2) + 6D CCRT + BGE-M3 + TTT 语义化沉淀"]
        MC["MindCore: Tier-0/Tier-1 KV 前缀 + think() (&lt;想&gt;/&lt;说&gt;) + 异步 bookkeeper"]
        Store["MindV3Store (data/mind_v3.sqlite, 8 表 + kv_state)"]
        WE --> MC
        MR <--> MC
        MC <--> Store
    end

    RT --> MC
    MC --> Out
    MC -. "防抖异步 JSON (0ms 阻塞)" .-> BK["bookkeep_turns / consolidate / solitary_reflect"]
    BK --> Store
```

### 1. 入口与运行调度（`napcat_cli.py` / `app.py` / `runtime.py`）
- **生产路由入口**：[`src/companion_daemon/napcat_cli.py`](src/companion_daemon/napcat_cli.py) 中的 `create_app()` 检查 `.env` 的 `GIRL_AGENT_MIND_ENGINE`；为 `v3` 时直接挂载 [`mind_v3/app.py`](src/companion_daemon/mind_v3/app.py) 的 `create_mind_v3_app()`（默认监听 `127.0.0.1:8787`）。独立服务入口见 [`mind_v3/cli.py`](src/companion_daemon/mind_v3/cli.py)。
- **HTTP 接口**：`POST /onebot/event` 校验事件令牌后非阻塞入队（忽略群聊与心跳）；`GET /health` 返回运行态、模型、缓存与调度摘要；本地回环（`127.0.0.1` / `localhost`）提供 `GET /dashboard`、`/mind-v3/snapshot`、`/mind-v3/dashboard/data`、`/mind-v3/interactions`（双向现实交互如转账/外卖/包裹）及媒体/语音只读路由。
- **异步调度协调**：[`MindV3Runtime`](src/companion_daemon/mind_v3/runtime.py) 协调入站多气泡聚合与生成期插话抢占（`_ingress_epoch`）、连续物理感官到达（`poll_sensory_inbox`）、5 秒主循环 `_scheduler_loop`（推进 `run_world_tick`、`run_organic_triggers`、`process_due_wakes`）及启动断线 QQ 历史回补（`backfill_missed_qq_messages`）。

### 2. Ring 1 — 连续心智内核与后台异步记账（`MindCore` & `bookkeeper`）
- **`MindCore`**（[`src/companion_daemon/mind_v3/mind_core.py`](src/companion_daemon/mind_v3/mind_core.py)）：
  - **双层 KV-Cache 前缀**：Tier-0 不可变前缀（`build_static_character_prefix`，由 `configs/character.yaml`、`MemoryRiver.core_life_atlas` 九大 20 年因果弧与动作/格式合同构成）+ Tier-1 慢周期成长续篇（`render_evolving_chronicle`）与跨周/跨月主线（`render_macro_horizon_tier1`）。
  - **前台思考 `think()`**：在 `plain_tags` 模式下输出纯中文 `<想>...</想>`、`<说>...</说>` 与 `[标签]` 动作（同步支持 `json` 模式 `parse_mind_action`），并在兼容供应商上使用按块锚定的原生多轮历史（`_build_native_chat_history`）。配合 VAN 突显度熔断（`compute_stimulus_salience`）、0ms 低熵观察（[`entropy_observer.py`](src/companion_daemon/mind_v3/entropy_observer.py)）、单向活词土壤（[`living_lexicon.py`](src/companion_daemon/mind_v3/living_lexicon.py)）与统计重复/节奏觉察组织当轮感知上下文。
- **后台异步 `bookkeeper` 与慢变量整理**：
  - `plain_tags` 前台不等待结构化写库：`MindV3Runtime._enqueue_bookkeep_turn()` 收集每轮对话与未发出的 `<想>` 独白，按防抖参数聚合后由 `MindCore.bookkeep_turns()` 调用独立 Cold-Writer（`bookkeeper_llm`）输出严格 JSON，异步更新 `LivingNotebook`、`affect_delta`、现实行动意图、`aftermath_seconds` / `afterglow`、单向活词（仅采纳对方原话）与 TTT 个人观点沉淀（`semantic_takeaway`）。
  - 另有慢周期 `consolidate_long_term_memory()` 统一回顾现实经历、独处、NPC、文化见闻与聊天记录以更新 Tier-1 成长续篇；重大现实 `causal` 事件先经纯私密 `solitary_reflect()`（零 `<说>` 通道）消化，仅当自主产生 `[想找他]` 时才触发外呼考量。
- **`UnifiedLLMClient`**（[`src/companion_daemon/mind_v3/llm_client.py`](src/companion_daemon/mind_v3/llm_client.py)）：统一支持 `openrouter`（双断点 `cache_control`）、`deepseek`、`tokenhub`、`gemini`，内置高温 `top_p` 护栏（阈值以 `llm_client.py:_resolve_top_p` 为准），并将每次调用的 token、缓存命中与人民币估算成本写入 `MindV3Store`。

### 3. Ring 1 — 自传体记忆河（`MemoryRiver`）
- [`MemoryRiver`](src/companion_daemon/mind_v3/memory_river.py) 以只读 URI（`?mode=ro`）读取 World V2 账本 `data/companion.epoch2.sqlite` 中的 `world_v2_recall_documents` 与 `world_recall_embedding_cache`（1024 维 `bge-m3` 向量），并结合 `autobiographical_traces` 挂载 20 年成长记忆与补充段落。
- `spontaneous_recall()` 融合 6 维 CCRT 共鸣、本地 `bge-m3` 向量相似度、CJK 2-gram 与 Ebbinghaus 三级时间衰减；`add_semantic_repertoire()` 负责剥离时空外壳的 TTT 个人语料沉淀与旧观点覆盖；`detect_prior_knowledge_mismatch()` 与 `prospective_trigger_candidates()` / `detect_organic_resonance()` 负责双向信息差校验与触景生情触发。

### 4. Ring 2 — 独立外部世界（`WorldEngine` & `ExternalFeedsClient`）
- [`WorldEngine`](src/companion_daemon/mind_v3/world_engine.py) 独立推演客观现实与 `EmbodiedState`：包含 Borbély 双进程精力模型（`compute_borbely_energy`）、昼夜节律与睡眠稳态、确定性上海人生阶段时钟（`compute_biographical_stage`）、带 `unknown_boundary` 的 `causal` / `ambient` 事件、核心与动态 NPC 演化、`advance_macro_horizon()` 宏观生活主线，以及 `render_present_world()`（入站压缩与过时场景隔离）。
- [`ExternalFeedsClient`](src/companion_daemon/mind_v3/external_feeds.py) 拉取 Open-Meteo 上海天气（带缓存）及睡眠门控公开文化/生活流（B 站热门、豆瓣书评与热映电影、知乎日报、中新文化 RSS，强制 7 天内新鲜度）。

### 5. Ring 3 — QQ 具身渠道、唤醒治理与持久化（`channel_qq` / `OutreachGovernor` / `MediaPlugin` / `MindV3Store`）
- [`QQChannelPlugin`](src/companion_daemon/mind_v3/channel_qq.py)：OneBot v11 私聊解析与投递，按北京时间渲染带自然时间隔断和 `Fuzzy-Trace` 折叠的窗口记录（`render_sensory_feed`）；发送时计算多气泡打字节奏延迟（`_compute_bubble_cadence_delays`）、校验出站 B 站 BV 号、执行 QQ 120 秒撤回窗口与引用回复。
- [`OutreachGovernor`](src/companion_daemon/mind_v3/outreach_governor.py)：仅约束自动后台唤醒（4 级优先级、半衰期 3 小时指数衰减社交压力、2 阶段 Attention Afterglow 及连续感官渗透），绝不拦截活跃回复。
- [`MediaPlugin`](src/companion_daemon/mind_v3/media_plugin.py)：负责表情包金库、豆包 Seed-ICL 2.0 语音、联网搜索、生活照生成及入站语音/B 站/富附件解析（部分能力复用 `world_v2` 工具模块）。
- [`MindV3Store`](src/companion_daemon/mind_v3/store.py)：将 Mind v3 全部运行时状态持久化至单一轻量 SQLite WAL 库 `data/mind_v3.sqlite`（8 张业务表 + `kv_state`）。

### 6. World V2 的定位（回退引擎 + 前史数据源）
- **回退引擎**：将 `.env` 中 `GIRL_AGENT_MIND_ENGINE` 设为 `v2`（或移除）时，`napcat_cli.py` 回退至 `world_v2/qq_c2c_onebot_app.py`（写入 `data/companion.epoch2.sqlite`）；`companion-daemon`（`app.py`，8765 端口）与 `companion-sim` 也属于 World V2。
- **前史数据源与临时代码依赖**：Mind v3 运行时只读消费 `data/companion.epoch2.sqlite` 的 20 年前史与 BGE 向量，并通过受控白名单直接复用少数 `world_v2` 媒体/卫生工具模块（由 [`tests/mind_v3/test_import_boundary.py`](tests/mind_v3/test_import_boundary.py) 守门防止新增依赖）。

---

## 二、 快速开始与配置

### 环境要求
- Python 3.12+ 与 [`uv`](https://docs.astral.sh/uv/)（固定虚拟环境 `.venv`）

```bash
uv sync
```

### 核心配置（`.env` + `configs/character.yaml`）
配置结构见 [`src/companion_daemon/mind_v3/config.py`](src/companion_daemon/mind_v3/config.py)（`load_mind_v3_config`）与 [`src/companion_daemon/config.py`](src/companion_daemon/config.py)：
- **引擎开关**：`GIRL_AGENT_MIND_ENGINE=v3`
- **主角色路由与格式**：`MIND_V3_PROVIDER`（支持 `openrouter` / `deepseek` / `tokenhub` / `gemini`）、`MIND_V3_OUTPUT_MODE`（`plain_tags` / `json`）、对应 API Key 与可选模型覆写（`MIND_V3_OPENROUTER_MODEL`、`MIND_V3_DEEPSEEK_MODEL`、`MIND_V3_TOKENHUB_MODEL`、`MIND_V3_GEMINI_MODEL`、`MIND_V3_*_REASONING_EFFORT`、`MIND_V3_BOOKKEEPER_DEBOUNCE_SECONDS`）。
  - 当 `MIND_V3_PROVIDER` 为 `openrouter` 或 `tokenhub` 且配置了 `DEEPSEEK_API_KEY` 时，`MindV3Runtime` 自动将后台 `bookkeeper` 与 `WorldEngine` 分流至 `deepseek`（见 [`runtime.py`](src/companion_daemon/mind_v3/runtime.py)）。
  - 注：当前 Mind v3 各路径的采样温度与惩罚参数位于 [`mind_core.py`](src/companion_daemon/mind_v3/mind_core.py) 与 [`world_engine.py`](src/companion_daemon/mind_v3/world_engine.py) 源码中，不从 `.env` 读取。
- **数据库路径**：`MIND_V3_DB_PATH`（默认 `data/mind_v3.sqlite`，可写）、`MIND_V3_PREHISTORY_DB_PATH`（默认 `data/companion.epoch2.sqlite`，严格只读）。
- **QQ OneBot / NapCat 与本地 Embedding**：`QQ_ADAPTER=napcat`、`NAPCAT_API_URL`、`NAPCAT_ACCESS_TOKEN`、`NAPCAT_EVENT_TOKEN`、`NAPCAT_ALLOWED_PRIVATE_USER_IDS`；本机向量服务 `WORLD_V2_RECALL_EMBEDDING_BASE_URL` / `WORLD_V2_RECALL_EMBEDDING_MODEL`（默认 `http://127.0.0.1:8190/v1` / `bge-m3`）。
- **World V2 回退配置**：`WORLD_V2_CHARACTER_PROVIDER`、`WORLD_V2_CHARACTER_MODEL`、`WORLD_V2_CHARACTER_TEMPERATURE` 等。

### 启动服务与 Dashboard
```bash
# 通过 NapCat / OneBot 统一生产入口启动（根据 GIRL_AGENT_MIND_ENGINE=v3 路由 Mind v3）
scripts/run_napcat_adapter.sh

# 通用 OneBot v11 入口
scripts/run_onebot_adapter.sh

# 或直接启动独立 Mind v3 FastAPI 服务
.venv/bin/python -m companion_daemon.mind_v3.cli --host 127.0.0.1 --port 8787
```

本地回环访问 Mind v3 Dashboard（需通过 `127.0.0.1` / `localhost` 访问）：
```bash
open http://127.0.0.1:8787/dashboard
```
详细 NapCat 接线步骤见 [`docs/napcat-setup.md`](docs/napcat-setup.md)。

### 测试与健康体检
```bash
# Mind v3 全部单元测试（含 World V2 依赖边界守门）
.venv/bin/python -m pytest tests/mind_v3/ -q -p no:cacheprovider

# Mind v3 运行库零成本机械健康/成本审计（可加 --run-ai-critic 运行 48h 评价）
.venv/bin/python -m companion_daemon.mind_v3.critic_audit

# 完整全量回归（涵盖 mind_v3、world_v2 与顶层适配测试）
uv run python scripts/test_fast.py --tier full
```

---

## 三、 核心文档与协作索引

开始修改代码或排查线上问题前，请先阅读：

- [`AGENTS.md`](AGENTS.md)：协作宗旨、双引擎边界、温度分域与“角色决定 vs. 系统硬边界”最高准则。
- [`CLAUDE.md`](CLAUDE.md)：面向 AI Agent 的 Mind v3 代码库地图、路由、脚本与不变量索引。
- [`docs/operations/architecture-map-and-scars.md`](docs/operations/architecture-map-and-scars.md)：1 页真源地图（含 v3 现行真源 + v2 回退索引）与历史血泪坑清单。
- [`docs/operations/collaboration-and-operation-habits.md`](docs/operations/collaboration-and-operation-habits.md)：工程协作习惯、线上只读排障与迭代流程。
- [`docs/roadmap/living-presence-north-star.md`](docs/roadmap/living-presence-north-star.md)：活人感北极星验收清单。
- [`docs/adr/0010-controlled-high-variance-character-agency.md`](docs/adr/0010-controlled-high-variance-character-agency.md)：ADR-0010 受控高随机与角色完全自治架构决议。
- [`.agents/skills/`](.agents/skills/)：本仓库去抽象化工程技能（含 `girl-agent-docs-and-session-hygiene`、`girl-agent-iteration-discipline`、`girl-agent-harness-governance` 等）。
