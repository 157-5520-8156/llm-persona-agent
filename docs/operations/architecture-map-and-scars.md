# Girl-Agent 1 页真源地图与血泪坑清单（Architecture Map & Scars）

> 给所有接手本仓库的 Agent（Gemini / Claude / Codex）：**开工前先读完这一页**，避免反复忘记已有设计或重踩历史血坑。
> 现行生产引擎与主角色路由以 `.env` 与 `src/companion_daemon/mind_v3/config.py` 为准（截至 2026-12-01，`.env` 为 `GIRL_AGENT_MIND_ENGINE=v3`，主角色已切至 `MIND_V3_PROVIDER=tokenhub` / `MIND_V3_TOKENHUB_MODEL=hy4`、`MIND_V3_OUTPUT_MODE=plain_tags`，运行 **Mind v3**，`src/companion_daemon/mind_v3/`）；**World V2**（`src/companion_daemon/world_v2/`）当前仅作为回退引擎及 20 年前史只读数据源（`data/companion.epoch2.sqlite`）。读历史条目时务必核对适用引擎，勿将 v2 局部机制直接套用到 v3。

---

## 一、大设计改动前必问三件事（第一铁律）

动任何核心架构或字段顺序前，必须先查 `git log` 并回答：
1. **当时为什么要这么设计？**（它在防什么坑、保什么不变量？）
2. **它当初是为了解决什么真实问题？**
3. **现在改掉它，会不会把老坑重新挖出来或引入新的副作用？**

---

## 二、血泪坑与不可动红线清单（Scars & Non-Negotiable Invariants）

1. **`my_state` / `my_stance` 必须前置在 `messages` 之前（严禁调换顺序）** — **`[通用：v2 / v3]`**
   - **原因**：v2 的 `my_state` / `my_stance` 与 v3 的 `<想>...</想>` 前置于 `<说>...</说>`（及 JSON 模式的 `inner_thought` 前置于 `messages`，见 `src/companion_daemon/mind_v3/mind_core.py:build_static_character_prefix`）撑起了角色的“表里空间”（先形成第一人称真实体感与水下分寸，再决定说不说、沉默、嘴硬或直说）。历史上调换顺序曾破坏表里一致与真实沉默决策。
2. **严禁写静态 `speech_examples` 或 `style_rules` 话术脚本** — **`[通用：v2 / v3]`**
   - **原因**：`configs/character.yaml` 保持 `speech_examples: []`、`style_rules: []`（v2 与 v3 共用）。静态示例即使写得与剧情无关，也会导致模型反复套用复读、语言坍缩。
3. **严禁堆砌禁词表、正则改写或 `if/else` 行为规则** — **`[通用：v2 / v3]`**
   - **原因**：否定指令会触发“粉红大象”反效果（越禁越说），且违背 `AGENTS.md` 角色自主原则；自愈与去重复必须用纯统计/注意力机制（v2 的 `fuzzy_trace_hygiene.py` 亦被 v3 的 `mind_core.py` 与 `channel_qq.py` 复用）。
4. **保持 100% 模型无关的 Harness——不训定制文本 LoRA、不绑死冷门第三方采样代理** — **`[通用：v2 / v3]`**
   - **原因**：新底座迭代很快，训练文本角色 LoRA 成本高且锁死单代权重，第三方代理易涨价且不稳。所有核心生命力机制必须在纯 Harness 层工作，换底座即可无缝继承（注：`Celia.safetensors` 为生图视觉身份 LoRA，不在此限）。
5. **已证伪/已定边界的历史尝试（勿重复做功）**
   - **单轮 36k JSON 改“原生多轮 `user/assistant` 聊天尾”** — **`[World V2（已证伪）；v3 架构前提已变]`**：v2 在 `deepseek-chat` 上同条件 A/B 对照中，虽保持高 KV 缓存，但未能消除 36k JSON 形态下权重层的三段式与修辞指纹。注：Mind v3 在 `plain_tags` 模式下已放弃 36k JSON 单轮，改为短前缀 + `MindCore._build_native_chat_history` 原生多轮历史，不再套用 v2 36k JSON 前提。
   - **跨家族轻模型 Best-of-N 盲选（GLM / 1.7B）** — **`[通用：v2 / v3]`**：增加端到端回复延迟与调用成本，且轻量裁判易偏好“安全平淡”回复，已否决。
   - **DeepSeek `frequency_penalty` / `presence_penalty`** — **`[World V2 已停用 / Mind v3 仍在配置中传参]`**：World V2 时期判定 DeepSeek 官方 API 将其作为 no-op 忽略，`src/companion_daemon/llm.py:DeepSeekChatModel.request_payload` 已不发送这两个参数，去重依靠上下文侧 `fuzzy_trace_hygiene.py` 等机制。**现行情况（截至 2026-12-01）**：在 Mind v3 中，前台采样与惩罚参数已于 `d646e156` 迁入 `src/companion_daemon/mind_v3/config.py:MindV3Config`（支持 `MIND_V3_FG_*` 环境变量覆写），`src/companion_daemon/mind_v3/mind_core.py:MindCore.think` 从 `self.config` 读取并透传给 `llm_client.py`（DeepSeek 非思考模式与 TokenHub `hy4` 均传入 `frequency_penalty` / `presence_penalty`）；具体参数以 `.env`（`MIND_V3_FG_*`）与 `src/companion_daemon/mind_v3/config.py:MindV3Config` 为准，后续应基于实测决定保留或清理，勿未验证直接假设其未生效。
   - **跨模型“脑嘴分离” / `decoupled_replyer`（如弱上下文角色模型替主脑改写台词）** — **`[通用：v2 / v3]`**：碎片上下文破坏单一连续主体统一性，高博弈分寸与措辞不可拆分，且增加延迟与成本，已否决；坚持“单一完整连续主体”（v3 的异步 `bookkeeper` 仅在回复后做后台归档，绝不改写前台台词）。
   - **`style_memory.py` 自产自销句库（`enable_self_style_anchors`）** — **`[World V2；v3 继承同原理]`**：1v1 私聊中将模型自身历史回复重新喂回上下文会形成自我 slop 回声室与串戏，v2 已显式关闭（`enable_self_style_anchors=False`）；v3 的 `src/companion_daemon/mind_v3/living_lexicon.py:record_living_lexicon_entry` 严格仅接收 `"feed"` 与 `"user"` 来源，拒绝 `"self"`。
   - **`WORLD_V2_NL_FIRST_INBOUND_ENABLED`** — **`[仅 World V2]`**：v2 中无论另拼 Pass 2 还是复用前缀的 `nl_first`，在同条件 A/B 中均出现 KV 缓存下降与 Markdown 项目符号泄漏，v2 主干保持 `false`（`slim4 + unified_pre_impulse`）。Mind v3 则以 `MIND_V3_OUTPUT_MODE=plain_tags` 配合后台异步 `bookkeep_turns` 实现零阻塞纯文本前台。
   - **高温采样 `top_p` 过宽（`0.92`）导致中文长尾乱码坑** — **`[通用：v2 / v3]`**：实证确认在高温（`T > 1.05`）下过宽尾部导致中文长尾乱词；v2 的 `src/companion_daemon/llm.py:DeepSeekChatModel.request_payload` 与 v3 的 `src/companion_daemon/mind_v3/llm_client.py:_resolve_top_p` 均在 `temperature > 1.05` 时收紧 `top_p`（具体阈值以两处源码为准）。
   - **`epistemic_prior_knowledge_mismatch` 过敏感误报坑** — **`[World V2；v3 有同原理实现]`**：v2 曾因 4-gram 内部夹带虚词与第一人称引号转述误判对方偷窥隐私，后改为要求分句级针对性探询；v3 在 `src/companion_daemon/mind_v3/memory_river.py:MemoryRiver.detect_prior_knowledge_mismatch` 实现同类双向信息差核对。
   - **Pass 1 `tone_feel` RSA 语气判别槽位（已证伪）** — **`[World V2（Pass 1 槽位）；v3 复用统计观察器]`**：v2 离线对照证明额外语气判别槽位冗余；有效方案是零成本纯统计个人写印偏移 `writeprint_v2`（`counterpart_rhythm_contrast.py`），v3 已在 `src/companion_daemon/mind_v3/mind_core.py:MindCore._measure_counterpart_rhythm_cue` 直接复用。
   - **模型自产文本跨视图 3× 复读放大与记忆层自毒（Channel 2 Snowball）** — **`[World V2 原生踩坑；核心原则通用 v2 / v3]`**：高温写入长期记忆与同一事件在多个视图叠印会导致雪球自毒。v2 通过 `enforce_single_place_slim4_hygiene`、`audit_slim4_context_health` 与写入器低温封顶治理；v3 则通过 `mind_core.py:render_notebook`、`memory_river.py:asymmetric_content_covered` / `semantic_content_covered` 与 `world_engine.py:WorldEngine.render_present_world` 的可见窗单点投影去重、`bookkeep_turns` / `consolidate_long_term_memory` / `WorldEngine.tick` 低温写入与 `channel_qq.py` `Fuzzy-Trace` 折叠防复发。
   - **外部真人 IM 聊天记录注入 Few-Shot 节奏示例（已证伪）** — **`[通用：v2 / v3]`**：实测对比（以 67,674 条人类私聊统计分布为离线基准）证明在提示词外挂真人 Few-Shot 片段会显著拉高句末语气词频率并劣化表现；外部语料只作离线诊断基准，**严禁把外部真人聊天原文或示例注入提示词**。
   - **“防保姆味”过度矫正成“顶嘴机”坑** — **`[World V2 原生踩坑；原则通用 v2 / v3]`**：在引导词叠放“反将一军/不当操心保姆”后模型会将“不迎合”误译为高频顶嘴（~70–80%）。两代引擎均须保持自然宽谱起点（v3 对应 `_POSITIVE_VOICE_ANCHOR` 与 `_BOOKKEEPER_SYSTEM_PROMPT`）。
   - **主动联系 `proactive:source-binding-invalid` 三连错位坑** — **`[仅 World V2]`**：针对 `social_initiative.py` 的 `_situation_stimulus_refs()` 排序与 `proactive_action.py` 跨窗口时间单调校验；v3 不使用 `proactive_action.py`，由 `outreach_governor.py` 与 `runtime.py` 调度。
   - **Living Mind Waves 1–3 真实 `epoch2` 血泪坑防复发红线** — **`[仅 World V2]`**：
     - `expand_atomic_slim_payload` 严禁将 `us_deltas` / `life_intent` 清零；`relationship_adjustment_compiler._latest_inbound_message_time()` 必须按账本 `event_id` 检索；`relationship_reducers.py` `_POLICY` 保持冷重放兼容。
     - `media_conversation_window.active_declined_candidate_revisions()` 查 `DELIBERATION` 流，`platform_host.py` 挂载 `expire_media_candidates_once()`。
     - `slim4` `day_sheet` 严禁塞入分钟级时钟（v3 在动态尾部注入精确时间，不放在静态 Tier-0/Tier-1 前缀）；`external_perception_attention` 不含 `"perception"` 槽位；`qq_expressive_palette` 种子严禁 `[:64]` 截断。
     - `memory_consolidation` 批处理 `InteriorPurposeContext.source_refs` / `UnderstandingVersion.context_source_refs` / `RecallDocument.source_bindings` 容量边界与 `recall_corpus` 多主体溯源判定（v3 使用 `MemoryRiver` 与 `known_by` 集合，不走 v2 `RecallCorpusCompiler`）。
   - **Wave 4 景深注意力去噪与全谱情绪物理红线**
     - **未闭合中文括号斩首问题** — **`[通用：v2 / v3]`**：v2 的 `_clip_working_memory_gist` / `_compact_world_gist` 与 v3 的 `memory_river.py:_soft_hazy_clip`、`mind_core.py:_safe_clip_zh` 均须按栈闭合或避让悬空括号，防止吞掉后续情绪与上下文字段。
     - **早段 `materials.perception` 翻转炸穿 KV 缓存坑** — **`[仅 World V2]`**：v2 的 `perception` 须保持在 `_tail(...)` 的 `day_sheet` 之后；v3 对应规则为所有动态变化字段必须放在 `static_prefix` 与 Tier-1 之后。
     - **单点安静记忆与防负向雪球** — **`[World V2 原生；原则通用 v2 / v3]`**：无信息短句跳过自动矢量 `prefetch`（v3 由 `memory_river.py:_LOW_INFO_RE` 与 `mind_core.py:_LOW_INFO_RE` 门控，保留记忆河主动回忆与全量工作记忆）；严禁引入负向情绪一致性检索放大（Emotional RAG）造成负向自激死循环。
6. **线上运行与采样不可碰红线（数值均以对应配置文件与源码符号为准）**
   - **当前引擎与主角色模型路由**：
     - 生产入口开关以 `.env` 的 `GIRL_AGENT_MIND_ENGINE` 为准（截至 2026-12-01 为 `v3`）。
     - **Mind v3 主角色与输出协议**：以 `.env`（`MIND_V3_PROVIDER`、`MIND_V3_TOKENHUB_MODEL`、`MIND_V3_OUTPUT_MODE` 等；截至 2026-12-01 `.env` 已切至 `MIND_V3_PROVIDER=tokenhub` / `MIND_V3_TOKENHUB_MODEL=hy4` / `MIND_V3_OUTPUT_MODE=plain_tags`，正文仍坚持以 `.env` 与 `mind_v3/config.py` 为准）及 `src/companion_daemon/mind_v3/config.py:load_mind_v3_config`（`MindV3Config`、`_resolve_primary_provider`、`_resolve_output_mode`）为准；后台异步 Cold-Writer（`bookkeeper_llm` / `WorldEngine`）供应商路由以 `src/companion_daemon/mind_v3/runtime.py:MindV3Runtime.__init__` 为准。
     - **World V2 回退主角色配置**：以 `.env`（`WORLD_V2_CHARACTER_PROVIDER`、`WORLD_V2_CHARACTER_MODEL`、`WORLD_V2_CHARACTER_TEMPERATURE` 等）及 `src/companion_daemon/config.py:Settings` 为准。
   - **采样温度与 `top_p` 分域基线（Hot-Leaf / Cold-Writer）**：
     - **Mind v3 前台表达温度与惩罚参数**：已于 `d646e156` 迁入 `src/companion_daemon/mind_v3/config.py:MindV3Config`（`fg_temperature_*`、`fg_frequency_penalty_*`、`fg_presence_penalty_*`，可通过 `MIND_V3_FG_*` 环境变量覆写，非硬编码在 `MindCore.think()`），由 `src/companion_daemon/mind_v3/mind_core.py:MindCore.think` 读取并透传（`think()` 内仅保留格式重试 `0.5` 与 JSON 模式兜底 `0.95`）；`top_p` 与各供应商 payload 规则以 `src/companion_daemon/mind_v3/llm_client.py:_resolve_top_p` / `build_tokenhub_payload` / `build_deepseek_payload` 为准。
     - **Mind v3 后台写入器（Cold-Writer）温度**：以 `src/companion_daemon/mind_v3/mind_core.py`（`MindCore.bookkeep_turns`、`MindCore.consolidate_long_term_memory`、`MindCore.solitary_reflect`）与 `src/companion_daemon/mind_v3/world_engine.py`（`WorldEngine.tick`、`WorldEngine.advance_macro_horizon`）为准。
     - **World V2 温度与传输参数**：以 `.env`、`src/companion_daemon/config.py:Settings` 及 `src/companion_daemon/llm.py`（`DeepSeekChatModel`、`OpenRouterCharacterChatModel`、`TokenHubCharacterChatModel`）为准。
   - **线上 SQLite 只读诊断边界**：
     - `v3` 模式下可写生产库为 `data/mind_v3.sqlite`（`src/companion_daemon/mind_v3/store.py:MindV3Store`），`data/companion.epoch2.sqlite` 为只读 20 年前史与回退库；`v2` 模式下可写库为 `data/companion.epoch2.sqlite`（`SQLiteWorldLedger`）。
     - `com.girl-agent.napcat` 运行时排查上述两个 SQLite 库均**必须加 `?mode=ro`**，严禁外部脚本实例化可写连接抢锁。
   - **仓库边界**：唯一权威主干为 `/Users/geoff/Projects/Girl-Agent` 的 `main`，绝不触碰未跟踪的个人文件 `真题练习7.31.m4a`。
7. **TokenHub `hy4` 单轮请求 0% 隐式前缀缓存坑**
   - **适用引擎**：`[仅 Mind v3 · TokenHub hy4 供应商路径]`
   - **现象**：TokenHub `hy4` 仅在 `len(messages) >= 4` 的原生多轮会话中命中 `96.9%–97.8%` 隐式前缀缓存；单轮 `[system, user]` 请求（如 `mind_v3_solitary_reflection`）即使携带 `X-Session-ID` / `prompt_cache_key` 仍稳定 `0.0%` 缓存命中（7 天沙盒中 11 次独处反思消耗 `¥0.343434`，占整周总花销 `¥0.883839` 的约 39%）。
   - **根因类别**：R7（模型与供应商网关先验约束：TokenHub `hy4` 隐式前缀缓存的消息轮数门限）。
   - **证据**：`data/eval/longitudinal/week1_post_arch_hy4/cost.json`（`mind_v3_solitary_reflection` 11 次调用 `prompt_tokens=97231`、`cache_hit_tokens=0`、`cache_hit_pct=0.0`）与 `src/companion_daemon/mind_v3/llm_client.py:build_tokenhub_payload`（对照 `mind_v3_inbound_qq` 原生多轮路径）。
   - **仍需遵守的约束**：严禁为凑 `len(messages) >= 4` 缓存而往 `solitary_reflect()` 伪造或注入 QQ 聊天历史（必须守住纯私密独处视角边界）；若需降低独处反思成本，只能改用她自己的真实 `solitary_reflections` 历史构造多轮或将独处后台切换至低价模型。
8. **本机 `bge-m3` 口语无关中文余弦底噪高达 `0.431–0.565` 坑**
   - **适用引擎**：`[仅 Mind v3（MemoryRiver + 本机 bge-m3 向量召回）]`
   - **现象**：`c1f1a41b` 将 `semantic_repertoire` 召回放宽至 `eff_rel = min(1.0, dense + 0.28 * lex) >= 0.36` 后，因本机 `bge-m3` 对毫无语义关联的口语中文余弦底噪高达 `0.431–0.565`，导致 20/20 轮每轮全量命中，把无关旧梗与看法强塞进前台上下文并诱发无关引用与复读。
   - **根因类别**：R7（Embedding 模型先验余弦底噪分布，叠加门限未对齐与 R2 可见窗去重缺口）。
   - **证据**：回归引入提交 `c1f1a41b`、`data/eval/runs/post_arch_hy4/metrics.json`（`recalled_semantic` 平均字符升至 `9.8` vs `baseline_hy4` `2.6`）、修复提交 `3979a939`（`src/companion_daemon/mind_v3/memory_river.py` 中 `_CAL_DENSE_ONLY_FLOOR = 0.58`、`_CAL_LEX_DENSE_FLOOR = 0.50`、`_passes_calibrated_relevance_gate` 与 `semantic_content_covered`）。
   - **仍需遵守的约束**：`MemoryRiver` 召回 `semantic_repertoire` 与 `idioculture` 必须与前史标定门禁对齐（纯语义 `dense >= 0.58`，带实词面命中 `dense >= 0.50`），且在检索前后配合可见窗分句非对称覆盖排除（`semantic_content_covered`），严禁将稠密门槛放宽回 `0.36` 级弱门禁。
9. **`macro_life_horizon.current_base_note` 自由文本子串劫持住处坑**
   - **适用引擎**：`[仅 Mind v3（WorldEngine）]`
   - **现象**：`WorldEngine._resolve_home_sleep_location` 与 `render_present_world` 曾通过 `"嘉兴" in base_note` 判断当前常驻城市；当 `macro_life_horizon.current_base_note` 在上海秋季学期里顺带提及“嘉兴老街父母书店”时，触发误判导致秋季每晚入睡/醒来瞬移回“浙江嘉兴老家卧室”。
   - **根因类别**：R3（状态表示：以自由文本关键词子串启发式代替结构化状态字段）。
   - **证据**：`data/eval/longitudinal/week1_hy4/day_04.md`、`day_06.md`、`data/eval/longitudinal/week1_post_arch_hy4/day_05.md`（秋季 11 月底–12 月初对话中反复在嘉兴醒来），以及修复提交 `c49f95f4`（`src/companion_daemon/mind_v3/models.py`、`src/companion_daemon/mind_v3/world_engine.py`）。
   - **仍需遵守的约束**：常驻城市与睡醒归宿判定必须严格读取结构化字段 `EmbodiedState.home_city` / `macro_life_horizon["home_city"]`（`normalize_home_city` 限定 `"shanghai"` / `"jiaxing"`）与 `EmbodiedState.location_kind`（5 类封闭集合 `VALID_LOCATION_KINDS`），严禁对 `current_base_note` 等自由文本做城市或场所子串嗅探。
10. **前台格式说明加长与“定时器”字眼诱发气泡膨胀及机制词泄漏坑**
   - **适用引擎**：`[仅 Mind v3（_PLAIN_TAGS_FORMAT_TEMPLATE）]`
   - **现象**：`819621d9` 在 `_PLAIN_TAGS_FORMAT_TEMPLATE` 中将换行与延迟标签扩写为“里面每换一次行就等于在手机输入框按一次发送…”及“独立的延迟补发定时器 / 延迟唤醒定时器 / 延迟回看定时器”后，36 样本同条件对照中每轮气泡数中位与 P90 上移（`4.0/6.0 -> 5.0/8.0`，均值 `4.17 -> 4.69`），`<说>` 截断泄漏与 `<想>` 内出现“每换行一个气泡”“定时器”等机制黑话，且 36 对盲审结果为 `16W / 19L / 1T`（`p = 0.75022`，未检出差异）。
   - **根因类别**：R4（前台 Prompt 格式说明引入机械操作与系统工程词，干扰自然表达与篇幅分布）。
   - **证据**：引入提交 `819621d9`、盲审裁决 `data/eval/blind/post_arch_vs_wave4_hy4/score.json`（`16W / 19L / 1T`，`p = 0.75022`）、绊线对照 `data/eval/runs/wave4_hy4/tripwires_vs_post_arch.json`、原稿泄漏证据 `data/eval/runs/wave4_hy4/full_trace.md`（第 191–194 行）与 `data/eval/longitudinal/hot_cold_10d_hy4/full_trace.md`（第 450 行 / `day_10.md` 第 72 行），以及回退提交 `3d72f376`（恢复至 `228d6fc2` 版本）。
   - **仍需遵守的约束**：`_PLAIN_TAGS_FORMAT_TEMPLATE` 仅使用日常手机操作口吻界定输出协议，严禁写“按一次发送”“定时器”等工程机制解释；盲审未达 `girl-agent-iteration-discipline` §2.1 显著门槛的 Prompt 改动一律回退并保留更简单版本。
11. **未闭合 `<想>` 句中 `<说>` 泄漏、独处反思错置标签及情景记忆相对日期未锚定坑**
   - **适用引擎**：`[仅 Mind v3（parse_plain_tag_action / MemoryRiver / longitudinal）]`
   - **现象**：三类关联 R3 缺陷在 Wave 4 长程实跑中复现——① `hy4` 截断前在 `<想>` 内引用 `"<说>每换行一个气泡..."`，`_THINK_UNCLOSED_RE` 与 `m_open` 兜底未校验独立行边界与 `_META_COT_TOKENS` 导致元推理漏进 `messages`；② `solitary_reflect` 在 `</想>` 前写出 `[挂念]`/`[心境]` 等标签行，`parse_plain_tag_action` 未清理 `<想>` 内错置已知标签导致 Day 5 `updates` 整晚清空为 `{}`；③ `MemoryRiver.add_episodic` 与 `scripts/eval/longitudinal.py` 种子写入未锚定相对日期词，导致 `11-26` 记下的 `"明天下午三点"` 到 Day 4（`11-29`）仍被读作 `"明天"`（且随后审查捕获若 `idioculture` 一并锚定会破坏 `sync_idioculture_memories` 幂等性，以及 `_apply_notebook_update` 内 `correct_fact` 会回写未锚定文本）。
   - **根因类别**：R3（标签状态机行边界与元推理校验缺口，及记忆写入侧相对日期表示失真）。
   - **证据**：`data/eval/runs/wave4_hy4/full_trace.md`（第 191–194 行）、`data/eval/longitudinal/hot_cold_10d_hy4/day_05.json`（`solitary_reflections_today[0].updates == {}`）、`data/eval/longitudinal/week1_wave4_hy4/day_01.json`（`mem:2dc36cfa41a5`）与 `day_04.md`（第 63、88–89 行）；修复提交 `e05c3986` 与 `b8f2edf4`（`src/companion_daemon/mind_v3/mind_core.py`、`src/companion_daemon/mind_v3/memory_river.py`、`scripts/eval/longitudinal.py`、`tests/mind_v3/test_mind_core_and_memory.py`、`tests/eval/test_longitudinal.py`）。
   - **仍需遵守的约束**：`parse_plain_tag_action` 仅在独立行边界识别未闭合 `<想>`/`<说>` 且未闭合 `<说>` 必须过 `_META_COT_TOKENS`（正常闭合 `<想>`/`<说>` 豁免），并从 `<想>` 内提取独立已知标签行但不扫描 `reasoning_content`；`anchor_relative_dates` 仅锚定事件型写入（豁免 `prehistory`、`idioculture`、`semantic_repertoire`、`life_chapter`），且 `_apply_notebook_update` 调用 `correct_fact` 时必须同步采用返回记忆的已锚定文本。

---

## 三、v3 现行真源地图（Active Mind v3 Production Map）

> 截至 2026-12-01，生产路径仍以 `.env` 与 `src/companion_daemon/mind_v3/config.py` 为准：当前 `.env` 为 `GIRL_AGENT_MIND_ENGINE=v3`、`MIND_V3_PROVIDER=tokenhub` / `MIND_V3_TOKENHUB_MODEL=hy4`、`MIND_V3_OUTPUT_MODE=plain_tags`，运行 Mind v3 三环架构（`src/companion_daemon/mind_v3/`）。

### 1. 运行入口与存储
- **守护进程与路由**：`com.girl-agent.napcat` → `~/Library/Application Support/Girl-Agent/run-production-napcat.sh` → `src/companion_daemon/napcat_cli.py:create_app`（检测到 `GIRL_AGENT_MIND_ENGINE=v3` 时挂载 `src/companion_daemon/mind_v3/app.py:create_mind_v3_app`，监听 `127.0.0.1:8787`）；独立 CLI 入口见 `src/companion_daemon/mind_v3/cli.py:main`。
- **配置与采样真源**：根目录 `.env` + `configs/character.yaml` + `src/companion_daemon/mind_v3/config.py:load_mind_v3_config`（`MindV3Config` 统一承接 `MIND_V3_PROVIDER`、`MIND_V3_TOKENHUB_MODEL`、`MIND_V3_OUTPUT_MODE` 与 `MIND_V3_FG_*` 前台采样/惩罚参数）。
- **统一时钟真源**：`src/companion_daemon/mind_v3/clock.py`（`Clock`、`SystemClock`、`FakeClock`、`resolve_clock`、`now_shanghai`），于 `0e7f5d5f` 注入全部 `mind_v3` 模块并通过 `43897c8c` 棘轮测试锁定（新代码必须接收 `now` / `Clock`，严禁直接读取系统时间）。
- **持久化与可见窗口真源**：`src/companion_daemon/mind_v3/store.py:MindV3Store` 管理可写库 `data/mind_v3.sqlite`（`messages`、`world_events`、`episodic_memories`、`npcs`、`living_notebook`、`scheduled_wakes`、`media_assets`、`model_usage` 及 `kv_state`），并由 `select_visible_chat_messages`、`select_native_history_messages`、`latest_sleep_reset_at`、`deferred_sensory_msg_ids` 提供可见聊天窗单一边界（`822529f7`）；只读加载 `data/companion.epoch2.sqlite`（`MIND_V3_PREHISTORY_DB_PATH`）作为 20 年前史与 1024 维 `bge-m3` 向量源。

### 2. 三环核心模块
- **Ring 1（连续心智内核）**：
  - `src/companion_daemon/mind_v3/mind_core.py:MindCore`：负责 Tier-0 不可变前缀（`build_static_character_prefix`）+ Tier-1 慢周期成长与宏观主线单点投影（`render_evolving_chronicle`、`render_macro_horizon_tier1`，`d8a115d9` 收敛）、`think()` 前台唤醒（从 `MindV3Config` 读取前台采样/惩罚配置）、异步 `bookkeep_turns()`、慢周期 `consolidate_long_term_memory()`、纯私密 `solitary_reflect()`、VAN 突显度熔断（`compute_stimulus_salience`）、多周互动节奏观察（`_measure_multiweek_interaction_texture`）及手账单点去重（`render_notebook`，支持并存 `relational_knots`、已废除 `recent_facts` 永久墙 `76419a3a`，前台默认 `include_idioculture=False` `3979a939`）。
  - `src/companion_daemon/mind_v3/memory_river.py:MemoryRiver`：只读装载 `companion.epoch2.sqlite` 前史及 `world_v2/autobiographical_traces.py` 九大因果弧；提供 6D CCRT + BGE-M3 + Ebbinghaus 衰减检索（`spontaneous_recall`）、TTT 语料沉淀与覆写（`add_semantic_repertoire`）、`idioculture` 按需同步与召回（`sync_idioculture_memories`，统一使用 `_passes_calibrated_relevance_gate` `0.58/0.50` 门禁及 `asymmetric_content_covered` / `semantic_content_covered` 分句非对称排除 `3979a939`）、事件写入相对日期锚定（`anchor_relative_dates`）、信息差检查（`detect_prior_knowledge_mismatch`）与前瞻/触景生情触发（`prospective_trigger_candidates`、`detect_organic_resonance`）。
  - `src/companion_daemon/mind_v3/llm_client.py:UnifiedLLMClient`：统一适配 `openrouter` / `deepseek` / `tokenhub` / `gemini` 多模态与缓存断点，执行 `_resolve_top_p` 护栏并记录 `CallTelemetry` 成本明细。
  - `src/companion_daemon/mind_v3/entropy_observer.py` & `living_lexicon.py`：0ms 低信息熵观察器与单向活词土壤。
- **Ring 2（独立外部世界）**：
  - `src/companion_daemon/mind_v3/models.py` & `src/companion_daemon/mind_v3/world_engine.py:WorldEngine`：推进结构化 `EmbodiedState`（`location_kind` 5 类封闭集合 `VALID_LOCATION_KINDS`、`home_city` `"shanghai" | "jiaxing"`、`EmbodiedTransitionProposal` 结构化校验，`_resolve_home_city` / `_resolve_home_sleep_location` / `apply_state_proposal` 取代关键词嗅探，`69038c91`、`61af4f19`、`c49f95f4`）、Borbély 双进程生理精力 `compute_borbely_energy`、昼夜节律与睡眠稳态、确定性上海人生阶段时钟 `compute_biographical_stage`、跨天个人进行中线索（`apply_personal_thread_updates`）、产出 `ambient` / `causal` `WorldEvent`、维护独立 NPC、`advance_macro_horizon()` 及基于可见聊天窗非对称去重的单点投影 `render_present_world()`（`822529f7`）。
  - `src/companion_daemon/mind_v3/external_feeds.py:ExternalFeedsClient`：Open-Meteo 上海天气与睡眠门控公开信息流（B 站热门、豆瓣书评/热映电影、知乎日报、中新文化 RSS）。
- **Ring 3（具身、渠道与调度协调）**：
  - `src/companion_daemon/mind_v3/runtime.py:MindV3Runtime`：协调 5s `_scheduler_loop`、入站多气泡聚合与生成期插话抢占（`_coalesce_and_dispatch` / `_ingress_epoch`）、物理感官到达（`poll_sensory_inbox`）、`run_world_tick`、`run_organic_triggers`、防抖异步记账（`flush_bookkeeper_now`）及启动补漏（`backfill_missed_qq_messages`）。
  - `src/companion_daemon/mind_v3/channel_qq.py:QQChannelPlugin`：OneBot v11 / NapCat 收发、时间线渲染与 `Fuzzy-Trace` 折叠（`render_sensory_feed`）、打字节奏延迟（`_compute_bubble_cadence_delays`）、BV 号事实校验与 QQ 撤回窗口执行。
  - `src/companion_daemon/mind_v3/outreach_governor.py:OutreachGovernor`：4 级自动唤醒优先级、指数衰减社交压力、2 阶段 Attention Afterglow 与连续物理感官到达阻尼。
  - `src/companion_daemon/mind_v3/media_plugin.py:MediaPlugin` & `interactions.py` & `dashboard_ui.py`：表情包、豆包 Seed-ICL 2.0 语音、联网搜索、生活照与 B 站/富附件理解；双向现实交互与本地回环 `/dashboard`。

### 3. v3 依赖边界、测试与审计
- **v2 依赖边界护栏**：`tests/mind_v3/test_import_boundary.py` 用 AST 锁定 `src/companion_daemon/mind_v3/*.py` 对 `companion_daemon.world_v2...` 的直接依赖白名单（传递闭包涉及 494/679 个 v2 模块，物理归档需先解耦；新增依赖必须先讨论）。
- **测试、评测与体检**：单元测试位于 `tests/mind_v3/` 与 `tests/eval/`（包含 `test_clock_ratchet.py` 与 `test_fake_clock_regressions.py`）；可复现离线/长程评测基建位于 `scripts/eval/`（`run_eval.py`、`longitudinal.py` 支持 `--profile standard|intermittent`、`tripwires.py`、`make_blind_pack.py`、`score_blind.py`）；线上/离线体检见 `src/companion_daemon/mind_v3/critic_audit.py`（`.venv/bin/python -m companion_daemon.mind_v3.critic_audit`）与 `scripts/bench_mind_v3_90day.py`。

---

## 四、World V2 回退与前史数据源地图（Fallback & Prehistory Reference）

> 当 `GIRL_AGENT_MIND_ENGINE` 不为 `v3` 时，`napcat_cli.py` 回退至 `src/companion_daemon/world_v2/qq_c2c_onebot_app.py`（账本 `data/companion.epoch2.sqlite`）；HTTP 全量服务 `companion-daemon`（`src/companion_daemon/app.py`，8765 端口）与 `companion-sim` 也属于 World V2 体系。

### 核心运行时真源（World V2）
- **配置与账本**：`.env` 中 `WORLD_V2_*` + `configs/character.yaml` + `data/companion.epoch2.sqlite`（`src/companion_daemon/world_v2/sqlite_ledger.py:SQLiteWorldLedger`）。
- **前台入站主链路**：
  - 入口与工具协议：`src/companion_daemon/world_v2/character_interior/inbound_author.py` + `inbound_prompt.py`
  - 统一前缀两段一闪念：`src/companion_daemon/world_v2/character_interior/unified_pre_impulse.py`（开关以 `.env` `WORLD_V2_INBOUND_UNIFIED_IMPULSE_ENABLED` 为准）
  - 语境窗口与 Fuzzy-Trace 自愈：`inbound_context_window.py` + `fuzzy_trace_hygiene.py` + `inbound_context_presentation.py`
  - LLM 传输层：`src/companion_daemon/llm.py`（模型与温度以 `.env` `WORLD_V2_CHARACTER_*` / `WORLD_V2_BACKGROUND_*` / `WORLD_V2_*_MODEL` 及 `src/companion_daemon/config.py:Settings` 为准）
- **离线慢变量与关系演化**：`private_impression_runtime.py` + `plugins/affect_relationship/homeostatic_tension.py`（限流参数以 `.env` `WORLD_V2_PRIVATE_IMPRESSION_*` 及 `src/companion_daemon/config.py:Settings` 为准）。
- **实测验证入口**：`scripts/chat_with_world_v2.py`（经 `QQC2CHost` 在临时克隆库实测，测完清理临时库）与 `scripts/inspect_current_mind.py`。

### 8 个领域插件包（`src/companion_daemon/world_v2/plugins/`，仅 World V2）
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
