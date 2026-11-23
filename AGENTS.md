# Girl-Agent 协作宗旨

本项目追求的是“受控的高随机”，不是由规则扮演角色。

- 角色模型拥有动机、态度、情绪表达、措辞、节奏、是否追问、是否主动联系、是否沉默以及如何使用可用能力的决定权。
- 系统负责给角色提供来源清楚的世界事实、记忆、关系、情绪、生活状态、能力和后果；这些是她判断时的环境，不是行为脚本。
- 确定性代码只守不可协商的边界：事实引用与事件权限、隐私与同意、安全与法律、外部 Action 授权、effect-once、CAS、回执和可重放性。
- 不得用关键词、正则、固定话术、动机枚举、情绪—表达矩阵、随机 `act/hold` 或硬编码社交礼仪替角色作语义决定。
- 模型结果不合法时，应向同一角色模型说明可用证据、能力和精确失败原因，允许一次受约束重选；仍失败则记录技术失败并重试，不能由本地模板冒充角色说话。
- 主、备供应商均不可用后的可见恢复若被部署，必须是显式配置、可审计且默认关闭的独立角色模型；它只能使用同一 pinned World Context，事实陈述继续通过完整来源闭包。可靠性测试期间保持关闭，未配置时仍记录技术失败，不得用确定性话术伪装成功。
- 随机性可以决定机会、时机、注意力和候选环境，但不能伪造事实、越过权限或预先决定角色的行为。
- 新机制必须回答两个问题：这是角色的决定，还是系统的硬边界？如果既非硬边界又替角色选择行为，不应进入生产路径。

开始修改 World V2 或排查线上问题前，先阅读 `CONTEXT.md`、
`docs/adr/0010-controlled-high-variance-character-agency.md`、
`docs/operations/collaboration-and-operation-habits.md`、
`docs/operations/architecture-map-and-scars.md`（1 页真源地图与血泪坑红线）与
`docs/roadmap/living-presence-north-star.md`（活人感北极星验收清单）。如果实现与该宗旨冲突，
应先修正设计，而不是继续叠加补丁规则。

## 工程问题处理

- 遇到不熟悉或反复出现的设计、可靠性、性能问题，先查官方文档、原始论文或成熟实现，结合本项目证据选方案；已核实且仍适用的资料可以复用。
- 先区分数据缺失、检索遗漏、状态／权限错误、模型生成错误和校验误判，用能区分假设的最小对照定位，再改对应模块。常规局部修正不必增加研究流程。
- 连续尝试没有产生新证据时，重新检查假设与业内方案，不重复相同付费试验或继续堆叠规则。记录来源、适用边界和验证结果，不把论文指标当成本项目效果。

## 唯一权威版本与环境基线（防多 Agent 误用）

- **唯一权威仓库与分支**：主工作区为 `/Users/geoff/Projects/Girl-Agent`，唯一权威主干分支为 `main`。任何 Agent（包括 Codex、Claude、Antigravity 子 Agent）开始任务前必须确认当前位于 `/Users/geoff/Projects/Girl-Agent` 的 `main` 最新提交（或从最新 `main` 派生），严禁误入 `/Users/geoff/Projects/Girl-Agent-*` 或 `~/.codex/worktrees/*` 等历史旧 worktree，也严禁从过时的 `codex/*`、`worktree-*` 分支检出旧代码覆盖主干。
- **唯一线上运行环境与配置**：
  - 线上配置唯一真源为仓库根目录 `.env` 与 `configs/character.yaml`（虚拟环境固定为 `/Users/geoff/Projects/Girl-Agent/.venv`）。
  - 线上常驻服务唯一入口为 macOS LaunchAgent `com.girl-agent.napcat`（`~/Library/LaunchAgents/com.girl-agent.napcat.plist` -> `~/Library/Application Support/Girl-Agent/run-production-napcat.sh`），生产数据库固定为 `data/companion.epoch2.sqlite`。
- **角色模型路线与采样温度基线（Hot-Leaf / Cold-Writer 分域）**：
  - **当前线上默认路线（2026-11 基线）**：前台主角色模型在 `.env` 配置为 `tokenhub / hy4-flash`（`WORLD_V2_CHARACTER_MODEL=hy4-flash`，`WORLD_V2_CHARACTER_TEMPERATURE=0.78`，`thinking=disabled`，`WORLD_V2_CHARACTER_TOOL_RESULT_CARRIER=json_object`）；后台世界模型为 `GLM-5.3-Flash`（`reasoning_effort=low`，`json_object`）；来源评审为 `deepseek-chat`；视觉理解 `qwen3-vl-plus`；本机 Embedding `bge-m3`。
  - **叶子表达域（按底座适配高温/自然采样）**：在当前 `hy4-flash` 路线上保持 `WORLD_V2_CHARACTER_TEMPERATURE=0.78`；若切回 DeepSeek V4.1 Fast（`deepseek-chat`）路线，前台实时对话基线为 `WORLD_V2_CHARACTER_TEMPERATURE=1.2`（`llm.py` 在温度 `> 1.05` 时自动配 `top_p=0.78` 截断中文长尾乱码），主动联系等叶子表达封顶 `<= 1.05`。
  - **持久化状态写入域（低温防滚雪球）**：凡是将自产总结写入长期记忆/反思库并反复回灌未来上下文的后台写入器（`memory_consolidation`、`private_impression_reflection`、`fact_memory_retention`、`experience_memory_retention`、`memory_withdrawal_review`、`prehistory_memory_batch`），在 `StructuredCharacterRoleFaculty` 中统一封顶 `0.75`（`state_writer_temperature`），从源头杜绝高温长尾造怪词（如生僻四字词或互动剧本）沉淀污染长期记忆库。
  - 智谱 GLM 系列模型（`glm-4.7-flash` / `GLM-5.3-Flash`，温度有效区间 `[0.0, 1.0]`）在角色相关调用中固定封顶为 `temperature=1.0` 且关闭/低档 `thinking`（状态写入器同样受 `0.75` 封顶）。
  - 严禁任何 Agent 在修复、重构或评测时擅自将 `deepseek-chat` 前台温度降回 `0.2~0.7` 或破坏当前底座的已验证温度基线，也严禁通过堆砌违背协作宗旨的“禁词表/句式禁令”代替第一人称生活入戏认知。
