# Girl-Agent 协作与运维习惯指南（Session Handoff & Operation Habits）

本文档总结了我们在开发、调试和运维 `Girl-Agent`（World V2）过程中形成的核心协作习惯、设计默契与线上排障铁律。新开会话时，结合 [`AGENTS.md`](../../AGENTS.md) 与 [`CONTEXT.md`](../../CONTEXT.md) 阅读本文档即可快速对齐上下文。

---

## 1. 沟通与产品设计习惯

1. **先讨论对齐，再动手实现**
   - 当涉及机制取舍（如主动破冰、未回消息的心理反应、课表/日程生成、命运与巧合联动）或前端视觉/信息架构重构时，**先和用户讨论方案与边界**，确认方向后再写代码。
2. **用户的“举例”是启发方向，绝不能写死成规则**
   - 用户经常会用具体的生活场景举例（例如：“有的时候学期初课多学期末课少”、“真人几次不回消息可能会觉得算了或者追问你人呢”、“某种命运巧合”）。
   - **铁律**：这些例子是为了说明**世界与角色心理应当具备的弹性**，绝不能把例子里的具体数字、句式、场景直接硬编码成 `if/else`、固定枚举、固定课表模板或固定话术。
3. **坚持“基于心理学仿真”，清除机械限流与写死机制**
   - 角色因为不被理睬而冷淡、各自忙生活，或者因为关系好、有期待而追问“怎么不回消息”，都必须是**基于心理与关系慢变量的自然涌现**，而不是靠“最多两次主动破冰”、“固定防话痨冷却”等写死的计数器限制她的行为。
   - 当需要时间间隔时，优先使用**带随机抖动的心理时间窗**，并把真实的“距上次互动/未回消息过去了多久”、未兑现期待（`ResponseExpectation`）、重访意图（`RevisitIntention`）、当前生活状态如实放进 `InnerLifeSnapshot` / `ContextCapsule`，交给角色模型自己决定怎么表现。
4. **盘点并复用现有机制，不重复造轮子**
   - 新增或修改效果前，先全局检查项目里已有的机制（如 `Appraisal`、`Affect`、`RelationshipState`、`ResponseExpectation`、`InteractionAct`、`LifeEcology`、`Aspiration` 等），查清有哪些机制本应互相影响却没接通、或接通了但没在 Context 里真正生效，优先打通闭环而非叠加新轮子。
5. **遇到严重或反复出现的问题，先查 Git 历史提交与弃用原因**
   - 动手前先用 `git log` / `git show` 核查此前是否尝试过同类方案、当时因何种副作用被放弃或删除（例如静态“行为风格与处世哲学层”或“受冷落刺半句再软下来”公式曾因导致每轮固定套路坍缩而在 `a6cf3a99` 移除），绝不把已证伪方案换个学术包装重新塞回系统。
6. **从用户举例中抽离底层心理学原理，横向排查同源问题，严禁写押题式 Prompt**
   - 面对用户给出的坏案例或真人反应示例，先结合认知心理学与语用学研究（Common Ground 听众设计、Sacks 话轮序位与 Tellability、Sperber 认识论警觉、Damasio 抉择代价躯体标记、Luborsky CCRT 核心冲突关系主题、Conway 自传体记忆层级）提炼底层机制，并横向排查所有同源的“表达之下的 AI 感”；严禁把讨论中的具体例子、情境词或反应剧本写进提示词。
7. **“被人生塑造”靠具体经历的`<抉择—代价—心境两难>`与跨期因果弧线，而非抽象性格标签**
   - 不写单向性格结论，而是通过补齐核心经历里的抉择代价与心境余波、按多维处境（事件场景、心境质地、人际位置、价值两难）唤醒同构亲历经验、在 `my_stance` 支持“旧伤参照 vs 当下冲动 vs 现实顾虑”的多步权衡，以及在记忆沉淀中保留“起初基线 ➔ 转折事件 ➔ 如今心境与顾虑”的连续弧线来实现。
8. **验收须包含脱离讨论示例的跨场景综合心理学实测**
   - 除跑通 Pytest 单测外，必须用从未在提示词或讨论示例中出现过的多维新场景进行真实沙盒对话实测，检验多样性、信息差警觉、多步内心权衡与长线心境一致性。
9. **四难困境自检铁律（防偷懒塌缩 ↔ 防变相掷骰子/硬举例）**
   - 任何涉及激发模型多样性、主动发言或长尾行为的设计，动笔前必须双向自检是否落入“四难困境”的任一端：
     - **滑向放任无引导** → RLHF 模型安全众数偷懒塌缩，长尾念头（吃瓜、观点交锋、二选一求助、纯闲扯、留白）完全选不出来；
     - **滑向写死 `if/else`、台词举例、或 `①–⑥` 固定格强制凑数** → 变相 LLM 掷骰子，在平淡/犯懒时刻逼模型为了交卷硬编假经历、压低真实沉默权重，或造成机械复读台词。
   - **唯一正解**：① **上游事件机**产出真实丰富的生活/世界/NPC/记忆燃料；② **中游开放视野扫描 + 反同质化采样**（不硬凑固定编号格子，允许角色按当下真实触动自由写出 `2–5` 条互不重复的念头，平淡时允许只写 2 条并给沉默绝大部分权重，仅做温和长尾纠偏 `alpha≈0.80` 且主模型保有 100% 否决权）；③ **下游纯抽象边界 + 严禁编造私人经历红线**（零具体台词示范）。每次改写均须用「富素材场景（防偷懒）」+「平淡犯懒场景（防凑数编造）」双向真机 A/B 对照验证。

---

## 2. 线上环境与数据库操作铁律（防踩坑）

### 2.1 守护进程与服务管理
- **QQ / World V2 主守护进程**：`com.girl-agent.napcat`（由 macOS `launchd` 托管）
  - 标准错误与阶段耗时日志：`logs/napcat.err.log`
  - 标准输出日志：`logs/napcat.out.log`
  - 修改代码后重启生效命令：
    ```bash
    launchctl kickstart -k gui/$(id -u)/com.girl-agent.napcat
    ```
- **本地 Embedding 服务**：`http://127.0.0.1:8190/v1/embeddings`

### 2.2 线上 SQLite 数据库操作禁忌
- **核心数据库文件**：
  - 主账本：`data/companion.epoch2.sqlite`
  - 不可变生活内容侧车：`data/companion.epoch2.life_content.sqlite`
  - 角色内省回合协调库：`data/companion.epoch2.character_interior.sqlite`
- **只读诊断铁律**：
  - 当 `com.girl-agent.napcat` 正在运行时，排查线上状态**必须使用只读连接**：
    ```bash
    sqlite3 "file:data/companion.epoch2.sqlite?mode=ro" "SELECT ..."
    ```
  - **严禁**在线上守护进程运行期间，用外部临时脚本对 `data/companion.epoch2.sqlite` 实例化 `SQLiteWorldLedger`（这会触发全量冷启动历史校验并与线上进程争抢 SQLite 锁，导致前台回复超时）。
- **控制查询输出体积**：
  - `world_v2_events`、`world_v2_head_state_items`（尤其是 `model_result_audits`）和 `world_v2_character_interior_turns` 的 JSON 字段很大；用 SQLite CLI 排查时优先使用 `json_extract(...)` 或 `substr(..., 1, 300)`，避免一次性把数百 MB 的大字段打爆终端或上下文窗口。

---

## 3. 线上常见问题标准排查链路

当用户问 **“为什么角色现在不回话 / 是不是某机制发力了”** 时，不要猜，按以下 4 步拿账本证据回答：

1. **找最新入站消息（`ObservationRecorded`）**：
   ```bash
   sqlite3 "file:data/companion.epoch2.sqlite?mode=ro" \
     "SELECT ledger_sequence, world_revision, json_extract(event_json, '$.event_id'), json_extract(event_json, '$.payload_json')
      FROM world_v2_events
      WHERE json_extract(event_json, '$.event_type') = 'ObservationRecorded'
      ORDER BY ledger_sequence DESC LIMIT 5;"
   ```
2. **查对应 `expression_episode` 触发器状态**：
   ```bash
   sqlite3 "file:data/companion.epoch2.sqlite?mode=ro" \
     "SELECT item_json FROM world_v2_head_state_items
      WHERE field='trigger_processes'
        AND json_extract(item_json, '$.process_kind')='expression_episode'
      ORDER BY idx DESC LIMIT 5;"
   ```
   - 如果 `state="claimed"` 且 `runtime_outcome_ref=null`：说明并不是角色不理人，而是遇到了**技术超时/故障**，正在等待 `expression.technical_retry`（退避时间窗为 `10min / 30min / 120min`）。
3. **查 `ModelResultRecorded` 与 `ProposalRecorded` 区分“角色决定”与“技术失败”**：
   - 看 `ModelResultRecorded` 的 `status / outcome / failure_code`：若为 `main_timeout` / `budget_exhausted` / `primary_timeout`，属于技术超时。
   - 看 `ProposalRecorded` 的 `private_turn_state.inner_state_summary`、`appraisals` 和 `behavior_tendency`：这里记录了她真实的心理活动与是选择回复（`respond`）还是保持安静（`hold`）。
4. **看 `logs/napcat.err.log` 的阶段耗时**：
   - 检查 `pinned turn phases`（`snapshot_ms`, `context_ms`, `model_ms`）、`Context resolve phases`（`domains_ms`, `budget_ms`, `refs_ms`）以及 `ledger commit phases`（`reduce_ms`, `encode_ms`, `sqlite_commit_ms`），精准定位性能瓶颈。

---

## 4. 前端 Dashboard 与视觉/媒体习惯

1. **Dashboard 界面设计**：
   - **视觉风格**：偏好青绿色（Teal / Cyan）科技感主题，搭配恰当的微动效与重点状态高亮。
   - **信息架构**：拒绝“像 Excel 表格一样平铺直叙或重叠挤压”；有上下级/父子从属关系的数据必须按层级结构展示；高价值实时状态突出展示，低价值/调试元数据折叠或紧凑收纳；做好响应式自适应，不随历史数据增长无限撑爆页面。
2. **媒体与贴纸（Media & Stickers）**：
   - 生活照生成强调真实日常感（避免过度精致摆拍的塑料感），猫猫表情包/贴纸与角色当下的情绪、吐槽和对话语境自然结合。

---

## 5. 迭代节奏与会话交接

1. **区分“观察”与“发现”**：单次运行或单个切片里的瑕疵只记入观察清单不修，满足跨样本复现或确定性复现条件后再按根因分诊（见 [`girl-agent-iteration-discipline`](../../.agents/skills/girl-agent-iteration-discipline/SKILL.md) §1）。
2. **盲审达标才算赢**：成对盲审按单侧符号检验达到显著门槛才可宣称胜出，达不到一律视为未检出差异并保留更简单版本（见 [`girl-agent-iteration-discipline`](../../.agents/skills/girl-agent-iteration-discipline/SKILL.md) §2）。
3. **触发熔断即停手讨论**：连续反复“修一冒一”、同一阈值调参超过 2 次、用提示词补丁抵消上一个补丁或连续两次实验无新证据时，立即停手对齐（见 [`girl-agent-iteration-discipline`](../../.agents/skills/girl-agent-iteration-discipline/SKILL.md) §4）。
4. **按阶段开会话并写交接文档**：单一会话只负责一个阶段或主题，阶段收尾或会话过长时落盘 `docs/handoffs/YYYY-MM-DD-<主题>.md` 后开新会话，开工前跑漂移自检（见 [`girl-agent-docs-and-session-hygiene`](../../.agents/skills/girl-agent-docs-and-session-hygiene/SKILL.md) §4–§5）。
