# Girl-Agent 活人感仿真总账本（Living-Presence Master Ledger）

> **定位**：本项目唯一的“拟真人 / 数字生命”全景设计总账与勾选看板。以后无论你还是任何 AI（Gemini / Claude / Codex）接手开发，**开干前先查本表、做完后回本表画 `[x]` 并补实证**，彻底告别“走 A 分支忘 B 分支、提十个点只做三个、把半成品当已上线、把踩过的坑重新挖出来”。
>
> **审计基线**：2026-11-21 · 仓库 `/Users/geoff/Projects/Girl-Agent` 分支 `main` · 交叉盘点覆盖 **全仓 26 篇 ADR + 全量 `docs/` + 8 个历史 Antigravity 主对话与产出报告 + Codex 历史线程与记忆库（`state_5.sqlite` / `memories_*.sqlite`）+ Claude Code 历史会话 + 线上生产库 `data/companion.epoch2.sqlite`（`126,228` 事件、`1,013` 授权气泡、`946` 记忆候选、`35` 媒体选片尝试）**。
>
> **上位约束**：所有条目必须同时遵守 [`AGENTS.md`](../../AGENTS.md) 与 [`ADR-0010`](../adr/0010-controlled-high-variance-character-agency.md) —— **系统只提供高普适性的客观事实、记忆结构、注意力视野、具身约束与后果闭环，绝不用 `if/else`、话题轮盘、禁词表或话术脚本替角色做语义决定。**

---

## 状态与扩展性图例（严禁拿“有 Schema/测试”冒充“已上线”）

| 标记 | 含义 | 判定门槛 |
|---|---|---|
| `✅ 已采纳并运行` | 生产闭环跑通 | 代码已合入 `main` + 有线上 `epoch2` 或隔离克隆 `QQC2CHost` 实证 |
| `🟡 半成品 / 断链 / 饿死` | 写了但没真正活起来 | 存在代码/Schema，但生产无触发、被挤压饿死、某段停摆、或开关长期关闭 |
| `⬜ 强普适性 · 待实现` | 纳入必做勾选清单 | 经心理学/论文/业内验证、模型无关的高普适性底座原语，尚未写代码 |
| `🚫 踩坑弃用 / 已证伪` | 历史红线，严禁重挖 | 已被同条件实验证伪或违背 `AGENTS.md`，保留反例防止后人重踩 |

- **`[可扩展底座]`**：改一次惠及多类真人行为、天然泛化到任意角色/多主体、100% 模型无关。
- **`[独立子机制]`**：针对特定表达媒介或边界的能力组件。
- **`[踩坑弃用]`**：已证伪路径。

---

## 一、六大活人感北极星总看板（原 5 方向 + 新立方向 6）

> 详细验收用例见 [`living-presence-north-star.md`](./living-presence-north-star.md)。

| 方向 | 核心目标 | 当前进度 | 线上 `epoch2` 体检实况（2026-11-21） | 关联执行波次 |
|---|---|---|---|---|
| **方向 1：异步与不对称节奏** | 打破 100% 语义顺从 + 乒乓球式工整回球（走神补接、话题惯性、忙困掉帧、二次追发） | `🟡 2/4 基础设施落地` | `embodied_friction` + `shape` + 逐泡 ID 已上线；但 `epoch2` 历史上 `reconsideration=0`、真正 `silent` 终态 `0`、课后 `come_back` 待线上实证 | **Wave C3** |
| **方向 2：私密共同文化（Idioculture）** | 长出只属于你们俩的专属老梗、旧账、暗号与共同审丑 | `🟡 1/2 通道通、存量 0` | `spontaneous_recall.py` 饥饿 bug 已修，但 `epoch2` 长期理解中 `shared_callback=0`（被 19:1 自身事件饿死） | **Wave A1 / C2** |
| **方向 3：真实人类互联网粗粝原汁** | 引入未经 AI 改写的真实网友/内容原汁，打破 99.9% 自产自噬玻璃罩 | `🟡 1/2 已通但单源` | B 站原句/神评/弹幕直达已实测通过；但 `external-perception-sources` **16 个源仅开了 1 个（B 站热门前 20）** | **Wave B2** |
| **方向 4：盘活跨模态“活人武器库”** | 语音、表情包、贴表情、戳一戳、2 分钟撤回、随手拍自然切换 | `🟡 基础设施全、线上沉睡` | **`epoch2` 1,013 气泡体检**：`voice=5`、`sticker=4`、`cq_reply=1`、`poke=1`、`reaction=0`、`recall=0`；**近 3 周照片选片 35/35 全部 `declined`** | **Wave C1 / C2** |
| **方向 5：生活弧光起伏与真翻篇** | 已提琐事退居底色，结案事件彻底翻篇，不每轮报菜名 | `🟡 1/2 已验，长线观察` | 4 条防滚雪球硬铁律 + 14 天结案坐标退场已上线（`audit_slim4_context_health` 0 违规）；跨周大事件起伏待持续验收 | **Wave B1 / B3** |
| **方向 6：十类人类对话全频谱覆盖** | 突破“只分享自己生活”，覆盖谈论对方、谈心、观点、求助、吃瓜、畅想、怀旧、元关系 | `⬜ 刚完成全面拆解` | `epoch2` 记忆候选 `898 自身 vs 48 对方`（**19:1 偏食**）；主动潜念采样漏喂对方与观点、且误压倾诉 | **Wave A1–A3 / B1–B3** |

---

## 二、真人十块聊天形态 → 全部拆解为强普适性代码原语（拒绝“提十做三”）

> 基于 **Goldsmith & Baxter (1996)** 29 种日常对话事件（目的性 × 卷入深度 × 情绪效价三轴）、**Reis & Shaver IPMI**、**Gottman Bids**、**Dunbar 社会梳理**、**CHI 2025 *Inner Thoughts***、**arXiv:2611.05731 *Pro-Memory*** 与 **UIST 2024 *ComPeer***。
> **每一块都对应到具体的代码级底层原语，全部进入勾选清单，绝不靠写话题 Prompt 硬催。**

| 勾选 | ID | 聊天形态 | 底层心理学 / 论文机制 | 当前状态 | 强普适性代码实现原语（全员落代码） | 可证伪验收标准 |
|---|---|---|---|---|---|---|
| `[ ]` | **C1** | **分享自己生活 / 见闻** | Everyday Recapping / Sacks Tellability | `🟡 偏重但发图卡死` | ① 已修 `proactive:source-binding-invalid` (`5e6471c9`)；② **修通生活照近 3 周 35/35 `declined` 卡点**（检查 `media_selection` 门槛/素材可见性）；③ 保持 `shareable_visual_moments` 与 `fresh_browsed_tidbit` 轻入口 | 主动分享稳定送达，自然穿插随手拍与短吐槽，不报菜名 |
| `[ ]` | **C2** | **谈论对方 / 惦记他的近况** | Prospective Memory (`Pro-Memory` / `ComPeer`) | `🟡 19:1 饿死+漏传` | ① **`memory_consolidation_runtime.py` 物理拆桶**（把对方事实/双向对话与自身生活事件分槽抽批，终结 898:48 饿死）；② **`latent_impulse_sampling.py` 全视野开窗**（补传 `counterpart_recent_claims_and_facts` 与 `counterpart_portrait / prospective_concern / open_curiosity`）；③ **`social_initiative.py` 前瞻性线索浮现（Prospective Cue Projection）**：将带时间/未落定悬念的 `prospective_concern` 在 1–3 天空闲间隙作为平等客观线索摆进 `ambient_presence` 桌面（只呈现，问不问归角色） | 跨日记得对方提过的发烧/考试/日程，在合适间隙自然顺口问后续；无真实线索时 0 尬问 |
| `[ ]` | **C3** | **谈心 / 倾诉脆弱与两难** | Self-Disclosure Reciprocity & IPMI + Felt/Displayed Affect | `🟡 被误伤压抑` | ① 修正 `latent_impulse_sampling.py:341`（区分“勿把对方误当当事人”与“愿意向朋友倾诉/商量”）；② **升级主动潜念采样为四路正交抽签**（涵盖当下轻分享 / 惦记对方 / 内心两难与观点触动 / 保持沉默，角色自赋权重 `p^0.75`）；③ `world_outlook` / `campus_life` 开放机会中允许出现**无标准答案的小两难**（价值/人际权衡）而非纯排班搬书；④ 确保深聊时 `shape` 不强压篇幅 | 有真实委屈或两难时自然展露或接住对方低落；平淡日常绝不假深沉 emo |
| `[ ]` | **C4** | **聊观点 / 审美碰撞 / 共同看世界** | Self-Expansion (Aron) & Taste Formation | `⬜ 燃料断档` | ① 拆桶让 `personal_taste` 记忆切面从 0 稳定沉淀；② 拓宽 `external_world_perception`（脱离单一 B 站热门前 20 搞笑，增加贴合人设的合规书影/文化/社会观察公共源，保留人类原汁评论）；③ `external_perception_attention` 允许将“刺痛/赞同/想反驳”的审美直觉沉淀进 `personal_taste` 与潜思视野 | 主动或顺势聊出对书影/热点/观点的鲜明立场，甚至温和争论，不沦为端水客服 |
| `[ ]` | **C5** | **求助商量 / 共同出主意** | Interpersonal Coping (Zaki & Williams) | `🟡 缺视野入口` | ① 解除 `latent_impulse_sampling.py` 对“自身决策犹豫”向对方开口的隐性抑制；② 在潜念采样与前台视野中，让未定 `planned_activities` / `unresolved` 里的真实纠结选项（如挑东西、怎么回复室友、二选一）自然可见 | 遇到拿不准的小事时偶尔主动丢一句“帮我拿个主意/要是你会怎么回” |
| `[ ]` | **C6** | **纯闲扯 / 互损 / 情绪撒娇 / 接梗** | Phatic Communion & Gottman Bids | `🟡 纯文字偏重` | ① 已落地 `writeprint_v2` + 去吐槽过热 + `shape`；② 排查并降低 `reaction / poke / sticker` 线上极低触发阻力（当前 1,013 泡中 `reaction=0`、`poke=1`）；③ 落地 **`collect_sticker` + `sticker_note` 动态收藏用户表情包**，把对方发的梗图收进她的真实表情库 | 高频自然出现极短 1 句、单表情、贴 reaction、戳一戳或借用对方梗图互损 |
| `[ ]` | **C7** | **聊第三方 / 轻松吃瓜吐槽** | Social Triangulation & Gossip (Goldsmith & Baxter Top 1) | `🟡 NPC 生态停摆` | ① **诊断并修活 `npc_ecology.py`**（查明 `NpcStateChanged` 自 2026-10-24 停摆的根因并恢复）；② 补齐动态 NPC 人物档案/地点连续性与**主角→NPC 独立慢关系**；③ 在 `campus_life` 投影中保留 NPC 身上鲜活/离谱的日常切片，不再只剩“推活委屈” | 能自然拉着用户吃瓜吐槽室友/社团某人的新鲜事，同一 NPC 跨周人物与关系一致 |
| `[ ]` | **C8** | **一起畅想 / 做白日梦 / 轻计划** | Shared Future Projection & Making Plans | `⬜ 缺数据切面` | ① 在 `memory_understandings` 显式区分**硬承诺 `Commitment`** 与 **轻畅想/共同心愿（`shared_wishlist` 切面，严格非事实权限，绝不误认成已定日程）**；② 纳入 `spontaneous_recall.py` 轮换与潜念采样，让跨城白日梦（“以后去成都吃啥/放假逃去哪”）在对应天气/节日/聊天中自然复燃 | 隔周能在合适时机自然接上先前一起瞎畅想的念头，且绝不伪造成真实已定计划 |
| `[ ]` | **C9** | **共同翻旧账 / 怀旧再加工** | Idioculture & Reminiscing (Bell & Healey / B38 / B70 / B71) | `🟡 存量 0 + 缺时间锚` | ① 拆桶使 `shared_callback` 从 0 沉淀，支持**采纳 → 复用 → 随时间自然淡化**闭环（B38/B71）；② 补齐 **Temporal Marker 日期/季节节点稀疏投影（B70）**：生日、共同记忆纪念日、季节转折仅作为低频客观日历锚点进入 `ambient_presence`（绝不写死祝福模板） | 数周后在无关新话题里顺口翻出专属老梗/旧账；遇到特殊日期可自然触景生情或选择略过 |
| `[ ]` | **C10** | **元关系对话与小摩擦修复** | Bayesian IWM + Metacommunication + Self-Aftermath (B32/B36) | `🟡 缺自身表达回流` | ① 已有 `homeostatic_tension` + `private_impression_reflection` 多主体慢变量结算；② **补齐 B32/B36“已发出自身表达的事后回流（Delivered Self-Expression Aftermath）”**：刚发完重话/玩笑过火/冷处理后，允许将自己的已送达表达作为事后反思/撤回窗刺激源；③ **补齐“反思 + 情绪联动”**（同一次离线反思可零成本同步产出 `affect_transition`，实现“越想越气 / 越想越释怀”） | 能自己意识到“刚才说重了”而在撤回窗重发或事后给台阶；独处反刍后情绪与关系认知同步演化 |

---

## 三、全仓库 + 跨会话历史设计全景审计（72 项四态总表）

> 核对范围：全仓 26 篇 ADR、`docs/design/*`、`docs/research/*`、`.env`、`data/companion.epoch2.sqlite` 真实事件计数，以及 **8 个历史 Antigravity 主会话（`180dc086` / `730eb4f3` / `789bb8eb` / `71fa6b94` / `88e7e861` / `849f8bd8` / `ea7b392c` / `4537a6e1`）、Codex 历史线程与蒸馏记忆库、Claude Code 历史会话** 中未写入 ADR 的高普适性设计。

### 表 A：已采纳并稳定运行的核心机制（`✅ 15 项`）

| # | 机制名称 | 扩展性 | 权威真源 / 源码位置 | 生产实证状态 |
|---|---|---|---|---|
| A01 | World V2 事件溯源账本、CAS、Effect-once 与冷重放 | `[可扩展底座]` | `ADR-0004/0010/0016`, `sqlite_ledger.py`, `reducers.py` | 生产 126k+ 事件稳定运行 |
| A02 | 八大器官插件化 Harness（领域解耦） | `[可扩展底座]` | `src/companion_daemon/world_v2/plugins/*` | 8 插件全部注册就绪 |
| A03 | `slim4 + unified_pre_impulse` 统一前缀两段一闪念 | `[可扩展底座]` | `unified_pre_impulse.py`, `inbound_author.py` | Pass 2 KV Cache `98.9%–99.4%` |
| A04 | Hot-Leaf (`T=1.2, top_p=0.78`) / Cold-Writer (`<=0.75`) 分域采样 + 4 条防滚雪球硬铁律 | `[可扩展底座]` | `llm.py`, `structured_role.py`, `fuzzy_trace_hygiene.py` | 乱词 `0/9`、`audit_slim4_context_health` 0 违规 |
| A05 | 通用多主体离线慢变量与稳态张力（`homeostatic_tension`） | `[可扩展底座]` | `plugins/affect_relationship/`, `private_impression_runtime.py` | `epoch2` `RelationshipSlowVariableAdjusted=94`、`PrivateImpressionAccepted=179` |
| A06 | 通用具身物理摩擦投影器（上课/自习/忙碌/深夜/可拍） | `[可扩展底座]` | `plugins/campus_life/embodied_friction.py` | 课中实测精准压缩字数并排定下课 `come_back` |
| A07 | 零词汇个人写印反差观察（`writeprint_v2`） | `[可扩展底座]` | `counterpart_rhythm_contrast.py` | 3/3 命中微弱语气漂移、0/3 误报 |
| A08 | B 站自主冲浪与网友原声/神评/弹幕粗粝原汁直达 | `[可扩展底座]` | `external_world_perception/bilibili.py`, `plugins/perception_bilibili/` | `epoch2` `ExternalPerceptionRecorded=352`，克隆实测自然拆台 |
| A09 | 豆包 Seed-ICL 2.0 自然口语停顿语音引擎 | `[独立子机制]` | `plugins/voice_doubao/__init__.py` | 合成与发送闭环可用（线上待提频） |
| A10 | 来源绑定增量长期理解与前史故事阅读 | `[可扩展底座]` | `ADR-0021~0024`, `memory_understanding.py` | `MemoryCandidateReviewed=1664`，支持引文校验与撤回失效 |
| A11 | 多线滚动命运大纲与条件后果重规划 | `[可扩展底座]` | `ADR-0025/0026`, `world_outlook_runtime.py` | 365–730 天滚动覆盖，已通过反事实验收 |
| A12 | 重大生平迁移主客观分权 + 结案坐标 14 天退场 | `[可扩展底座]` | `world-v2-major-biographical-transition-gap.md`, `campus_life/__init__.py` | 通用坐标 head 与 14 天退场已上线 |
| A13 | QQ 逐泡 `inbound_bubble_ids` 透传、引用回复与尾部调色盘 | `[独立子机制]` | `qq_ingress_policy.py`, `inbound_context_window.py` | 盲障已摘除、单测全绿 |
| A14 | 信息差警觉精确守卫（剥引号+禁夹虚词+分句归属） | `[独立子机制]` | `plugins/memory_atlas/__init__.py` | 误报从 5/9 降至 0/9，真实探询 100% 保留 |
| A15 | 主动联系 60 分钟跨窗口感知携带与严格排序校验 | `[独立子机制]` | `social_initiative.py`, `proactive_action.py` (`5e6471c9`) | 157 测试全绿，已修 `source-binding-invalid` |

---

### 表 B：提出过想法但实现到一半 / 断链 / 饿死 / 休眠的机制（`🟡 21 项` — 重点清债表）

| 勾选 | ID | 机制名称 | 扩展性 | 现状与真实断点（附源码/账本证据） | 来源文档 | 归属波次 |
|---|---|---|---|---|---|---|
| `[ ]` | **B01** | **记忆整理 19:1 偏食饿死对方切面** | `[可扩展底座]` | `memory_consolidation_runtime.py` 已定义 7 切面，但 `epoch2` `898 自身 vs 48 对方`，`counterpart_portrait / prospective_concern / open_curiosity / personal_taste / shared_callback` 全线近空 | `ADR-0021` / `epoch2` 体检 | **Wave A1** |
| `[ ]` | **B02** | **主动潜念采样漏喂对方与观点、且误压倾诉** | `[可扩展底座]` | `latent_impulse_sampling.py:171-345` 仅传自身生活/照片/B站，漏传 `counterpart_recent_claims_and_facts` 与理解切面，第 341 行副作用压抑向朋友吐露/商量 | `living-presence-north-star.md` | **Wave A2** |
| `[ ]` | **B03** | **NPC 生态停摆 + 主角→NPC 独立慢关系未接通** | `[可扩展底座]` | `npc_ecology.py` 中 `NpcRegistered=37`（至 11/21），但 **`NpcStateChanged` 自 2026-10-24 停止产出**；且主角→NPC 仍为派生读法，缺动态 NPC 位置/Life Arc/dormant 闭环 | `world-v2-npc-and-character-interior-todo.md` §2.1/I4 | **Wave B1** |
| `[ ]` | **B04** | **生活照 35/35 `declined` 断层 + 分享心理余波（B46）** | `[可扩展底座]` | `PhotoCandidateOpened=288`，但 11/2 之后 `MediaDeliveryShared=0`，**最近 35 次 `MediaSelectionAttemptRecorded` 全为 `declined`**；且对方评价照片后的 Affect/Memory/Relationship 回流未闭合 | `human-chat-behavior-coverage.md` B43–B46 | **Wave C1** |
| `[ ]` | **B05** | **跨模态表达武器库线上沉睡** | `[独立子机制]` | 通道全通，但 `epoch2` 1,013 泡中 `voice=5 / sticker=4 / cq_reply=1 / poke=1 / reaction=0 / recall=0`；`slim4` 下调用门槛明显偏高 | `overnight_living_presence_report.md` §4 | **Wave C2** |
| `[ ]` | **B06** | **外界感知 16 源只开 1 源（偏单调搞笑）** | `[可扩展底座]` | `configs/external-perception-sources.bilibili.json` 16 源中 15 个 `enabled=false`，仅剩 B 站热门前 20；缺贴合中文系人设的书影/观点/城市生活合规源 | `domestic-external-perception-sources.md` | **Wave B2** |
| `[ ]` | **B07** | **方向 1 异步/打断/沉默线上实证缺口（B09/B10/B14）** | `[可扩展底座]` | 课中 `come_back` 克隆已排定但缺线上真实投递实证；`epoch2` 0 次生产 `reconsideration`（打断重组）、0 次真正 `silent` 终态、`later` 极稀少 | `human-chat-behavior-coverage.md` B09–B14 | **Wave C3** |
| `[ ]` | **B08** | **反思只动认知、不同步动情绪（“越想越气/释怀”）** | `[可扩展底座]` | `private_impression_reflection` 已能更新印象与关系慢变量，但尚未按 2026-08 方案在同一次调用中零成本联动 `affect_transition` | `reflection-evolution-design-2026-08.md` | **Wave A3** |
| `[ ]` | **B09** | **Hindsight 级检索半成品（缺时间分桶/重排/多跳展开）** | `[可扩展底座]` | `recall_index.py` 仍为单段线性加权 `0.35/0.35/0.20/0.10`，缺时间分桶防高密度月份挤占、中文 cross-encoder 资格验证、跨事件通用实体图与通用 `expand_document` | `hindsight-gap-map-2026-10-07.md` | **Wave D1** |
| `[ ]` | **B10** | **`.16` 四域权威与外观/具身状态无稳定 Producer** | `[可扩展底座]` | Goal/Location/Resource/Attention `.16` 处于 DORMANT；`AppearanceStateRecorded=6`、`VisiblePhysicalStateRecorded=13`、`ThreadOpened=9`，缺统一具身/物品/目标 producer | `world-v2-goal-situation-16-checklist.md` / `girl-agent-design-intent.md` | **Wave D3（按需评估）** |
| `[ ]` | **B11** | **关系明示声明 `we_are` 稀缺 + 成人亲密内容级同意门禁（B57/B61）** | `[独立子机制]` | `we_are` 机制已修但在生产极少触发；P3 私密媒体车道已接，但正式 Adult Eligibility 与内容级双方同意合同尚未闭环 | `human-chat-behavior-coverage.md` B57/B61 | **Wave C3** |
| `[ ]` | **B12** | **长期休眠开关未决断（清理或重启）** | `[独立子机制]` | `.env` 中 `WORLD_V2_TEXT_ENDPOINT_ENABLED=false`（本地 Qwen3-1.7B 快端点 / `ADR-0015`）、`QQ_C2C_TYPING_HARD_HOLD_ENABLED=false`、`WORLD_V2_REPLY_SPLITTER_ENABLED=false`、`WORLD_V2_EXPRESSION_EPISODE_MODE=off` 长期挂起 | `ADR-0015` / `barge-in-industry.md` | **Wave D2** |
| `[ ]` | **B13** | **冷启动 81 秒全量重放 + 长期原记忆压缩仅草稿** | `[可扩展底座]` | 58k 事件冷启动 81s（`reflection-evolution-design` 提过增量 head 校验）；`memory_representation_draft.py` 仅 `unaccepted_draft` 未形成受权压缩生命周期 | `reflection-evolution-design-2026-08.md` / `hindsight-gap-map` | **Wave D2** |
| `[ ]` | **B14** | **心愿机（Aspiration Authority）全线饿死** | `[可扩展底座]` | `world_stimulus.py:3020` 与 `life_development_runtime.py:2753` 写入缝存在，但 **`epoch2` 126,228 事件中 `AspirationPlanted/Reinforced/Faded/Crystallized` 全为 `0`**，且缺淡化生产者 | `girl-agent-design-intent.md` §5.6 / `world-v2-npc-and-character-interior-todo.md` §8.2 | **Wave B3** |
| `[ ]` | **B15** | **流式首帧表达单元流关闭 + 照片视觉身份 `celia_v2` 仅冒烟** | `[独立子机制]` | `.env` `WORLD_V2_EXPRESSION_EPISODE_MODE=off`（与 `world_claims` 审计冲突回滚）；`celia_v2` SDXL LoRA 仅 6 图 10-step smoke test 未绑定日常照；停机恢复缺重要性裁剪 | `ADR-0015` / `celia-v2-lora-training.md` / `reflection-evolution-design` 附 2 | **Wave C1 / D2** |
| `[ ]` | **B16** | **关系 `ambiguous` 仍被契约锁死 + 承诺/互动行为生产全 0** | `[可扩展底座]` | `relationship_reducers.py` 中 `COMMITMENT_ONLY_RELATIONSHIP_STAGES` 仍锁住 `ambiguous`（违背 `AGY-180dc086 [11-13]` “自然流露即暧昧、确认方为伴侣”共识）；`commitments / interaction_acts / relationship_commitments` 因严苛子串协议在生产全为 `0` | `AGY-180dc086` `human_chat_memory_and_deai_audit.md` / `implementation_plan.md` Phase 11D | **Wave C3** |
| `[ ]` | **B17** | **长对话 Episode 切片过碎（45min / 仅 8 行 × 160 字）** | `[可扩展底座]` | `recall_corpus.py` 将长对话按 45 分钟切块且仅留 8 行×160 字，冲掉了深夜谈心与吵架（40–100 泡）的起承转合与情绪弧线 | `AGY-180dc086` `human_chat_memory_and_deai_audit.md` 病灶 4 | **Wave D1** |
| `[ ]` | **B18** | **角色自身与常驻 NPC 结构化事实单边禁令** | `[可扩展底座]` | `fact_draft_adapter.py` 仍存在单边 `retain=false` 限制，导致长期结构化 `Fact` 只记用户、不记角色自身偏好/物品与常驻 NPC 变动 | `AGY-180dc086` `implementation_plan.md` Phase 11C | **Wave A1 / B1** |
| `[ ]` | **B19** | **多机位/物件/`body_detail` 视觉塌缩 + 当下轻动作审查过严** | `[可扩展底座]` | `ImageEvidenceDeclared` 绝大部分缩水成前摄大头照（几乎无猫/风景/后摄/运动淋雨等具身细节）；`visible_grounded_review` 对“擦水汽/裹外套/倒水”等当下无害轻动作仍过严 | `AGY-180dc086` `implementation_plan.md` Phase 11B/11C & `[11-12/15]` | **Wave C1** |
| `[ ]` | **B20** | **前缀缓存防腐烂 CI 守卫 + 命运推演增量与夜间错峰降本未闭环** | `[可扩展底座]` | 已修复部分相对时间，但缺“连续两轮前缀逐字节一致”CI 防腐烂回归、`life_development_draft` 增量输入与夜间错峰批处理调度，以及按在线小时/离线天的成本看板归因（目标中度用户 `<= ¥50/月`） | `AGY-ea7b392c` `cost_and_realism_plan.md` §0–§2 / `AGY-789bb8eb` | **Wave D2** |
| `[ ]` | **B21** | **双向撤回感知不对称 + 手机轻瑕疵与日常语音质地** | `[独立子机制]` | 出站 `recall_message_id` 线上 0 触发，入站 `friend_recall` 感知与微反应体验待补齐验收；文字 100% 零瑕疵书面正字法、语音真机高频体验待持续打磨 | `AGY-180dc086` 行为 #15/#25 / `AGY-730eb4f3` | **Wave C2** |

---

### 表 C：已调研、强普适性、尚未落地代码的设计（`⬜ 19 项` — 新增建设清单）

| 勾选 | ID | 机制名称 | 扩展性 | 心理学 / 业内来源 | 核心落地思路（严守 `AGENTS.md`） | 归属波次 |
|---|---|---|---|---|---|---|
| `[ ]` | **N01** | **前瞻性记忆线索唤醒器（Prospective Cue Projection）** | `[可扩展底座]` | `Pro-Memory` (arXiv:2611.05731) / `ComPeer` (UIST 2024) / B48/B50 | 把 `prospective_concern` 中对方提过的近况/节点转化为带时间窗的只读客观线索，在 1–3 天后空闲期自然进入 `ambient_presence` 视野；问不问全归角色 | **Wave A2** |
| `[ ]` | **N02** | **潜思蓄水池 + 主动四路正交潜念抽签** | `[可扩展底座]` | `Inner Thoughts` (CHI 2025, arXiv:2501.00383) | 升级 `latent_impulse_sampling.py` 的 `proactive_contact` 分支为四路正交心理视角（日常吃瓜 / 惦记对方 / 两难与观点倾诉 / 沉默），保留自赋权重 `p^0.75`，并允许平时对话/冲浪沉淀轻潜思进入视野 | **Wave A2** |
| `[ ]` | **N03** | **已发出自身表达的事后回流（Delivered Self-Expression Aftermath, B32/B36）** | `[可扩展底座]` | `human-chat-behavior-coverage.md` 红缺口 #1/#7 | 当她刚发出高张力回复、重话或玩笑后，将已送达的自身表达合法接入事后自省/撤回窗机会（带防自循环冷却），使她能真实产生后悔、撤回重发、补句台阶或坚持立场 | **Wave A3** |
| `[ ]` | **N04** | **共同畅想 / 轻心愿切面（`shared_wishlist`）+ 想象/梦境隔离命名空间** | `[可扩展底座]` | Goldsmith & Baxter (1996) / `girl-agent-design-intent.md` §11.8.4 | 在 `memory_understandings` 增设轻畅想切面并隔离梦境/反事实/未来设想命名空间（与硬 `Commitment`/`Experience` 严隔），纳入 `spontaneous_recall` 轮换，支持跨周续聊共同白日梦 | **Wave A1** |
| `[ ]` | **N05** | **日期/季节节点稀疏记忆触点（Temporal Marker, B70）** | `[独立子机制]` | `human-chat-behavior-coverage.md` 红缺口 #5 | 将生日、相识/记忆周年、季节换季作为低频客观日历锚点投影进 `ambient_presence`（绝不写“生日必祝福”规则），让记忆在特殊日期自然显眼 | **Wave B3** |
| `[ ]` | **N06** | **可修正自我认识层（Revisable Self-Narrative, B76）** | `[可扩展底座]` | `human-chat-behavior-coverage.md` 红缺口 #6 / `girl-agent-design-intent.md` | 区分静态 `character.yaml` 基底与由真实经历长出且可被新经历推翻的 `self_narrative` 长期理解层，实现“经历真正改变她怎么看自己” | **Wave B3** |
| `[ ]` | **N07** | **动态学习并收藏用户表情包（`collect_sticker` + `sticker_note` + 按需检索）** | `[独立子机制]` | `qq-agent-conversational-expression-2026-10-21.md` | 复用现有 `qwen3-vl-plus` 视觉理解，允许角色自主决定把用户发来的好玩表情包收藏进本地库、写用法笔记并做常用+探索轮换，长出双方共享审丑 | **Wave C2** |
| `[ ]` | **N08** | **真实异步二次补话（Persistent Sub-Minute Continuation Episodes）** | `[独立子机制]` | `docs/research/conversation-rhythm.md` / 北极星方向 1 | 实现“先秒回一句本能短反应 → 隔十几秒想到新点再追发一条”，带跨轮取消 token 与重启恢复，打破单次推理吐齐所有气泡 | **Wave C3** |
| `[ ]` | **N09** | **多主体认识论视角视图（`ActorEpistemicView`：秘密/误会/多视角声誉）** | `[可扩展底座]` | `girl-agent-design-intent.md` §11.8.3 B / `long-horizon-story-system-2026-10-07.md` | 将单向 `disclosure_ledger` 扩展为通用“谁暴露过什么 vs 谁相信/误解什么”，支持跨主角/用户/多 NPC 的秘密保留、误会澄清与不同人际声誉 | **Wave B1** |
| `[ ]` | **N10** | **连续核心情感（PAD）+ 非对称迟滞（Hysteresis）+ 权力/地位 Appraisal** | `[可扩展底座]` | `docs/research/high-fidelity-companion-emotion.md` §2–§3 | 在现有 8 维离散情绪上增加连续核心情感底色、进入/退出戒备非对称迟滞、睡眠/反刍状态依赖衰减及 `dependency/choice_control` 语用权力维度 | **Wave D1** |
| `[ ]` | **N11** | **物品所有权与物理连续性（Entity / Possession / Custody）+ 现实冲突编译器** | `[可扩展底座]` | `girl-agent-design-intent.md` §11.8.1 / §11.8.4 | 礼物、宠物、设备、借出物具稳定 `entity_ref` 跨事件/回忆/照片存续；客观向 Interior 呈现约定/课表/身体冲突（不替她排序） | **Wave D3** |
| `[ ]` | **N12** | **基于客观具身/平台事实的真“未读延迟”（B11 合法重设计）** | `[可扩展底座]` | `human-chat-behavior-coverage.md` B11（取代已否决规则版） | 仅在拥有合法具身睡眠/离线事实与平台证据链时，才推迟 typing 脉冲与读取时机，绝不恢复旧版活动/情绪规则矩阵 | **Wave C3（后置评估）** |
| `[ ]` | **N13** | **ConStory-Bench 证据对审计 + 14 天纵向与跨产品盲评体系** | `[可扩展底座]` | `long-horizon-story-system-2026-10-07.md` / `virtual-companion-industry-benchmark-2026-07.md` | 用前后证据对 + `event_time`/`known_at`/视角做跨月矛盾审计，配合多周真人抽样与匿名双盲评测 | **Wave D3** |
| `[ ]` | **N14** | **跨平台多端同魂（微信适配器）+ 确认门控只读 MCP 工具 Seam** | `[可扩展底座]` | `docs/roadmap.md` Phase 6–7 / `girl-agent-design-intent.md` §0.5 | 共享同一 World V2 账本接入第二聊天端与平台切换感知；allowlist + 确认门控外部只读能力 | **Wave D3（远期）** |
| `[ ]` | **N15** | **情绪与处境结构同构召回（Emotion- & Situation-Isomorphic Recall）** | `[可扩展底座]` | `AGY-180dc086` `human_chat_memory_and_deai_audit.md` 病灶 1 | 检索不止看字面实体重合，还按情绪底色与处境结构跨事件唤起她自己的同构往事，支撑无共同关键词时的深度共情（C3） | **Wave D1** |
| `[ ]` | **N16** | **滚动大意无缝不变式（Rolling Gist Layer：对话大意 → 日记 → 周记 → 人生阶段）** | `[可扩展底座]` | `AGY-ea7b392c` `cost_and_realism_plan.md` §4 / `AGY-789bb8eb` | 消息滑出原文窗前必先折叠进只追加大意块，形成“原文→对话大意→日记→周记”渐变记忆阶梯，消除硬切断崖失忆且保 KV 缓存只追加命中 | **Wave D1** |
| `[ ]` | **N17** | **悬念式讲瓜（Story Prefacing）& 日常二选一求助（Micro-choice Co-piloting）** | `[可扩展底座]` | `AGY-180dc086` 行为 #10/#19 | 在生活生态中保留未拍板的小纠结供抛给对方参谋，并释放“先甩半句钩子确认在场、再挤牙膏逐泡展开”的自然讲故事节奏（绝不规则硬拆），支撑 C5/C7 | **Wave A2 / B2** |
| `[ ]` | **N18** | **心事类情绪天级衰减 + 细腻情绪维度（想念/期待/害羞/吃醋/不安全感）+ 感受层剥离审慎警示词** | `[可扩展底座]` | `AGY-ea7b392c` §5.2–5.3 / `AGY-730eb4f3 [10-29]` / `AGY-789bb8eb [11-07]` | 区分瞬时烦躁（小时级）与心事/委屈/想念（天级衰减），补齐细腻亲密情绪维度，并将“窗口到期不等于冷落”等免责词严格隔离在系统层、不渗入感受层抹平患得患失 | **Wave A3 / D1** |
| `[ ]` | **N19** | **通用化多角色底座与“经历塑性格”成长演进（`ChatAI` 成长思路）** | `[可扩展底座]` | `AGY-4537a6e1 [2026-11-17]`（`Depthinker925/ChatAI`）/ `AGY-ea7b392c [11-04]` | 用户明确备忘的远期演进：走出单人物女性向后，把多角色定制人格底座与“真实经历长期塑造性格底色”沉淀为通用机制 | **Wave D3（远期）** |

---

### 表 D：历史踩坑弃用 / 已证伪红线清单（`🚫 17 项` — 严禁重挖）

| # | 弃用/证伪方案 | 性质 | 证伪证据 / 踩坑根因 | 替代正解 |
|---|---|---|---|---|
| D01 | 旧版规则式“注意力读延迟”矩阵（`attention-read-delay.md`） | `[踩坑弃用]` | 用时段/活动/情绪推“没看手机”与回复时机，越权替角色做决定且伪造无来源事实 | 原生具身摩擦投影 + 角色自主 `later/silent`（或未来事实驱动的 N12） |
| D02 | 静态 `speech_examples` / `style_rules` / “受冷落先刺半句再软”公式 | `[踩坑弃用]` | 导致模型机械复读与每轮固定套路坍缩（`a6cf3a99` 移除） | 保持 `character.yaml` 空示例 + 第一人称生活入戏认知 |
| D03 | 禁词表 / 正则改写回复 / `if/else` 行为脚本或话题轮盘 | `[踩坑弃用]` | 触发“粉红大象”反效果且违背 `AGENTS.md` 角色自主铁律 | 纯统计/注意力层自愈（`fuzzy_trace_hygiene.py`）+ 数据视野供给 |
| D04 | 对话 LLM 定制 LoRA 微调 / 绑定冷门第三方采样代理 | `[踩坑弃用]` | 锁死单代底座权重、无法承载动态新事实与隐私撤回、维护成本极高（区别于视觉生图 LoRA） | 100% 模型无关的 Harness 层机制 |
| D05 | 单轮 36k JSON 改“原生多轮 `user/assistant` 聊天尾” | `[踩坑弃用]` | DeepSeek 同条件 A/B 证伪：无法消掉权重层三段式与修辞指纹，改造成本高收益低 | 维持 `slim4` 压缩线缆 + 稳定 KV 前缀 |
| D06 | `WORLD_V2_NL_FIRST_INBOUND_ENABLED`（含同前缀复用版） | `[踩坑弃用]` | `epoch2` 9 轮 A/B 证伪：Pass 2 缓存跌至 `41.6%–61.7%`、成本暴涨 `+123%`、Markdown 泄漏 | 主干专注 `slim4 + unified_pre_impulse`（Pass 2 缓存 `~99.2%`） |
| D07 | 跨家族轻模型 Best-of-N 盲选（GLM / 1.7B） | `[踩坑弃用]` | 增加延迟与调用成本，轻模型裁判倾向选择“安全平淡”回复 | 单主体两段一闪念 + 尾部采样控制 |
| D08 | 跨模型“脑嘴分离” / `decoupled_replyer` | `[踩坑弃用]` | 碎片上下文破坏单一连续主体统一性与高博弈分寸 | 坚持单一完整连续主体（`.env` 保持 `false`） |
| D09 | `style_memory.py` 自产自销句库（`enable_self_style_anchors`） | `[踩坑弃用]` | 1v1 私聊把自身历史回复回灌上下文，形成 AI 味自我回声室与串戏 | 显式关闭（`enable_self_style_anchors=False`） |
| D10 | Pass 1 `tone_feel` RSA 语气判别槽位 | `[踩坑弃用]` | 30 轮离线对照证伪：对常见公文/阴阳怪气冗余、对底座默认腔同样盲视 | 零成本纯统计写印偏移 `writeprint_v2` |
| D11 | DeepSeek `frequency/presence_penalty` 与 `T=1.2 + top_p=0.92` | `[踩坑弃用]` | 前者官方 API 已废弃为 no-op；后者尾部过宽致 `~35%` 中文长尾乱词 | `T > 1.05` 时自动收紧 `top_p=0.78` + `fuzzy_trace_hygiene.py` |
| D12 | 本地小模型（1.7B / 7B Qwen）同步语义来源审查 | `[踩坑弃用]` | 24GB 机器 Metal OOM、生成 >120s、7B 漏判 5/6 语义维度并反向误拒合法 claim 致全链失声 | 云端抽样审查 + 结构门禁，已整体退役同步本地审查 |
| D13 | 宿主侧语义篡改降级（删非法 claim 保原话 / 补 `now` / 模板代说） | `[踩坑弃用]` | 删除引用不使编造事实合法；本地模板冒充角色严重违背 ADR-0010 | 同模型一次受约束重选，仍失败记技术失败并重试 |
| D14 | 整套外部框架作第二写权威（Mem0 / Graphiti / Letta / Hindsight 服务 / Drama Manager） | `[踩坑弃用]` | 破坏事件溯源/CAS/effect-once/隐私边界；剧情导演强收束违背角色自主权 | 只借鉴其数据结构与机制模式，唯一写权威永远归 World V2 Ledger |
| D15 | 外界感知非法反爬路线（个人 Cookie / Playwright 模拟登录 / 公共 RSSHub 抓取全文）与低阈值反思自循环 | `[踩坑弃用]` | 违背平台条款与版权、路由漂移污染事实层；6000 低阈值反思与无时效停机补跑曾酿成 166 次调用风暴 | 仅接官方/公开合规接口 + 反思阈值与过期跳过守卫 |
| D16 | 阿里云百炼对话 LoRA 夜间微调（`qwen3-14b / qwen3.5-27b`，D04 实测血泪证伪） | `[踩坑弃用]` | `AGY-180dc086 [2026-11-12]` 单晚烧掉 ¥300+，OOD 盲测未显著优于原版底座，且静态固化口吻无法随生活演化；用户明确否决继续训对话 LoRA（`v2` 脚本/数据集仅归档） | 死守 100% 模型无关 Harness 层优化；视觉身份 LoRA 与对话权重严格区分 |
| D17 | 直接照搬外部伴侣项目（MaiBot / DSH-Bili-Scroll / 大肥鱼插件）无来源旁路状态机与随机口癖库 | `[踩坑弃用]` | `AGY-180dc086 [11-14]` & `AGY-71fa6b94 [10-25]` 调研确认：无来源口癖库与旁路脚本违背 `AGENTS.md` 与 World V2 单一真源，易导致机械复读与脱戏 | 只借鉴其外生感知/产品思路（如 B 站原汁弹幕神评），所有状态沉淀走 World V2 账本 |

---

## 四、按依赖排序的推荐施工波次（一路画勾路线图）

为了不再像树状图一样东一榔头西一棒子，把所有未勾选的 `🟡` + `⬜` 强普适性项收敛为 **4 个可独立验收的施工波次**：

1. **Wave A（信息对称 & 十类对话核心引擎 — 投入产出比最高，建议最先打）**
   - `A1`（含 B01 + B18 + N04 + C2/C4/C8/C9）：**记忆整理物理拆桶**（终结 `898:48` 偏食）+ **解除角色自身与常驻 NPC 结构化事实单边 `retain=false`** + **新增 `shared_wishlist` 与想象/梦境隔离命名空间**，让 `counterpart_portrait / prospective_concern / open_curiosity / personal_taste / shared_callback / shared_wishlist` 真正长出来。
   - `A2`（含 B02 + N01 + N02 + N17 + C2/C3/C4/C5/C8）：**主动潜念全视野开窗 + 四路正交潜念抽签 + 前瞻性线索浮现（Prospective Cue）+ 释放日常二选一求助与悬念讲瓜节奏**，同时解除第 341 行对“找朋友倾诉/商量”的误压。
   - `A3`（含 B08 + N03 + N18 + C10）：**离线反思同步联动情绪（“越想越气/释怀”）+ 已发出自身表达的事后回流（B32/B36）+ 感受层剥离审慎免责词**（还原真实患得患失）。
2. **Wave B（世界活水 & 长期成长）**
   - `B1`（含 B03 + B18 + N09 + C7）：**修活 `npc_ecology.py`（解决 10/24 停摆）+ 放开常驻 NPC 事实留存 + 主角→NPC 独立慢关系 + 多主体认识论视角视图（`ActorEpistemicView`）**，让身边人重新活起来、自然长出吃瓜、秘密与真实社交张力。
   - `B2`（含 B06 + N17 + C3/C4/C5/C7）：**拓宽外界感知源与生活两难/小纠结张力**（突破单一 B 站热门前 20，接入贴合中文系人设的书影/文化/社会观察原汁，并保留未拍板日常纠结供参谋）。
   - `B3`（含 B14 + N05 + N06 + C9）：**盘活饿死的心愿机（`Aspiration` 0→活）+ 日期/季节稀疏触点（B70）+ 可修正自我认识层（B76）**。
3. **Wave C（跨模态与异步节奏激活）**
   - `C1`（含 B04 + B15 + B19 + C1）：**修通生活照 35/35 `declined` 卡点 + 解除前摄大头照塌缩（多机位/物件/`body_detail`）与当下无害轻动作过严审查 + 照片评价心理余波（B46）+ 视觉身份 LoRA 升级评估**。
   - `C2`（含 B05 + B21 + N07 + C6）：**降低 `reaction / sticker / poke / cq_reply / voice / recall` 触发阻力 + 补齐双向撤回感知与手机轻瑕疵/日常语音质地 + 落地 `collect_sticker` 动态收藏用户表情包**。
   - `C3`（含 B07 + B11 + B16 + N08 + N12 + 方向 1）：**解锁 `ambiguous` 契约硬锁并修通生产全 0 的承诺/互动提取 + 真实异步二次补话 + 线上验收异步节奏（课后 `come_back`、打断重组 B14、真实沉默 B09）+ 补齐 `we_are` 与亲密内容级同意**。
4. **Wave D（深度检索、情感精细化、商业化降本与远期底座）**
   - `D1`（含 B09 + B17 + N10 + N15 + N16 + N18）：**Hindsight 级检索增强**（时间分桶 + 中文 cross-encoder + 通用展开）+ **情绪/处境同构召回（N15）+ 滚动大意无缝不变式（Rolling Gist, N16）+ 扩宽长对话 Episode 切片（B17）+ 连续核心情感（PAD）/ 非对称迟滞 / 天级心事衰减与细腻亲密情绪**。
   - `D2`（含 B12 + B13 + B15 + B20）：**前缀缓存防腐烂 CI 守卫 + 命运推演增量输入与夜间错峰降本 + 成本看板（目标中度用户 `<= ¥50/月`）+ 冷启动 81s 增量校验 + 停机恢复重要性裁剪 + 清理长期休眠开关 + 原记忆压缩生命周期**。
   - `D3`（含 B10 + N11 + N13 + N14 + N19）：按需评估 `.16` 四域权威与物品所有权连续性、微信第二端接入、ConStory 证据对审计与 14 天纵向双盲评测，以及远期**通用化多角色底座与“经历塑性格”成长演进（`ChatAI` 思路）**。

---

## 五、本账本维护纪律（写给未来的每一个 Agent）

1. **禁止孤儿设计**：任何新提出的拟人机制，必须先登记进本表并标注扩展性，才能开写代码。
2. **禁止口头画勾**：把 `[ ]` 改成 `[x]` 时，必须在对应行写明 **commit hash + 实测证据（线上 `epoch2` 事件或 `QQC2CHost` 克隆对照结果）**。
3. **证伪即刻归档表 D**：只要实验证明某路不通，立刻写进表 D 标 `🚫`，避免下一轮会话或另一个 AI 换个名字重踩。
