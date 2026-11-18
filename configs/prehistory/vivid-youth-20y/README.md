# 20年全维度鲜活前史与双分辨率记忆构建流水线 (`vivid-youth-20y`)

这套配置、分类约束与多卷编译脚本面向**任意新建或待补全的数字生命角色**，将角色从记事到入场前的二十年真实日常稳定复现为「**9 大维度全量常驻口语底色（Resolution 1，约 230+ 条 / 约 1.2 万字符，走 Prompt 静态 KV-Cache）+ 结构化细粒度场景档案与主动记忆检索（Resolution 2）**」。

## 9 大强制生命维度（`taxonomy.json`）

为了避免作者只围绕少数几个样本场景写得单薄，`taxonomy.json` 强制要求每部 20 年前史至少涵盖 **155 条精编场景** 与 **225 条常驻口语底色**，且必须在以下 9 个维度全部达标（编译期校验不通过直接报错）：

1. `bodily_sensory`（身体印记与小病小痛，`>=14`）
2. `generational_media`（同代媒介记忆与中二黑历史，`>=16`）
3. `food_taste`（味觉偏执、家乡胃与下厨翻车，`>=16`）
4. `bookstore_neighborhood`（原生家庭/街坊与市井百态，`>=16`）
5. `family_folds`（家庭褶皱、代际矛盾与父母渐老，`>=16`）
6. `friendship_dynamics`（友谊走散、暗自吃醋与死党默契，`>=18`）
7. `campus_gossip_teachers`（校园众生相、怪老师与多维吃瓜库，`>=26`，确保吃瓜储备充足不重复）
8. `solitude_aesthetics`（独处怪癖、白日梦与审美/精神启蒙，`>=16`）
9. `clumsy_adulting`（笨拙的初入成人世界切片，`>=16`）

## 目录结构

- `taxonomy.json`：9 维度下限及总条数门禁规则，防止记忆编撰偏科或单薄。
- `authoring/*.md`：按人生阶段与卷别编写的高颗粒度切片（每卷不超过 `PrehistoryArchiveDocument` 单卷 256 条记录上限，超量可自然分卷串联）。每条必须标注 `dimension`、`line`、`occurred_from`、`occurred_until`、`people`、`trace`、`scene`（可选 `think`）。
- `entities.json`：前史涉及的历史人物声明（保留已有档案同款 `entity_ref` 与 `label` 避免冲突）。
- `existing_traces.json`：从早期历史档案全量提炼的第一人称口语轨迹（确保零遗漏；全新角色置 `[]`）。
- `causal_arcs.json`：贯穿二十年的长线因果故事弧定义（指定 `arc_id`、`capstone_key`、`member_record_ids` 及完整第一人称起承转合长叙事 `narrative_1p`），编译器据此自动构建跨卷 `StoryEpisode` 与 `NativeLegacyLink` 有向因果边。
- `standalone_traces.json`：未并入长线弧的独立日常片段精炼口语表达（可选覆盖，保留全部人/物/笑点零丢失）。
- `autobiographical_traces.json`：由 `build_and_install.py` 编译生成「第一部分：九条长线因果脉络（含起承转合全细节）+ 第二部分：其余百余件事全细节」双层结构，供 `companion_daemon.world_v2.autobiographical_traces` 注入 `CompanionIdentityFrame.autobiographical_timeline`。
- `build_and_install.py`：确定性分卷编译器与增量安装器（零模型调用）：
  - 校验 9 维度达标门禁；
  - 对库中已安装卷自动核验 `manifest_hash` 一致性（确保永不漂移篡改）；
  - 按 `VOLUMES` 顺序增量编译并安装未入库新卷（含第 3 卷因果收束卷 `StoryEpisode` + `cross_story_links`），同时直接初始化全部 `active` `memory_candidates`，所有 `event` 块自动进入 `anchor_catalog` 供事件机与多跳 `lived_story` BFS 检索回调。

## 复用步骤

1. 复制本目录（如 `configs/prehistory/<character>-20y/`），按新角色调整 `taxonomy.json`（保留 9 维度框架）、`entities.json`、`existing_traces.json`（从零创建置 `[]`）及 `authoring/*.md`；
2. 调整 `build_and_install.py` 中的 `VOLUMES` / `DEFAULT_WORLD_ID` / `DEFAULT_BORN_AT`，执行试编译核对 9 维度计数与哈希：
   ```bash
   PYTHONPATH=src .venv/bin/python configs/prehistory/vivid-youth-20y/build_and_install.py \
       --source-db data/companion.epoch2.sqlite \
       --out-dir /tmp/vivid20y-pkg
   ```
3. 先对临时备份库试装与回归，再停服安装到生产库并重启服务：
   ```bash
   PYTHONPATH=src .venv/bin/python configs/prehistory/vivid-youth-20y/build_and_install.py \
       --source-db data/companion.epoch2.sqlite \
       --install-db data/companion.epoch2.sqlite
   ```
