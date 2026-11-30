---
name: girl-agent-docs-and-session-hygiene
description: >-
  Truth-source priority, documentation lifecycle, config/doc drift checks, repository hygiene, and
  long-session handoff habits strictly for Girl-Agent (/Users/geoff/Projects/Girl-Agent). Activate
  when starting work in this repo, reading or writing docs/skills/AGENTS.md, changing models,
  temperatures, sampling or feature flags, finishing a phase, writing a handoff, or when a session
  has grown long.
---

# Girl-Agent 文档真源与会话卫生

> **生效范围**：仅适用于 `/Users/geoff/Projects/Girl-Agent`。用于消除文档/配置/代码三方漂移，并防止超长设计会话导致的注意力漂移与跨会话失忆。

---

## §0 背景

2026-11-30 项目复盘发现多处文档、配置与代码的实质性漂移，例如：

- 血泪坑清单称 DeepSeek 的 `frequency_penalty` / `presence_penalty` 是 no-op，但 `mind_core.py` 的 `think()` 仍在传入；
- 文档写当前默认主角色是 `tokenhub / hy4-flash`，而 `.env` 实际配置并非如此；
- 前台采样温度硬编码在 `think()` 中，而 `AGENTS.md` 声称 `.env` 是唯一实时真源；
- `README.md` 和 `CLAUDE.md` 仍以 World V2 为主描述，实际线上通过 `GIRL_AGENT_MIND_ENGINE=v3` 运行 Mind v3。

同时，单个设计会话连续跑至上万步时，容易产生上下文漂移、遗忘早期共识与无意识加码局部规则的问题。

---

## §1 真源优先级（冲突时从上往下信）

当多处资料互相冲突时，严格按以下顺位采信：

1. **代码 + `.env` + `configs/character.yaml`**（实时运行行为的唯一真源）
2. **`git log` 与 `git diff`**（真实变更历史）
3. **`AGENTS.md` 与 `.agents/skills/`**（现行协作宪章与实操规范）
4. **`docs/operations/architecture-map-and-scars.md`**（注意逐条核实该条适用 World V2 还是 Mind v3）
5. **其余 `docs/**`**（视为历史设计或过往阶段证据）

> 从任何文档得到的"当前状态"结论，**动手前必须用代码或 `.env` 核实一次**。一旦发现不一致，必须在回复中明确指出，并按 §3 处理。

---

## §2 引擎识别

- 开工前先检查 `.env` 中的 `GIRL_AGENT_MIND_ENGINE`：当前为 `v3`，主运行代码在 `src/companion_daemon/mind_v3/`。
- `world_v2` 的文档和结论，除非明确写明同样适用于 `v3`，否则只作背景参考，**不得直接把 v2 的结论套用到 v3**。
- `v3` 对 `v2` 的实际代码依赖，以实时检索结果为准：
  ```bash
  grep -n "world_v2" src/companion_daemon/mind_v3/*.py
  ```

---

## §3 文档生命周期

1. **改实现同步改文档**：凡改变模型、温度、采样参数、功能开关、上下文结构或运行入口时，应在同一提交里更新对应文档；如果因故未同步更新，必须在汇报中明确说明。
2. **数值只在一处维护**：文档原则上写"以 `<文件>:<符号>` 为准"而不抄死数值；确需写数值时，必须注明`"截至 YYYY-MM-DD"`。
3. **发现文档过时但本次不修**：在文档顶部加上一行警示，不放任误导后续 Agent：
   `> ⚠️ 截至 YYYY-MM-DD 部分内容已过时：<简述哪部分过时>`
4. **被取代的文档**：移入 `docs/archive/`，或在文档顶部标明`"已被 <新文档> 取代"`，不要在旧文档末尾无限追加新章节。
5. **血泪坑新条目格式**：必须包含五要素——**适用引擎**、**现象**、**根因类别（R1–R7）**、**证据（提交哈希或原稿路径）**、**仍需遵守的约束**。不写营销式形容词。
6. **新增规则前先去重与定判据**：先检查现有 skill 是否已经覆盖；没有命令、测试或明确判据的纯口号规则，先想清楚怎么检查再写。

---

## §4 漂移自检命令（开工时和阶段收尾时运行）

```bash
cd /Users/geoff/Projects/Girl-Agent
grep -E '^(GIRL_AGENT_MIND_ENGINE|MIND_V3_[A-Z_]+|WORLD_V2_CHARACTER_(PROVIDER|MODEL|TEMPERATURE))=' .env | grep -viE 'key|token|secret'
grep -nE 'temperature=|fg_temp|frequency_penalty|presence_penalty' src/companion_daemon/mind_v3/mind_core.py | head -20
grep -nE '默认主角色|frequency_penalty|presence_penalty' docs/operations/architecture-map-and-scars.md AGENTS.md
```

对比三处输出；若发现模型、温度、惩罚参数或引擎口径存在矛盾，必须在回复中逐条列出。

---

## §5 会话与交接

1. **单会话单阶段**：一个会话只负责一个阶段或一个明确主题。阶段完成，或会话长到需要反复回顾早期结论（经验值：数千步）时，写完交接文档后即开新会话，不拖入上万步。
2. **交接文档位置与模板**：放在 `docs/handoffs/YYYY-MM-DD-<主题>.md`，必须包含以下六节：
   - **目标与阶段**：当前所处阶段与收尾范围；
   - **已做决定**：每项决定附上理由与证据路径；
   - **被否决的方案及原因**：避免下个会话重踩；
   - **当前基线**：基准提交哈希、原稿路径、绊线数值；
   - **未决问题与观察清单**：尚未升级为发现的单次观察项；
   - **下一步**：具体到目标文件与验证方式。
3. **资产归仓**：会话 `scratch` 目录里可复用的评测脚本与基线种子，阶段收尾时必须迁入仓库（如 `scripts/eval/`、`fixtures/eval/`），否则下一个会话无法复现基线。
4. **开工检查（3 步）**：
   - `git status -sb`：同一工作区可能存在并行会话，**只提交自己修改或新增的文件**（新文件先 `git add`，再用 `git commit -m "…" -- <paths>`）；
   - `git log --oneline -10`：确认最近基线与并行提交；
   - 运行 **§4 漂移自检命令**。

---

## §6 仓库卫生

- **及时提醒推送**：本地提交积压过多会带来丢失风险，阶段收尾时应提醒项目负责人执行推送；**Agent 严禁自行 `git push`**。
- **隔离个人文件与大文件**：个人文件（如 `.m4a` / `.zip`）和大文件不得入库，提交前必须检查 `git status`。
- **临时产物不污染根目录**：实验日志、临时切片和中间数据放入当前会话的 `scratch` 目录，不留在仓库根目录。
