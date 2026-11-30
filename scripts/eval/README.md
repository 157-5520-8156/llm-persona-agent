# Mind v3 可复现评测基建

本目录提供 Mind v3 的离线语料提取、多场景采样评测、时间压缩长程沙盒、离线绊线诊断与盲审配对计分工具，对应 `.agents/skills/girl-agent-iteration-discipline/`（§2–§3）与 `girl-agent-research-and-eval/`。

> **不可逾越的红线**：
> 1. **`tripwires.py` 的 6 项绊线指标及其诊断规则只用于离线回归诊断，绝不接入角色生产链路，也绝不写进任何提示词或禁词表**（避免引发粉红大象效应与古德哈特效应）。
> 2. **盲审输入只能使用 `dialogue_only.md`**（或经 `make_blind_pack.py` 生成的 `blind_pack.md`），严禁把 `tripwires.py` 统计表或 `metrics.json` 喂给盲审子 Agent。
> 3. **`data/` 已被 `.gitignore` 忽略**：私人聊天语料与评测产物全部保存在 `data/eval/` 下，严禁将私人对话原文提交入 git。

---

## 目录与输出位置

| 路径 | 用途 | 是否入库 |
|---|---|---|
| `scripts/eval/` | 评测、语料提取、绊线与盲审脚本 | 入库 |
| `tests/eval/` | 离线单元测试（零 API 花费） | 入库 |
| `data/eval/replay/` | 从 `companion.epoch2.sqlite` 只读提取的用户侧回放段与 `INDEX.md` | 不入库 |
| `data/eval/seeds/` | 固定世界状态种子（`seed_real_world_v1.json`） | 不入库 |
| `data/eval/runs/<label>/` | `run_eval.py` 产物（`dialogue_only.md`, `full_trace.md`, `metrics.json`, `cost.json`） | 不入库 |
| `data/eval/longitudinal/<label>/` | `longitudinal.py` 按天快照（`day_XX.md/json` + 汇总原稿与费用） | 不入库 |
| `data/eval/blind/<pair>/` | `make_blind_pack.py` 生成的 `blind_pack.md` 与 `key.json` | 不入库 |

---

## 用法

### 1. 提取真实回放语料（`extract_replay_corpus.py`）

只读打开 `data/companion.epoch2.sqlite`（`?mode=ro`），按 `> 2h` 静默切分 `ObservationRecorded`，筛选覆盖「日常、冷淡/敷衍、低信息、长段倾诉、观点、打闹、多条连发」的 12–20 段会话，剥离账号与消息 ID 后写入 `data/eval/replay/`：

```bash
.venv/bin/python scripts/eval/extract_replay_corpus.py
```

### 2. 多场景采样评测（`run_eval.py`，对应 T1 / T2）

整合回放段（`replay_*`）、深聊场景（`deep_*`）与种子切片（`r1..r5`），每个场景在独立临时 SQLite 上通过 `MindV3Runtime` 真实链路跑 `k` 次独立采样（默认 `k=3`），按回放相对时间推进模拟时钟：

```bash
# 查看所有可用场景
.venv/bin/python scripts/eval/run_eval.py --list

# 跑指定子集（例如冒烟或 T1/T2 抽样）
.venv/bin/python scripts/eval/run_eval.py \
  --label baseline_v1 \
  --k 3 \
  --scenarios replay_01_lowinfo_ping,replay_09_vent_baoyan,deep_b_worldview,r2_friction_anger \
  --max-cny 5

# 跑全套（回放 + 深聊 + 5切片，按预算封顶）
.venv/bin/python scripts/eval/run_eval.py --label full_baseline --k 3 --max-cny 10
```

参数说明：
- `--k`：每个场景独立采样次数（默认 `3`，正式 A/B 建议 `3`–`5`）。
- `--scenarios`：逗号分隔的场景 ID、前缀或分组名（`all` | `replay` | `deep` | `regime`）。
- `--max-cny`：累计费用上限（默认 `5` 元），每轮与每场景前实时核对 `model_usage`，达到即停并保存已完成产物。
- `--provider`：可选覆盖主模型供应商（默认严格读取 `.env`）。
- `--user-mode`：`fixed`（默认，可复现零捧哏固定人类台词）或 `llm`（仅用于 `r1..r5` 追问，受反捧哏提示约束）。

### 3. 长程时间压缩沙盒（`longitudinal.py`，对应 T3）

在单一持久化临时 SQLite 上推进 `days` 天（默认 `7` 天），每日运行真实 `WorldEngine.tick`、对话轮次、异步 bookkeeper、夜间独处反思，并按 7 天周期触发慢周期整理：

```bash
.venv/bin/python scripts/eval/longitudinal.py --label week1_base --days 7 --turns-per-day 4 --max-cny 5
```

### 4. 离线绊线统计与偏移比较（`tripwires.py`）

基于 `dialogue_only.md` / `full_trace.md`（或运行目录）统计 `iteration-discipline` §2.3 的 6 项分布级绊线：

```bash
# 单次诊断
.venv/bin/python scripts/eval/tripwires.py data/eval/runs/baseline_v1

# 比较两次运行偏移 (B - A)
.venv/bin/python scripts/eval/tripwires.py --compare data/eval/runs/baseline_v1 data/eval/runs/candidate_v1
```

### 5. 盲审配对与统计裁决（`make_blind_pack.py` & `score_blind.py`，对应 T4）

```bash
# 生成打乱配对的盲审包与密钥
.venv/bin/python scripts/eval/make_blind_pack.py \
  --run-a data/eval/runs/baseline_v1 \
  --run-b data/eval/runs/candidate_v1 \
  --seed 20261130

# 根据裁决文件（JSON 或 P01: A/B/平 文本）还原胜负并调用 ab_verdict.py 检验显著性
.venv/bin/python scripts/eval/score_blind.py \
  --key data/eval/blind/baseline_v1_vs_candidate_v1/key.json \
  --verdicts path/to/verdicts.txt
```

---

## 费用估算（基于 `.env` 当前常见路由，按 KV Cache 命中率 ~85–90% 估算）

实际花费随上下文长度、KV Cache 命中率及 `.env` 中 `MIND_V3_PROVIDER` 变化（所有运行均以 `cost.json` 实测为准）：

| 任务规模 | OpenRouter (`gemini-3.5-flash-lite` + DeepSeek 后台) | DeepSeek (`deepseek-chat`) | TokenHub (`hy4`) |
|---|---|---|---|
| 冒烟（2 场景 × `k=1` + 1 天长程 4 轮） | ~¥0.05 – ¥0.25 | ~¥0.15 – ¥0.45 | ~¥0.20 – ¥0.60 |
| 中型 T1/T2（6 场景 × `k=3`） | ~¥0.40 – ¥1.20 | ~¥1.20 – ¥2.80 | ~¥1.50 – ¥3.50 |
| 7 天长程 T3（7 天 × 4 轮/天） | ~¥0.30 – ¥0.90 | ~¥0.90 – ¥2.20 | ~¥1.20 – ¥3.00 |
| 全套 28 场景 × `k=3`（~360+ 轮） | ~¥1.80 – ¥4.50 | 建议分批或 `--max-cny 12` | 建议分批或 `--max-cny 15` |

---

## 离线测试

```bash
.venv/bin/python -m pytest tests/eval -q -p no:cacheprovider
```
