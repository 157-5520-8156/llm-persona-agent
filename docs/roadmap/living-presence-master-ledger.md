# Girl-Agent 活人感仿真总账本（Living-Presence Master Ledger · v3 架构兼容精炼版）

> **定位**：本项目唯一的“拟真人 / 数字生命”全景设计总账与勾选看板。以后无论你还是任何 AI（Gemini / Claude / Codex）接手开发，**开干前先查本表、做完后回本表画 `[x]` 并补实证**，既不漏掉强普适性好设计，也绝不把过时化石或已做完的旧账重新挖出来。
>
> **审计与兼容性体检基线**：2026-11-21 · 仓库 `/Users/geoff/Projects/Girl-Agent` 分支 `main`（当前基准架构：`slim4 + unified_pre_impulse` + 八大器官 `world_v2/plugins/*` + `ADR-0021~0026` + `d8636759` 亚秒检查点 + `fe8f3c9b` 6D 心理共振 + `b858687a` 日历节律 + 云端 `media-v2`）。
> 盘点覆盖 **全仓 26 篇 ADR + 全量 `docs/` + 8 个历史 Antigravity 主会话 + Codex 历史线程/记忆库 + Claude Code 历史会话 + 现行 `.py` 源码逐条核实 + 生产库 `data/companion.epoch2.sqlite`（`126,232` 事件）**。
>
> **上位约束**：所有条目必须同时遵守 [`AGENTS.md`](../../AGENTS.md) 与 [`ADR-0010`](../adr/0010-controlled-high-variance-character-agency.md) —— **系统只提供高普适性的客观事实、记忆结构、注意力视野、具身约束与后果闭环，绝不用 `if/else`、话题轮盘、禁词表或话术脚本替角色做语义决定。**

---

## 状态与扩展性图例（严禁拿“旧文档/Schema”冒充“现行兼容待办”）

| 标记 | 含义 | 判定门槛 |
|---|---|---|
| `✅ 已采纳并运行` | 现行主干已落地跑通 | 代码已合入 `main` + 有线上 `epoch2` 或隔离克隆实证 |
| `🟡 现行真断点 / 饿死 / 沉睡` | 兼容现行架构，但真没活起来 | 经 `.py` 源码与 `epoch2` 逐条验真，确属当前主干真实断点 |
| `⬜ 兼容现行架构 · 待实现` | 纳入必做勾选清单 | 经心理学/论文/业内验证、与 `slim4 + 插件` 100% 兼容的高普适性原语 |
| `🚫 踩坑弃用 / 实验证伪` | 历史红线，严禁重挖 | 已被同条件实验证伪或违背 `AGENTS.md` |
| `🗃️ 过时淘汰 / 架构不兼容` | 旧时代产物，不再实现 | 已被新架构替代或与 `slim4`/叙事优先底座冲突，留档防复辟、择机删死代码 |

- **`[可扩展底座]`**：改一次惠及多类真人行为、天然泛化到任意角色/多主体、100% 模型无关。
- **`[独立子机制]`**：针对特定表达媒介或边界的能力组件。

---

## 一、六大活人感北极星总看板（原 5 方向 + 新立方向 6）

> 详细验收用例见 [`living-presence-north-star.md`](./living-presence-north-star.md)。

| 方向 | 核心目标 | 当前进度 | 线上 `epoch2` 体检实况（2026-11-21） | 关联执行波次 |
|---|---|---|---|---|
| **方向 1：异步与不对称节奏** | 打破 100% 语义顺从 + 乒乓球式工整回球（走神补接、话题惯性、忙困掉帧、二次追发） | `🟡 2/4 基础设施落地` | `embodied_friction` + `shape` + 逐泡 ID 已上线，打断重估已有实证（`ExpressionRepinReserved=21`）；但课后 `come_back` 线上闭环、真正 `silent` 终态与二次补话待补齐 | **Wave C3** |
| **方向 2：私密共同文化（Idioculture）** | 长出只属于你们俩的专属老梗、旧账、暗号与共同审丑 | `🟡 1/2 通道通、存量 0` | `spontaneous_recall.py` 饥饿 bug 已修，但 `epoch2` 长期理解中 `shared_callback=0`（被 19:1 自身事件饿死） | **Wave A1 / C2** |
| **方向 3：真实人类互联网粗粝原汁** | 引入未经 AI 改写的真实网友/内容原汁，打破 99.9% 自产自噬玻璃罩 | `🟡 1/2 已通但单源` | B 站原句/神评/弹幕直达已实测通过；但 `external-perception-sources` **16 个源仅开了 1 个（B 站热门前 20）** | **Wave B2** |
| **方向 4：盘活跨模态“活人武器库”** | 语音、表情包、贴表情、戳一戳、2 分钟撤回、随手拍自然切换 | `🟡 基础设施全、线上沉睡` | **`epoch2` 1,013 气泡**：`voice=5`、`sticker=4`、`cq_reply=1`、`poke=1`、`reaction=0`、`recall=0`；**近 3 周照片选片 35/35 全 `declined`，最近 10 条 `ImageEvidenceDeclared` 中 7 条环境/物件为空** | **Wave C1 / C2** |
| **方向 5：生活弧光起伏与真翻篇** | 已提琐事退居底色，结案事件彻底翻篇，不每轮报菜名 | `🟡 1/2 已验，长线观察` | 4 条防滚雪球硬铁律 + 14 天结案坐标退场 + 6D 因果弧线共振已上线；NPC 生态停摆需修活 | **Wave B1 / B3** |
| **方向 6：十类人类对话全频谱覆盖** | 突破“只分享自己生活”，覆盖谈论对方、谈心、观点、求助、吃瓜、畅想、怀旧、元关系 | `⬜ 刚完成全面拆解` | `epoch2` 记忆候选 `898 自身 vs 48 对方`（**19:1 偏食**）；主动潜念采样漏喂对方与观点、且误压倾诉 | **Wave A1–A3 / B1–B3** |

---

## 二、真人十块聊天形态 → 全员拆解为兼容现行架构的强普适性原语

> 基于 **Goldsmith & Baxter (1996)** 29 种日常对话事件、**Reis & Shaver IPMI**、**Gottman Bids**、**Dunbar 社会梳理**、**CHI 2025 *Inner Thoughts***、**arXiv:2611.05731 *Pro-Memory*** 与 **UIST 2024 *ComPeer***。
> **每一块都落到与当前 `slim4 + 插件` 架构无缝兼容的代码原语，全部进入勾选清单。**

| 勾选 | ID | 聊天形态 | 底层心理学 / 论文机制 | 当前状态 | 强普适性代码实现原语（全员落代码） | 可证伪验收标准 |
|---|---|---|---|---|---|---|
| `[ ]` | **C1** | **分享自己生活 / 见闻** | Everyday Recapping / Sacks Tellability | `🟡 偏重但发图空心化` | ① 已修 `proactive:source-binding-invalid` (`5e6471c9`)；② **修通生活照 35/35 `declined` 与 `ImageEvidenceDeclared` 70% 环境/物件空心化**（补足非自拍/后摄/物件线索）；③ 保持 `shareable_visual_moments` 轻入口 | 主动分享稳定送达，自然穿插后摄/环境/随手拍，不报菜名 |
| `[ ]` | **C2** | **谈论对方 / 惦记他的近况** | Prospective Memory (`Pro-Memory` / `ComPeer`) | `🟡 19:1 饿死+漏传` | ① **`memory_consolidation_runtime.py` 物理拆桶**终结 `898:48` 饿死；② **`latent_impulse_sampling.py` 全视野开窗**（补传 `counterpart_recent_claims_and_facts` 与理解切面）；③ **`social_initiative.py` 前瞻性线索浮现（Prospective Cue Projection）**：将带时间/悬念的 `prospective_concern` 在 1–3 天空闲间隙作为平等客观线索摆进桌面 | 跨日记得对方提过的发烧/考试/日程，合适间隙自然顺口问后续；无真实线索 0 尬问 |
| `[ ]` | **C3** | **谈心 / 倾诉脆弱与两难** | Self-Disclosure Reciprocity & IPMI + Felt/Displayed Affect | `🟡 被误伤压抑` | ① 修正 `latent_impulse_sampling.py:341`（区分“勿把对方误当当事人”与“愿意找朋友倾诉/商量”）；② **主动潜念采样升级四路正交抽签**（涵盖轻分享 / 惦记对方 / 内心两难与观点触动 / 沉默，自赋权重 `p^0.75`）；③ `world_outlook` / `campus_life` 开放机会允许产**无标准答案的小两难**；④ 深聊时不被 `shape` 硬压篇幅 | 有真实委屈或两难时自然展露或接住对方低落；平淡日常绝不假深沉 emo |
| `[ ]` | **C4** | **聊观点 / 审美碰撞 / 共同看世界** | Self-Expansion (Aron) & Taste Formation | `⬜ 燃料断档` | ① 拆桶让 `personal_taste` 从 0 稳定沉淀；② 拓宽 `external_world_perception`（突破单一 B 站热门前 20，接入贴合人设的合规书影/文化/社会观察源并保网友原汁）；③ `external_perception_attention` 将真实审美直觉沉淀进 `personal_taste` | 主动或顺势聊出对书影/热点/观点的鲜明立场，甚至温和争论，不端水 |
| `[ ]` | **C5** | **求助商量 / 共同出主意** | Interpersonal Coping (Zaki & Williams) | `🟡 缺视野入口` | ① 解除 `latent_impulse_sampling.py` 对“自身决策犹豫”向对方开口的隐性抑制；② 在生活生态与潜念采样里保留未拍板的真实小纠结（挑东西、回室友消息、日常二选一）供自然抛给对方参谋 | 遇到拿不准的小事时偶尔自然丢一句“帮我拿个主意/要是你会怎么回” |
| `[ ]` | **C6** | **纯闲扯 / 互损 / 情绪撒娇 / 接梗** | Phatic Communion & Gottman Bids | `🟡 纯文字偏重` | ① 已有 `writeprint_v2` + 去吐槽过热 + `shape`；② 排查并降低 `reaction / poke / sticker / recall` 线上触发阻力（当前 `reaction=0`、`poke=1`）；③ 落地 **`collect_sticker` + `sticker_note` 动态收藏用户表情包** | 高频自然出现极短 1 句、单表情、贴 reaction、戳一戳或复用对方梗图互损 |
| `[ ]` | **C7** | **聊第三方 / 轻松吃瓜吐槽** | Social Triangulation & Gossip (Goldsmith & Baxter Top 1) | `🟡 NPC 生态停摆` | ① **修活 `npc_ecology.py`**（解决 `NpcStateChanged` 自 2026-10-24 停摆）；② 补齐动态 NPC 连续性与**主角→NPC 独立慢关系**；③ 释放“先甩半句钩子确认在场、再讲瓜”的自然节奏与鲜活 NPC 日常切片 | 能自然拉着用户吃瓜吐槽室友/社团某人新鲜事，同一 NPC 跨周人物与关系一致 |
| `[ ]` | **C8** | **一起畅想 / 做白日梦 / 轻计划** | Shared Future Projection & Making Plans | `⬜ 缺数据切面` | ① 在 `memory_understandings` 增设 **`shared_wishlist` 轻畅想切面**（严格隔离硬 `Commitment`，并隔离梦境/假设命名空间）；② 纳入 `spontaneous_recall.py` 轮换与潜念采样 | 隔周能在合适时机自然接上先前一起瞎畅想的念头，且绝不伪造成真实已定日程 |
| `[ ]` | **C9** | **共同翻旧账 / 怀旧再加工** | Idioculture & Reminiscing (B38 / B70 / B71) | `🟡 存量 0 + 缺专属日期锚` | ① 拆桶使 `shared_callback` 从 0 沉淀，支持采纳→复用→自然淡化闭环；② 在已有 `b858687a` 节假日锚点基础上，补齐**两人专属日期稀疏触点**（生日/相识/共同记忆周年）进入 `ambient_presence` | 数周后在无关新话题顺口翻出专属老梗/旧账；遇到专属日期可自然触景生情或略过 |
| `[ ]` | **C10** | **元关系对话与小摩擦修复** | Bayesian IWM + Metacommunication + Self-Aftermath (B32/B36) | `🟡 缺自身表达回流` | ① 已有 `homeostatic_tension` + `private_impression_reflection` + `ambiguous` 已解锁；② **补齐 B32/B36“已发出自身表达的事后回流”**（允许对刚发出的重话/玩笑事后自省、撤回或补台阶）；③ **离线反思同步联动情绪**（同一次调用零成本产出 `affect_transition`，“越想越气/越想越释怀”） | 能自己意识到“刚才说重了”而在撤回窗重发或事后给台阶；独处反刍后情绪与关系认知同步演化 |

---

## 三、全史设计兼容性审计总表（精炼 66 单元：五态清晰分流）

> 本次专门对早期文档（2026-07~10）与跨会话旧想法做了**现行代码 + `epoch2` 兼容性核验**：把 **6 项其实已做完** 的升格/核销，把 **6 项与现行 `slim4`/叙事优先架构冲突的化石** 移入专门淘汰表 `🗃️`，把 **5 项仍有用但老壳子过时的设计** 脱壳重构。

### 表 A：已采纳并稳定运行的核心机制（`✅ 19 项`）

| # | 机制名称 | 扩展性 | 权威真源 / 源码位置 | 生产实证状态 |
|---|---|---|---|---|
| A01 | World V2 事件溯源账本、CAS、Effect-once 与亚秒级增量检查点冷重放 | `[可扩展底座]` | `ADR-0004/0010/0016`, `d8636759`, `sqlite_ledger.py` | 生产 126k+ 事件稳定运行，`replay_state_checkpoints=15`（原 81s 冷启动已解决） |
| A02 | 八大器官插件化 Harness（领域解耦） | `[可扩展底座]` | `src/companion_daemon/world_v2/plugins/*` | 8 插件全部注册就绪（`83676277` 已清理 350k+ LOC 死代码） |
| A03 | `slim4 + unified_pre_impulse` 统一前缀两段一闪念 | `[可扩展底座]` | `unified_pre_impulse.py`, `inbound_author.py` | Pass 2 KV Cache `98.9%–99.4%` |
| A04 | Hot-Leaf (`T=1.2, top_p=0.78`) / Cold-Writer (`<=0.75`) 分域采样 + 4 条防滚雪球硬铁律 | `[可扩展底座]` | `llm.py`, `structured_role.py`, `fuzzy_trace_hygiene.py` | 乱词 `0/9`、`audit_slim4_context_health` 0 违规 |
| A05 | 通用多主体离线慢变量、稳态张力（`homeostatic_tension`）与自然暧昧阶段解锁 | `[可扩展底座]` | `plugins/affect_relationship/`, `relationship_reducers.py:39` | `RelationshipSlowVariableAdjusted=94`、`PrivateImpressionAccepted=179`；`ambiguous` 已不再被契约锁死（仅 `lover` 需确认） |
| A06 | 通用具身物理摩擦投影器 + 节假日/考试周/活动阶段日历节律 | `[可扩展底座]` | `plugins/campus_life/embodied_friction.py`, `fate_world/walking_in.py` (`b858687a`) | 课中实测精准压缩字数并排定下课 `come_back`；常规节日/考试周/课间空档已上线 |
| A07 | 零词汇个人写印反差观察（`writeprint_v2`） | `[可扩展底座]` | `counterpart_rhythm_contrast.py` | 3/3 命中微弱语气漂移、0/3 误报 |
| A08 | B 站自主冲浪与网友原声/神评/弹幕粗粝原汁直达 | `[可扩展底座]` | `external_world_perception/bilibili.py`, `plugins/perception_bilibili/` | `epoch2` `ExternalPerceptionRecorded=353`，克隆实测自然拆台 |
| A09 | 豆包 Seed-ICL 2.0 自然口语停顿语音引擎 | `[独立子机制]` | `plugins/voice_doubao/__init__.py` | 合成与发送闭环可用（线上待提频） |
| A10 | 来源绑定增量长期理解、前史故事阅读与三层记忆树 | `[可扩展底座]` | `ADR-0021~0024`, `ad55404d`, `memory_understanding.py` | `MemoryCandidateReviewed=1664`，支持引文校验与撤回失效 |
| A11 | 多线滚动命运大纲与条件后果重规划 | `[可扩展底座]` | `ADR-0025/0026`, `world_outlook_runtime.py` | 365–730 天滚动覆盖，已通过反事实验收 |
| A12 | 重大生平迁移主客观分权 + 结案坐标 14 天退场 + 工作记忆大意渐变 | `[可扩展底座]` | `campus_life/__init__.py`, `ca24f8c5` | 通用坐标 head、14 天退场与 46 字工作记忆大意已上线 |
| A13 | QQ 逐泡 `inbound_bubble_ids` 透传、引用回复与尾部调色盘 | `[独立子机制]` | `qq_ingress_policy.py`, `inbound_context_window.py` | 盲障已摘除、单测全绿 |
| A14 | 信息差警觉精确守卫（剥引号+禁夹虚词+分句归属） | `[独立子机制]` | `plugins/memory_atlas/__init__.py` | 误报从 5/9 降至 0/9，真实探询 100% 保留 |
| A15 | 主动联系 60 分钟跨窗口感知携带与严格排序校验 | `[独立子机制]` | `social_initiative.py`, `proactive_action.py` (`5e6471c9`) | 157 测试全绿，已修 `source-binding-invalid` |
| A16 | 6D 心理共振与语义同构记忆召回（前史因果弧线 + 运行时理解共振） | `[可扩展底座]` | `fe8f3c9b`, `autobiographical_traces.py`, `recall_runtime.py:1247` | 已按 6 维心理共振与 `semantic-isomorphism` 跨事件唤起同构往事 |
| A17 | 对称结构化事实抽取协议（用户 / 角色自身 / 常驻 NPC） | `[可扩展底座]` | `fact_draft_adapter.py:556-565` | 已解除早期单边 `retain=false` 禁令，明确包含日程/偏好/物品等 |
| A18 | 云端写实手机摄影管线 `media-v2`（`gpt-image-2` + `ArkSeedream` ISP 写实 + `body_detail`） | `[独立子机制]` | `36104e21`, `90af3c34`, `ecae08a8`, `event_media.py` | 全面取代旧本地 SDXL 路线，支持手机 ISP 写实与全焦段/局部特写 schema |
| A19 | 8 维情绪三级半衰期（1h / 4h / 12h）+ 第一人称躯体体感投影 | `[可扩展底座]` | `affect_target_bounds.py`, `plugins/affect_relationship/walking_in.py:358` | 8 维基础情绪（含孤单/想念、悬心、委屈、闷气）与躯体体感已运行 |

---

### 表 B：经代码与 `epoch2` 验真的现行架构真断点（`🟡 11 项` — 真正要清的债）

| 勾选 | ID | 机制名称 | 扩展性 | 现状与验真断点（源码 + `epoch2` 铁证） | 归属波次 |
|---|---|---|---|---|---|
| `[ ]` | **B01** | **记忆整理 19:1 偏食饿死对方切面** | `[可扩展底座]` | `memory_consolidation_runtime.py` 已有 7 切面，但 `epoch2` `898 自身 vs 48 对方`，`counterpart_portrait / prospective_concern / open_curiosity / personal_taste / shared_callback` 近空 | **Wave A1** |
| `[ ]` | **B02** | **主动潜念采样漏喂对方与观点、且误压倾诉** | `[可扩展底座]` | `latent_impulse_sampling.py:171-345` 仅传自身生活/照片/B站，漏传对方近期事实与理解切面，第 341 行副作用压抑向朋友吐露/商量 | **Wave A2** |
| `[ ]` | **B03** | **NPC 生态停摆 + 主角→NPC 独立慢关系未接通** | `[可扩展底座]` | `NpcRegistered=37`（至 11/21），但 **`NpcStateChanged` 自 2026-10-24 停摆**；且主角→NPC 仍为派生读法，缺动态 NPC 位置/生活线与慢关系闭环 | **Wave B1** |
| `[ ]` | **B04** | **生活照 35/35 `declined` + 视觉证据 70% 空心化 + 评价回流（B46）** | `[可扩展底座]` | 11/2 后 `MediaDeliveryShared=0`，近 35 次全 `declined`；验真发现**最近 10 条 `ImageEvidenceDeclared` 中 7 条 `env=None, objs=[], body_detail=None`**，且角色实测吐槽“不想发带脸自拍，只愿发后脑勺课堂”；另缺照片被评价后的情绪/记忆回流 | **Wave C1** |
| `[ ]` | **B05** | **跨模态武器库线上沉睡 + 双向撤回体验闭环** | `[独立子机制]` | 1,013 泡中 `voice=5 / sticker=4 / cq_reply=1 / poke=1 / reaction=0 / recall=0`；出站撤回 0 触发，入站 `friend_recall` 微反应与语音高频质地未闭环验收 | **Wave C2** |
| `[ ]` | **B06** | **外界感知 16 源只开 1 源（偏单调搞笑）** | `[可扩展底座]` | `configs/external-perception-sources.bilibili.json` 16 源中 15 个关闭，仅剩 B 站热门前 20；缺贴合人设的书影/文化/社会观察公共源 | **Wave B2** |
| `[ ]` | **B07** | **方向 1 异步节奏线上闭环缺口（课后 `come_back` / 真 `silent`）** | `[可扩展底座]` | 修正：`reconsideration` 已有 `ExpressionRepinReserved=21` 并非 0；但课中排定的 `come_back` 缺线上投递实证、真正 `silent` 终态与自然冷场仍为 0 | **Wave C3** |
| `[ ]` | **B08** | **反思只动认知/慢变量、不同步动情绪（“越想越气/释怀”）** | `[可扩展底座]` | `private_impression_producer.py` 已读取 `affect` 与更新慢变量，但尚未在同一次反思中零成本同步产出 `affect_transition` | **Wave A3** |
| `[ ]` | **B09** | **检索时间分桶 + 长对话 Episode 切片过碎（45min / 仅 8 行）** | `[可扩展底座]` | `recall_index.py` 缺时间分桶/中文重排资格验证/通用展开；`recall_corpus.py:116-119` 仍按 45 分钟切块且上限仅 8 行，冲散深夜谈心/吵架情绪弧线 | **Wave D1** |
| `[ ]` | **B10** | **`we_are` 关系明示稀缺 + 亲密内容级同意合同（B57/B61）** | `[独立子机制]` | `we_are` 生产极少触发；P3 私密媒体车道已开（`WORLD_V2_ADULT_MEDIA_ENABLED=true`），但缺正式 Adult Eligibility 与内容级双方同意合同 | **Wave C3** |
| `[ ]` | **B11** | **前缀缓存防腐烂 CI 守卫 + 缓存命中率归因看板** | `[可扩展底座]` | 近 14 天 `epoch2` 账单显示真正开销大头是 `proactive_contact`（缓存命中 `0%–21.6%`）、`world_stimulus_appraisal`（`~19%`）和 `inbound_turn`（`65.3%`），缺“连续两轮前缀逐字节一致”CI 防腐烂守卫与按模块归因看板（已剔除过时的夜间错峰折扣假设） | **Wave D2** |

---

### 表 C：100% 兼容现行 `slim4 + 插件` 架构的待建强普适性原语（`⬜ 13 项`：11 项近中期 + 2 项远期）

| 勾选 | ID | 机制名称 | 扩展性 | 心理学 / 业内来源 | 与现行架构完全兼容的落地方式 | 归属波次 |
|---|---|---|---|---|---|---|
| `[ ]` | **N01** | **前瞻性记忆线索唤醒器（Prospective Cue Projection）** | `[可扩展底座]` | `Pro-Memory` (arXiv:2611.05731) / `ComPeer` (UIST 2024) | 将 `prospective_concern` 中对方提过的近况/节点转化为带时间窗的只读客观线索，在 1–3 天空闲间隙自然投影进 `ambient_presence`；问不问归角色 | **Wave A2** |
| `[ ]` | **N02** | **潜思蓄水池 + 主动四路正交潜念抽签 + 悬念讲瓜/日常求助视野** | `[可扩展底座]` | `Inner Thoughts` (CHI 2025) / 行为 #10/#19 | 升级 `latent_impulse_sampling.py` 为四路正交心理视角（日常分享吃瓜 / 惦记对方 / 内心两难与观点 / 沉默，自赋 `p^0.75`）；保留未拍板小纠结供抛给对方参谋，并释放“先甩半句钩子确认在场再讲瓜”节奏 | **Wave A2 / B2** |
| `[ ]` | **N03** | **已发出自身表达的事后回流（Delivered Self-Expression Aftermath, B32/B36）** | `[可扩展底座]` | `human-chat-behavior-coverage.md` 红缺口 #1/#7 | 当她刚发出高张力回复、重话或过火玩笑后，将已送达自身表达合法接入事后自省/2 分钟撤回窗机会（带防自循环冷却），使她能真实后悔、撤回重发或补台阶 | **Wave A3** |
| `[ ]` | **N04** | **共同畅想切面（`shared_wishlist`）+ 想象/梦境隔离命名空间** | `[可扩展底座]` | Goldsmith & Baxter (1996) / `girl-agent-design-intent.md` | 在 `memory_understandings` 增设轻畅想切面并与硬 `Commitment`/事实严格隔离（同步取代重型 `Aspiration Authority`），纳入 `spontaneous_recall` 轮换 | **Wave A1** |
| `[ ]` | **N05** | **两人专属日期稀疏记忆触点（生日/相识/共同记忆周年）** | `[独立子机制]` | `human-chat-behavior-coverage.md` B70（常规节日已由 `b858687a` 落地） | 在已有 `_calendar_day_phrase` 之上，补齐生日、相识周年、共同经历周年作为低频客观日历锚点进入 `ambient_presence`（绝不写死祝福模板） | **Wave B3** |
| `[ ]` | **N06** | **可修正自我认识层（Revisable Self-Narrative, B76）** | `[可扩展底座]` | `human-chat-behavior-coverage.md` 红缺口 #6 | 在 `MemoryUnderstanding` 中建立可被新经历修正/推翻的 `self_narrative` 切面（与静态 `character.yaml` 基底解耦），实现“真实经历改变她怎么看自己” | **Wave B3** |
| `[ ]` | **N07** | **动态学习并收藏用户表情包（`collect_sticker` + `sticker_note`）** | `[独立子机制]` | `qq-agent-conversational-expression-2026-10-21.md` | 复用现有 `qwen3-vl-plus` 视觉理解，允许角色自主决定把用户发来的好玩表情包收进本地库、写用法笔记并做常用+探索轮换 | **Wave C2** |
| `[ ]` | **N08** | **真实异步二次补话（Persistent Sub-Minute Continuation）** | `[独立子机制]` | `docs/research/conversation-rhythm.md` / 北极星方向 1 | 实现“先秒回一句本能短反应 → 隔十几秒想到新点再追发一条”，带跨轮取消 token 与重启恢复 | **Wave C3** |
| `[ ]` | **N09** | **轻量多主体信息差扩展（基于现有 `disclosure_ledger`）** | `[可扩展底座]` | `girl-agent-design-intent.md` §11.8.3 轻量化适配 | 不建重型认识论全图谱；直接在现有 `plugins/memory_atlas/disclosure_ledger.py` 与 `npc_ecology` 上补主语归属（谁知道/谁不知道哪件事），支撑吃瓜、秘密与误会 | **Wave B1** |
| `[ ]` | **N10** | **心事类天级半衰期（24–48h）+ 进/出戒备非对称迟滞** | `[可扩展底座]` | `high-fidelity-companion-emotion.md` + `AGY-ea7b392c` 轻量适配 | 不建双轨 PAD；直接在现有 `affect_target_bounds.py`（当前最高仅 12h）与 `homeostatic_tension.py` 上增加心事/委屈天级半衰期与非对称迟滞（已核实警示词不在角色 Prompt 内） | **Wave D1** |
| `[ ]` | **N11** | **原文窗滑出无缝消化不变式（Rolling Gist 轻量瘦身版）** | `[可扩展底座]` | `AGY-ea7b392c` §4 适配 `ADR-0021` + `slim4` | 弃用旧四层日记/周记金字塔（避免与 `MemoryUnderstanding` 双轨打架）；只守一条不变式：对话滑出最近原文窗前必已被 `MemoryUnderstanding` 消化或收进不截断的 Episode | **Wave D1** |
| `[ ]` | **N12** | *(远期)* ConStory-Bench 证据对审计 + 14 天纵向双盲评测体系 | `[可扩展底座]` | `long-horizon-story-system` / 行业基准 | 用前后证据对 + `event_time`/`known_at` 做跨月矛盾审计，配合多周真人抽样与匿名双盲评测 | **Wave D3（远期）** |
| `[ ]` | **N13** | *(远期)* 微信多端同魂 + 确认门控只读 MCP Seam + 通用化多角色底座（`ChatAI` 思路） | `[可扩展底座]` | `docs/roadmap.md` Phase 6–7 / `AGY-4537a6e1 [11-17]` | 未来走出单人物女性向后，复用于多端同魂、外部只读能力与“经历塑性格”通用人格底座 | **Wave D3（远期）** |

---

### 表 D1：历史踩坑弃用 / 实验证伪红线（`🚫 17 项` — 严禁重挖）

| # | 弃用/证伪方案 | 证伪证据 / 踩坑根因 | 替代正解 |
|---|---|---|---|
| D01 | 旧版规则式“注意力读延迟”矩阵（`attention-read-delay.md`） | 用时段/活动/情绪推“没看手机”与回复时机，越权替角色做决定且伪造无来源事实 | 原生具身摩擦投影 + 角色自主 `later/silent` |
| D02 | 静态 `speech_examples` / `style_rules` / “受冷落先刺半句再软”公式 | 导致模型机械复读与每轮固定套路坍缩（`a6cf3a99` 移除） | 保持 `character.yaml` 空示例 + 第一人称生活入戏认知 |
| D03 | 禁词表 / 正则改写回复 / `if/else` 行为脚本或话题轮盘 | 触发“粉红大象”反效果且违背 `AGENTS.md` 角色自主铁律 | 纯统计/注意力层自愈（`fuzzy_trace_hygiene.py`）+ 数据视野供给 |
| D04 | 对话 LLM 定制 LoRA 微调 / 绑定冷门第三方采样代理 | 锁死单代底座权重、无法承载动态新事实与隐私撤回、维护成本极高 | 100% 模型无关的 Harness 层机制 |
| D05 | 单轮 JSON 改“原生多轮 `user/assistant` 聊天尾” | DeepSeek 同条件 A/B 证伪：无法消掉权重层三段式与修辞指纹 | 维持 `slim4` 压缩线缆 + 稳定 KV 前缀 |
| D06 | `WORLD_V2_NL_FIRST_INBOUND_ENABLED`（含同前缀复用版） | `epoch2` 9 轮 A/B 证伪：Pass 2 缓存跌至 `41.6%–61.7%`、成本暴涨 `+123%`、Markdown 泄漏 | 主干专注 `slim4 + unified_pre_impulse`（Pass 2 缓存 `~99.2%`） |
| D07 | 跨家族轻模型 Best-of-N 盲选（GLM / 1.7B） | 增加延迟与调用成本，轻模型裁判倾向选择“安全平淡”回复 | 单主体两段一闪念 + 尾部采样控制 |
| D08 | 跨模型“脑嘴分离” / `decoupled_replyer` | 碎片上下文破坏单一连续主体统一性与高博弈分寸 | 坚持单一完整连续主体（`.env` 保持 `false`） |
| D09 | `style_memory.py` 自产自销句库（`enable_self_style_anchors`） | 1v1 私聊把自身历史回复回灌上下文，形成 AI 味自我回声室与串戏 | 显式关闭（`enable_self_style_anchors=False`） |
| D10 | Pass 1 `tone_feel` RSA 语气判别槽位 | 30 轮离线对照证伪：对常见公文冗余、对底座默认腔同样盲视 | 零成本纯统计写印偏移 `writeprint_v2` |
| D11 | DeepSeek `frequency/presence_penalty` 与 `T=1.2 + top_p=0.92` | 前者官方 API 已废弃为 no-op；后者尾部过宽致 `~35%` 中文长尾乱词 | `T > 1.05` 时自动收紧 `top_p=0.78` + `fuzzy_trace_hygiene.py` |
| D12 | 本地小模型（1.7B / 7B Qwen）同步语义来源审查 | 24GB 机器 Metal OOM、生成 >120s、7B 漏判 5/6 语义维度并反向误拒合法 claim 致全链失声 | 云端抽样审查 + 结构门禁，已整体退役同步本地审查 |
| D13 | 宿主侧语义篡改降级（删非法 claim 保原话 / 补 `now` / 模板代说） | 删除引用不使编造事实合法；本地模板冒充角色严重违背 ADR-0010 | 同模型一次受约束重选，仍失败记技术失败并重试 |
| D14 | 整套外部框架作第二写权威（Mem0 / Graphiti / Letta / Hindsight 服务 / Drama Manager） | 破坏事件溯源/CAS/effect-once/隐私边界；剧情导演强收束违背角色自主权 | 只借鉴数据结构与机制模式，唯一写权威永远归 World V2 Ledger |
| D15 | 外界感知非法反爬（个人 Cookie / 模拟登录 / 公共 RSSHub 抓全文）与低阈值反思自循环 | 违背平台条款、路由漂移污染事实层；6000 低阈值反思与停机补跑酿成 166 次风暴 | 仅接官方/公开合规接口 + 反思阈值与过期跳过守卫 |
| D16 | 阿里云百炼对话 LoRA 夜间微调（`qwen3-14b / qwen3.5-27b`，D04 实测血泪） | `AGY-180dc086 [2026-11-12]` 单晚烧掉 ¥300+，OOD 盲测未显著优于原版底座，用户明确否决（脚本仅归档） | 死守 100% 模型无关 Harness 层优化 |
| D17 | 照搬外部伴侣项目（MaiBot / DSH-Bili-Scroll / 大肥鱼）无来源旁路状态机与随机口癖库 | 无来源口癖库与旁路好感脚本违背 `AGENTS.md` 与 World V2 单一真源，易复读脱戏 | 只吸收外生感知/产品启发（如 B 站原汁弹幕神评），状态全走 World V2 账本 |

---

### 表 D2：因架构演进而过时 / 不兼容的淘汰旧案（`🗃️ 6 项` — 明确不再建，择机清死代码）

> 这些设计提出时有其历史背景，但**项目已完成向 `slim4 + 插件化 + 叙事优先（ADR-0021~0026）+ 云端 media-v2` 的演进**。继续硬塞它们只会造成双轨真源冲突与复杂度回潮。

| # | 旧时代设计 / 残余开关 | 过时 / 不兼容根因 | 已被现行架构中谁替代 | 后续处置 |
|---|---|---|---|---|
| **O01** | `.16` 四域权威（`Goal / Location / Resource / Attention`） | `LocationAuthority` 早已删除；其余三域 126k 事件全 `0`。属早期重型确定性世界模拟范式，与当前叙事优先架构冲突 | `world_outlook`（`ADR-0025/0026`）+ `plugins/campus_life` + `embodied_friction.py` | 不再建 producer；Wave D2 择机清理残余死 reducer |
| **O02** | 早期休眠开关（本地 1.7B `text_endpoint` / `reply_splitter` / `expression_episode_mode`） | 本地 1.7B 已退役；外部拆泡已被原生多泡替代；流式首帧表达与 `slim4` + `world_claims` 来源闭包冲突 | `slim4 + unified_pre_impulse`（Pass 2 缓存 99%）+ 原生多泡（注：`QQ_C2C_TYPING_HARD_HOLD` 保留为纯按需开关） | Wave D2 直接移除废弃分支与配置项 |
| **O03** | `celia_v2` 本地 SDXL LoRA 视觉管线 | 现行代码已 `0 hits`，本地 SDXL 维护重、画质与手机写实度远不如新管线 | 云端 `media-v2`（`gpt-image-2` + `ArkSeedream` ISP 写实直出，`ecae08a8`/`90af3c34`） | 永久淘汰 |
| **O04** | 独立重型心愿机（`Aspiration Authority`）+ 旧版 `memory_representation_draft` | `Aspiration*` 在 126k 事件中全 `0`；`memory_representation_draft.py` 已在 `83676277` 删除。再立独立心愿事件族会与大纲和长期理解双轨打架 | `world_outlook` 多线命运大纲 + `ADR-0021` `MemoryUnderstanding` + 轻量 `shared_wishlist`（N04） | 不再激活旧事件族；择机清理空壳引用 |
| **O05** | 重型确定性物品/托管账本（`Entity / Possession / Custody`）+ 现实冲突编译器 | 源自早期强规则模拟设想（`girl-agent-design-intent.md` §11.8），硬接会大幅膨胀 `slim4` 并与叙事状态冲突 | `FactCommittedV2`（已含 `possessions`）+ `MemoryUnderstanding` + 具身摩擦 | 永久淘汰重型版本 |
| **O06** | 独立“真未读延迟”模块 / 四层“日记→周记→人生阶段”金字塔 / 双轨 PAD 模型 / DeepSeek 夜间错峰折扣 | 与现有 `embodied_friction`、`ADR-0021` 三层记忆树、8 维体感情绪重叠冲突；DeepSeek 官方早已取消夜间折扣且后台作者已切 `GLM-5.3-Flash` | 精华部分已脱壳吸收进 **B07 / N10 / N11 / B11**，不再照搬旧壳子 | 永久淘汰旧壳子 |

---

## 四、精炼施工波次（仅剩 22 项近中期 + 2 项远期，一路画勾）

把验真后真正兼容、值得落地的 **`11 🟡 + 11 ⬜`（22 项核心项）** 收敛为 **4 个干净无冲突的施工波次**：

1. **Wave A（信息对称 & 十类对话核心引擎 — 投入产出比最高，建议立刻开干）**
   - `A1`（B01 + N04 + C2/C4/C8/C9）：**记忆整理物理拆桶**（终结 `898:48` 偏食）+ **新增 `shared_wishlist` 轻畅想切面与想象/梦境隔离命名空间**。
   - `A2`（B02 + N01 + N02 + C2/C3/C4/C5/C8）：**主动潜念全视野开窗 + 四路正交潜念抽签 + 前瞻性线索浮现（Prospective Cue）+ 释放日常二选一求助与悬念讲瓜节奏**，同时解除第 341 行对倾诉/商量的误压。
   - `A3`（B08 + N03 + C10）：**离线反思同步联动情绪（“越想越气/释怀”）+ 已发出自身表达的事后回流（B32/B36）**。
2. **Wave B（世界活水 & 长期成长）**
   - `B1`（B03 + N09 + C7）：**修活 `npc_ecology.py`（解决 10/24 停摆）+ 主角→NPC 独立慢关系 + 基于现有 `disclosure_ledger` 的轻量多主体信息差标注**。
   - `B2`（B06 + N02 + C3/C4/C5/C7）：**拓宽外界感知源**（突破单一 B 站热门前 20，接入书影/文化/社会观察原汁）+ 生活两难与日常小纠结供给。
   - `B3`（N05 + N06 + C9）：**两人专属日期稀疏触点（生日/纪念日）+ 可修正自我认识层（`self_narrative`, B76）**。
3. **Wave C（跨模态与异步节奏激活）**
   - `C1`（B04 + C1）：**修通生活照 35/35 `declined` 与 `ImageEvidenceDeclared` 70% 环境/物件空心化（补全后摄/环境/物件素材）+ 照片评价心理余波（B46）**。
   - `C2`（B05 + N07 + C6）：**降低 `reaction / sticker / poke / cq_reply / voice / recall` 触发阻力 + 补齐入站 `friend_recall` 微反应闭环 + 落地 `collect_sticker` 动态收藏用户表情包**。
   - `C3`（B07 + B10 + N08 + 方向 1）：**真实异步二次补话 + 线上验收课后 `come_back` 与真正 `silent` 终态 + 补齐 `we_are` 与亲密内容级双方同意合同**。
4. **Wave D（深度检索、情感细腻度与架构大扫除）**
   - `D1`（B09 + N10 + N11）：**检索时间分桶 + 放宽 `recall_corpus.py` 8 行 Episode 截断上限 + 原文窗滑出无缝消化不变式 + 心事天级半衰期（24–48h）与进/出戒备非对称迟滞**。
   - `D2`（B11 + 清理 O01/O02/O04）：**前缀缓存防腐烂 CI 守卫 + 缓存命中率归因看板 + 清理已淘汰的 `.16`/休眠开关/`Aspiration` 残余死代码**。
   - `D3`（N12 + N13，远期）：ConStory 证据对审计与 14 天纵向双盲评测；未来走出单人物女性向时再评估微信第二端与通用化多角色底座。

---

## 五、本账本维护纪律（写给未来的每一个 Agent）

1. **禁止孤儿设计 & 禁止僵尸复活**：任何新想法先查表 D1（踩坑）和表 D2（过时），再登记进本表；凡已被新架构取代的旧设计直接移入表 D2，绝不硬缝双轨。
2. **禁止口头画勾**：把 `[ ]` 改成 `[x]` 时，必须在对应行写明 **commit hash + 实测证据（线上 `epoch2` 事件或隔离克隆对照结果）**。
3. **每次架构大升级后同步减法**：当新底座取代旧机制时，及时把旧条目迁入表 D2 并清理死代码，保持总账本始终轻盈、与 `main` 100% 兼容。
