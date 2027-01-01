# 待同步增量变更集（Pending Guide Changes）

本文件记录自最近一次基线合并之后、尚未合入 `zh_cn/` / `en_us/` 手册基线且待 refine 引导消费的新增/修改事实。

---

## [待提交] 定时触发（`gyromancy:timed_trigger`）与红石注魔石砖联动

影响基线：`zh_cn/effects_other.md`、`zh_cn/runes.md`、`zh_cn/tools.md`

### 一、定时触发（`gyromancy:timed_trigger`）

- **分类**：Trigger（触发器类，与 `gyromancy:on_discard` 同类），作为启动信号而非停止信号；运行时结构对齐 `LoopOp`（同时实现 `PersistentOp` 与 `EntityPayloadContributor`）。
- **符文与参数**：
  - 中心符文：曲（`gyromancy:curl`，必需 1 个）。
  - 延时参数：秘文（`gyromancy:secret_text_1`..`13`，必需 1+ 个），采用与 `ShapeOp` / `SecretTextOp` 相同的**二进制位掩码编码**（`1 << ordinal`，范围 `1`–`8191` 刻）。
  - 子结构：0 个或多个持续型效果（`PersistentOp`）。
- **触发与持久化行为**：
  - **独立/复合法阵态**：激活后开始倒计时 `N` 刻；倒计时进度持久化保存在 `ArrayObject.scratchData` 中，世界或区块重载后继续剩余读条，不会重新计时。到达目标刻时激活全部子效果。
  - **红石注魔石砖联动**：在未达到目标刻前，该定时触发器及其子树的符文对 `gyromancy:redstone_mana_infused_stone_bricks` 保持静默（红石输出 `0`）；到达目标刻触发瞬间立即解除静默并刷新红石状态（红石输出变为 `15`）。支持单砖定时信号与多分支/串联嵌套复合法阵的顺序时序信号。
  - **实体内嵌态**：嵌套在火球、魔场等实体效果内时作为实体每刻载荷运行（`Codec` 持久化已读刻数与触发状态），经过 `N` 刻后在实体当前位置触发子效果。
