# Girl-Agent 1 页真源地图与血泪坑清单（Architecture Map & Scars）

> 给所有接手本仓库的 Agent（Gemini / Claude / Codex）：**开工前先读完这一页**，避免反复忘记已有设计或重踩历史血坑。

---

## 一、大设计改动前必问三件事（第一铁律）

动任何核心架构或字段顺序前，必须先查 `git log` 并回答：
1. **当时为什么要这么设计？**（它在防什么坑、保什么不变量？）
2. **它当初是为了解决什么真实问题？**
3. **现在改掉它，会不会把老坑重新挖出来或引入新的副作用？**

---

## 二、血泪坑与不可动红线清单（Scars & Non-Negotiable Invariants）

1. **`my_state` / `my_stance` 必须前置在 `messages` 之前（严禁调换顺序）**
   - **原因**：前置 `my_state` 与 `my_stance` 撑起了角色的“表里空间”（先形成第一人称真实体感与水下分寸，再决定说不说、沉默、嘴硬或直说）。历史上调换顺序曾破坏表里一致与真实沉默决策。
2. **严禁写静态 `speech_examples` 或 `style_rules` 话术脚本**
   - **原因**：`configs/character.yaml` 保持 `speech_examples: []`、`style_rules: []`。静态示例即使写得与剧情无关，也会导致模型反复套用复读、语言坍缩。
3. **严禁堆砌禁词表、正则改写或 `if/else` 行为规则**
   - **原因**：否定指令会触发“粉红大象”反效果（越禁越说），且违背 `AGENTS.md` 角色自主原则；自愈与去重复必须用纯统计/注意力机制（如 `fuzzy_trace_hygiene.py`）。
4. **保持 100% 模型无关的 Harness——不训定制 LoRA、不绑死冷门第三方采样代理**
   - **原因**：新底座迭代很快，训练 LoRA 成本高且锁死单代权重，第三方代理易涨价且不稳。所有核心生命力机制（离线慢变量、统一两段一闪念、自愈语境、注意力衰减、外部感知原汁）必须在纯 Harness 层工作，换底座即可无缝继承。
5. **已证伪/已定边界的历史尝试（勿重复做功）**
   - **单轮 36k JSON 改“原生多轮 `user/assistant` 聊天尾”**：已在 `deepseek-chat (T=1.05)` 上做过同条件 A/B 对照，虽可保持 `96.5%` KV 缓存，但未能消除 DeepSeek 权重层的三段式与修辞指纹，性价比极低，暂不重做输入流形大改。
   - **跨家族轻模型 Best-of-N 盲选（GLM / 1.7B）**：增加端到端回复延迟与调用成本，且轻量裁判易偏好“安全平淡”回复，已否决。
   - **DeepSeek `frequency_penalty` / `presence_penalty`**：官方 API 已明确废弃且忽略（no-op）；去重复依赖上下文侧 Fuzzy-Trace 自愈与 Pass 1 尾部采样指数。
   - **跨模型“脑嘴分离” / `decoupled_replyer`（如弱上下文角色模型替主脑改写台词）**：碎片上下文破坏单一连续主体统一性，高博弈分寸与措辞不可拆分，且增加延迟与成本，已否决；坚持“单一完整连续主体”。
   - **`style_memory.py` 自产自销句库（`enable_self_style_anchors`）**：1v1 私聊中将模型自身历史回复重新喂回上下文会形成自我 slop 回声室与串戏，已显式关闭（`enable_self_style_anchors=False`）。
   - **`WORLD_V2_NL_FIRST_INBOUND_ENABLED`**：不仅旧版另拼 Pass 2 导致缓存崩塌，连**同前缀 `[sys, user, assistant, user]` 复用的 `nl_first`** 也已在真实 `epoch2` 9 轮同条件 A/B 中证伪——DeepSeek 上 Pass 2 仅命中 `41.6%–61.7%` KV 缓存（vs `slim4 + unified_pre_impulse` Pass 2 `98.8%–99.3%`），单轮成本高出 +123%（9 轮 `¥0.2287` vs `¥0.1024`），且在纯文本模式出现 Markdown 项目符号泄漏与更差控制力。`.env` 保持 `false`，主干专注 `slim4 + unified_pre_impulse`。
   - **高温采样 `top_p=0.92` 中文长尾乱码坑**：实证对比 `top_p=0.92` / `0.85` / `0.78`（均在 `T=1.2`）确认乱码并非由 JSON 转义引起（纯文本 `nl_first` 同样 ~35% 乱码），而是 `T=1.2 + top_p=0.92` 尾部过宽所致；`llm.py` 在 `T > 1.05` 时收紧至 `top_p=0.78` 可在保留 `T=1.2` 活人高随机的同时把语义级乱词压至 `0%`。
   - **`epistemic_prior_knowledge_mismatch` 过敏感误报坑**：旧版对包含内部虚词的 4-gram（如“钱的淀粉”）与纯第一人称自述/引号转述（“驿站”“胶片”“温柔”）无条件触发信息差提醒，导致角色频繁误判对方偷窥隐私；已改为剥离第三人称引号、禁止 3/4-gram 内部夹带虚词、要求分句级针对性探询才触发。
   - **Pass 1 `tone_feel` RSA 语气判别槽位（已证伪）**：30 轮离线对照实验证明对常见公文/阴阳怪气 DeepSeek 原生可察觉（额外槽位冗余），而对底座自身默认腔调（如“这条我认”）同样盲视；有效方案是零成本纯统计个人写印偏移 `writeprint_v2`（`counterpart_rhythm_contrast.py`，捕捉平时极少打句号/常带语气词却突然句号收尾等微弱偏移，3/3 命中且 0/3 误报）。
   - **模型自产文本跨视图 3× 复读放大与记忆层自毒（Channel 2 Snowball）**：旧版 `fuzzy_trace_hygiene.py` 仅防对话层表层字词复读，未拦住 `memory_consolidation` 高温（`1.05`）造生僻词与互动剧本、未拦住 `materials` / `core_life_atlas` / `inner_continuity_narrative` / `current_inner_moment` 4 层拷贝放大（贴脸区曾涨至 1,770 字）、未拦住对话层多泡拖尾与 `SettledBiographicalCoordinateContext` 漏传 `settled_at`。现已用四条硬铁律整类根治：① 单点投影（`enforce_single_place_slim4_hygiene` 去重、slim4 移除冗余 `inner_continuity_narrative`、`current_inner_moment` 限纯此刻切片 `<=520` 字）；② Hot-Leaf / Cold-Writer 温度分域（前台 `1.2`、主动 `1.05`、所有持久化状态写入器封顶 `0.75`）；③ 统一自愈闸门（旧轮多泡折叠 + 反思去重 + 遗留 `「」` 归一 + 结案传记坐标 14 天退场）；④ `audit_slim4_context_health` 零成本自动化体检门禁。
   - **外部真人 IM 聊天记录注入 Few-Shot 节奏示例（已证伪）**：基于 67,674 条真实人类 QQ 1v1 半年私聊统计基线（单泡中位 `5` 字、`<=8` 字占 `77.0%`、`>=20` 字仅 `2.0%`、泡内逗号率 `0.9%`、无标点率 `95.3%`、单轮中位 `9` 字、表情包参与率 `38.7%`、句末语气词 `7.7%`、照料说教 `0.02%`、顶嘴呛人仅 `0.13%`）在 `deepseek-chat (T=1.2, top_p=0.78)` 上完成多组连续 10 轮 live 对照：**外挂真人 Few-Shot 片段（Arm C）显著劣化且被证伪**——句末语气词暴涨 4.1×（`5.9% → 24.1%`）且未治上游散文化；而 **100% 符合 `AGENTS.md` 的零示例方案（上游 Cold-Writer 去散文短备忘 + 手机 QQ 键盘介质认知）** 将 `>=20` 字长泡压低 14.2×、泡内逗号率压低 5.4×。外部语料只作离线诊断基准，**严禁把外部真人聊天原文或示例注入提示词**。
   - **“防保姆味”过度矫正成“顶嘴机”坑**：在 `unified_pre_impulse.py` Pass 1 槽位放入“反将一军或吐槽”“带着脾气淡淡应一声，不当操心保姆”并在 `character.yaml` / `inbound_prompt.py` 叠放 6 处防御/面子/反照料提示后，模型把“不迎合”误译成“每轮必呛回去”（顶嘴率 ~70–80%，对比真人 67k 语料仅 `0.13%`）。Pass 1 四槽应以自然接茬、共鸣、好奇、手边日常为默认宽谱，仅在真实没兴致或存在实际摩擦时才收紧态度，绝不用“反将一军/不当保姆”给每轮聊天预设敌意。
   - **主动联系 `proactive:source-binding-invalid` 三连错位坑**：`social_initiative.py` 中 `_situation_stimulus_refs()` 曾按无序 `frozenset` 遍历事件类型导致多事件顺序随机，令 `_persisted_opportunity` 违背 `proactive_action.py` 的锚点首位与 `world_revision` 严格递增校验；此外 `b7f44278` 引入 60 分钟跨窗口携带未消费 B 站感知（`carried_perceptions`）与保留未评审簇时，未同步放行 `proactive_action.py` 的 10 分钟单调校验且误把窗口外非 mintable 事件拼进了旧簇。现已将 `_situation_stimulus_refs()` 固定按 `(world_revision, logical_time, event_id)` 升序，`_recent_observable_situation_refs` 规范化输出 `(anchor, *in_window, *carried)` 并丢弃窗口外非 mintable 事件，同时在 `proactive_action.py` 显式校验有序两段（10 分钟窗口内升序尾 + 可选 60 分钟内旧版 `ExternalPerceptionRecorded` 升序尾）。
   - **Living Mind Waves 1–3 真实 `epoch2` 血泪坑防复发红线**：
     - `expand_atomic_slim_payload` 严禁将入站搭便车的 `us_deltas` / `life_intent` 静默清零；`relationship_adjustment_compiler._latest_inbound_message_time()` 必须按账本 `event_id`（而非裸平台 QQ 消息 ID）检索时间；`relationship_reducers.py` `_POLICY` 保持字节不变（冷重放兼容），防单轮暴跌/静默脉冲由编译器侧 24h 对称阻尼兜底。
     - `media_conversation_window.active_declined_candidate_revisions()` 必须查 `DELIBERATION` 流的 `MediaSelectionAttemptRecorded`（而非 `committed_world_event_refs`），且 `platform_host.py` 必须保持挂载 `expire_media_candidates_once()`，防止永久拒发黑名单与过期僵尸媒体堆积。
     - `slim4` 的 `day_sheet` 严禁重新塞入 `当地HH:MM` 分钟级时钟（避免跨分钟对话打碎 KV 前缀）；`external_perception_attention` 必须使用不含 `"perception"` 槽位的独立后台档案，防止模型把上一条历史感知回声照抄到不相关的 `CAND 0`；QQ 生产 `event_ref` 长达 129 字符且前 **64 字符**完全是静态前缀，任何轮换种子（如 `qq_expressive_palette`）必须对完整 `event_ref` 做哈希，**严禁 `[:64]` 截断**。
     - `memory_consolidation` 真实批次含 `m*/k*/u*/p*/d*` 合计可达 `43–55` 条 `source_refs`：临时运行态上下文/请求契约（`InteriorPurposeContext.source_refs` 等）容量保持 `<= 64`，而持久化 `UnderstandingVersion.context_source_refs` 仅保留当前选中项（`<= 24`），确保 `RecallDocument.source_bindings` 永不突破 `32` 上限；`recall_corpus` 严禁把多主体 `subjective_relationship` 盲标 `'user:geoff'`（必须走来源溯源判定，零硬编码 NPC 姓名）。
   - **Wave 4 景深注意力去噪与全谱情绪物理红线（2026-11 文献与实测防复发）**：
     - **未闭合中文括号斩首 `此刻情绪余波` 坑**：任何截断函数（`_clip_working_memory_gist` / `_compact_world_gist`）在追加 `…` 时必须按栈闭合悬空 `（`/`(`/【`/`「`/`“`，且 `_split_top_level_clauses` 必须容错未闭合括号，严禁再次吞掉后面的 `此刻情绪余波` 与 `此刻身心底色`。
     - **早段 `materials.perception` 翻转炸穿 KV 缓存坑**：`perception` 因跨轮写 `already_mentioned_just_now` 必须保持在 `_tail(...)` 的 `day_sheet` 之后，严禁移回静态前缀头部。
     - **单点安静记忆（零失忆 + 去 5× 扩音）与防负向雪球**：`external_perception_attention` 保留 `relationship` + `relevant_facts` + 去重 `memory_understandings`（保证强相关如成都牙科仍瞬间共振想起对方），撤除 `recent_dialogue` 等逐字聊天考卷；短低信息句（如 `知道啦`、`你在干啥呢`）门控跳过自动 `prefetch`（保留显式 `recall` 工具）；**严禁引入负向情绪一致性检索放大（Emotional RAG）**，防止重演 *LLMs-CoA* 警告的负向自激死循环，高唤醒只收窄无关中性杂讯并走对称 `peak_arousal_bp` 物理。
6. **线上运行与采样不可碰红线**
   - 模型与温度基线（Hot-Leaf / Cold-Writer）：当前 `.env` 默认主角色为 `tokenhub / hy4-flash`（`WORLD_V2_CHARACTER_TEMPERATURE=0.78`，`thinking=disabled`，`json_object`）；若切回 `deepseek-chat`，前台实时对话保持 `WORLD_V2_CHARACTER_TEMPERATURE=1.2`（`llm.py` 自动配 `top_p=0.78`），主动联系等叶子表达封顶 `<= 1.05`；所有持久化状态写入器（`memory_consolidation` / `private_impression_reflection` / 留存评审）统一封顶 `0.75`；GLM 系列封顶 `1.0`（状态写入器同样受 `0.75` 封顶）。
   - 线上诊断：`com.girl-agent.napcat` 运行时查 `data/companion.epoch2.sqlite` 必须加 `?mode=ro`，严禁外部脚本实例化 `SQLiteWorldLedger` 抢锁。
   - 仓库边界：唯一权威主干为 `/Users/geoff/Projects/Girl-Agent` 的 `main`，绝不触碰未跟踪的个人文件 `真题练习7.31.m4a`。

---

## 三、当前线上真源地图（Active Pipelines & 8 Plugins）

### 核心运行时真源
- **守护入口**：`com.girl-agent.napcat` → `~/Library/Application Support/Girl-Agent/run-production-napcat.sh` → `http://127.0.0.1:8787`
- **配置真源**：根目录 `.env` + `configs/character.yaml` + `data/companion.epoch2.sqlite`
- **前台入站主链路**：
  - 入口与工具协议：`src/companion_daemon/world_v2/character_interior/inbound_author.py` + `inbound_prompt.py`
  - 统一前缀两段一闪念：`src/companion_daemon/world_v2/character_interior/unified_pre_impulse.py`（`.env`: `WORLD_V2_INBOUND_UNIFIED_IMPULSE_ENABLED=true`，Pass 2 KV Cache ~99.4%）
  - 语境窗口与 Fuzzy-Trace 自愈：`inbound_context_window.py` + `fuzzy_trace_hygiene.py` + `inbound_context_presentation.py`
  - LLM 传输层：`src/companion_daemon/llm.py`（当前默认主角色 `tokenhub / hy4-flash (T=0.78)`、来源评审 `deepseek-chat`、后台世界 `GLM-5.3-Flash`、视觉 `qwen3-vl-plus`、本机 Embedding `bge-m3`）
- **离线慢变量与关系演化**：
  - 通用 `subject_ref` 离线反思沉淀：`private_impression_runtime.py` + `plugins/affect_relationship/homeostatic_tension.py`（`.env`: `WORLD_V2_PRIVATE_IMPRESSION_MIN_INTERVAL_SECONDS=14400`，`WORLD_V2_PRIVATE_IMPRESSION_DAILY_MODEL_CALL_LIMIT=4`，带 `warm_cluster_boost` 与 `2.2 ** daily_calls` 动态不应期）
- **实测验证真源**：统一通过 `scripts/chat_with_world_v2.py`（经 `QQC2CHost`）在临时克隆库上实测，严禁用脱离真实链路的玩具脚本替代验收，测完清理临时克隆库。

### 8 个领域插件包（`src/companion_daemon/world_v2/plugins/`）
| 插件包 | 职责与核心切入点 |
|---|---|
| `affect_relationship` | 情绪余波、关系六轴与离线慢变量稳态张力（`homeostatic_tension.py`、`__init__.py`、`walking_in.py`） |
| `campus_life` | 校园生活生态、日程/世界后果压缩（`__init__.py`）与在场活动/悬念投影（`walking_in.py`） |
| `memory_atlas` | 三层记忆树、披露账本与内心流投影（`disclosure_ledger.py`）、自发回忆（`spontaneous_recall.py`） |
| `perception_bilibili` | B 站自主冲浪与网友热评/弹幕原汁（`walking_in.py`，数据源 `external_world_perception/bilibili.py`） |
| `fate_world` | 命运巧合、第一人称视角归一与跨期因果弧线（`walking_in.py`） |
| `media_embodiment` | 生活照/贴纸候选与媒体呈现压缩（`__init__.py`） |
| `voice_doubao` | 豆包 Seed-ICL 2.0 自然口语停顿语音合成适配（`__init__.py`） |
| `dashboard` | 可观测性面板与状态聚合（`__init__.py`） |

> 长期演进与验收目标见 [`docs/roadmap/living-presence-north-star.md`](../roadmap/living-presence-north-star.md)，**全景设计四态总账与 Wave A–D 勾选看板**见 [`docs/roadmap/living-presence-master-ledger.md`](../roadmap/living-presence-master-ledger.md)。
