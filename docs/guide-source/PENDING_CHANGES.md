# 待同步增量变更集（Pending Guide Changes）

本文件记录自基线提交 `1344e84` 之后、尚未合入 `zh_cn/` 全量基线且待 refine 引导消费的新增/修改事实。

---

## [待提交] 水球配方器、铁/金/钻结晶链路与聚合术对数加速

### 一、新增机制：水球专用配方器（`gyromancy:water_brewing`）

影响基线：`zh_cn/projectiles_water.md`（第六节）

- 水球的固修饰酿造效果（`gyromancy:brewing`）现优先匹配专用水球配方器 `gyromancy:water_brewing`，未命中时保持原有的原版酿造路线回退。
- **JSON 配方能力**：
  - `ingredients`：1 个或多个原料（支持重复原料与同堆叠多份消耗，精确 1 对 1 匹配）。
  - `results`：1 个或多个产物物品堆（全部生成在水球上方）。
  - `brewing_time`：可选，基础耗时刻数，默认 `400` 刻（20 秒）。
  - `element_ranges`：可选，元素浓度区间数组（与火球专用熔炼 `gyromancy:smelt` 相同，支持仅下限 `min`、仅上限 `max` 或上下限同时限定，按水球覆盖区域的平均浓度判定；中途不满足或原料离开/数量不足时取消）。

### 二、新增状态效果、物品与方块

影响基线：`zh_cn/materials_and_inks.md`、`zh_cn/projectiles_water.md`

#### 1. 状态效果

| 效果 | 注册 ID | 作用 |
| --- | --- | --- |
| 铁皮 | `gyromancy:iron_skin` | 正面效果：护甲 `+4`、攻击力 `+2` |
| 闪亮 | `gyromancy:shiny` | 正面效果：金晶药水状态标记 |

#### 2. 物品与方块

| 名称 | 注册 ID | 获取方式与 JSON 链接 | 行为与掉落 |
| --- | --- | --- | --- |
| 铁粉 | `gyromancy:iron_powder` | 研钵研磨 [iron_powder.json](../../src/main/resources/data/gyromancy/recipe/iron_powder.json)；1 级粉碎术 [crush_iron_ingot.json](../../src/main/resources/data/gyromancy/recipe/crush_iron_ingot.json) | 铁晶药水原料 |
| 铁晶药水 | `gyromancy:iron_crystal_potion` | 水球配方（铁粉 + 土元素结晶粉，400 刻）[water_brewing_iron_crystal_potion.json](../../src/main/resources/data/gyromancy/recipe/water_brewing_iron_crystal_potion.json) | 可饮用（返还玻璃瓶）：获得 **1:20（1600 刻）铁皮**；手持右键深板岩直接将其转化为**铁晶**（返还玻璃瓶） |
| 铁晶 | `gyromancy:iron_crystal` | 铁晶药水右键深板岩，或无序合成 [iron_crystal.json](../../src/main/resources/data/gyromancy/recipe/iron_crystal.json)（铁晶药水 + 深板岩） | 可放置，聚合术铁矿催化剂；挖掘掉落深板岩（精准采集掉自身），见 [iron_crystal.json](../../src/main/resources/data/gyromancy/loot_table/blocks/iron_crystal.json) |
| 金粉 | `gyromancy:gold_powder` | 研钵研磨 [gold_powder.json](../../src/main/resources/data/gyromancy/recipe/gold_powder.json)；1 级粉碎术 [crush_gold_ingot.json](../../src/main/resources/data/gyromancy/recipe/crush_gold_ingot.json) | 金晶药水原料 |
| 金晶药水 | `gyromancy:gold_crystal_potion` | 水球配方（金粉 + 土元素结晶粉，400 刻）[water_brewing_gold_crystal_potion.json](../../src/main/resources/data/gyromancy/recipe/water_brewing_gold_crystal_potion.json) | 可饮用（返还玻璃瓶）：获得 **1:20（1600 刻）闪亮**、单次瞬间治疗、4 点伤害吸收（1:20）与饥饿（1:20）；手持右键深板岩直接将其转化为**金晶**（返还玻璃瓶） |
| 金晶 | `gyromancy:gold_crystal` | 金晶药水右键深板岩，或无序合成 [gold_crystal.json](../../src/main/resources/data/gyromancy/recipe/gold_crystal.json)（金晶药水 + 深板岩） | 可放置，聚合术金矿催化剂；挖掘掉落深板岩（精准采集掉自身），见 [gold_crystal.json](../../src/main/resources/data/gyromancy/loot_table/blocks/gold_crystal.json) |
| 钻石晶种 | `gyromancy:diamond_crystal_seed` | 水球配方（钻石 + 土元素结晶粉，400 刻）[water_brewing_diamond_crystal_seed.json](../../src/main/resources/data/gyromancy/recipe/water_brewing_diamond_crystal_seed.json) | 可放置，聚合术钻石矿催化剂；挖掘掉落钻石（精准采集掉自身），见 [diamond_crystal_seed.json](../../src/main/resources/data/gyromancy/loot_table/blocks/diamond_crystal_seed.json) |

### 三、修改与新增：聚合术（`gyromancy:aggregation_field`）

影响基线：`zh_cn/effects_aggregation_field.md`（第三、四节）

- **【修改，覆盖旧规则】元素加速系数**：由线性 `max(0.1, n ÷ 1000)` 改为对数 `max(0.1, ln(max(0, 场内平均土元素浓度) ÷ 1000 + 1))`。
- **【新增】金属与钻石矿石聚合配方**（均默认 `chain: true`）：

| 输入方块 | 场内催化方块 | 产物方块 | 基础刻数 | 配方 JSON |
| --- | --- | --- | --- | --- |
| 深板岩（`minecraft:deepslate`） | 铁晶（`gyromancy:iron_crystal`） | 深板岩铁矿石（`minecraft:deepslate_iron_ore`） | 1000 | [aggregation_deepslate_to_iron_ore.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_iron_ore.json) |
| 深板岩（`minecraft:deepslate`） | 铁块（`minecraft:iron_block`） | 深板岩铁矿石（`minecraft:deepslate_iron_ore`） | 1000 | [aggregation_deepslate_to_iron_ore_from_block.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_iron_ore_from_block.json) |
| 深板岩（`minecraft:deepslate`） | 金晶（`gyromancy:gold_crystal`） | 深板岩金矿石（`minecraft:deepslate_gold_ore`） | 2000 | [aggregation_deepslate_to_gold_ore.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_gold_ore.json) |
| 深板岩（`minecraft:deepslate`） | 金块（`minecraft:gold_block`） | 深板岩金矿石（`minecraft:deepslate_gold_ore`） | 2000 | [aggregation_deepslate_to_gold_ore_from_block.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_gold_ore_from_block.json) |
| 深板岩（`minecraft:deepslate`） | 钻石晶种（`gyromancy:diamond_crystal_seed`） | 深板岩钻石矿石（`minecraft:deepslate_diamond_ore`） | 10000 | [aggregation_deepslate_to_diamond_ore.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_diamond_ore.json) |
| 深板岩（`minecraft:deepslate`） | 钻石块（`minecraft:diamond_block`） | 深板岩钻石矿石（`minecraft:deepslate_diamond_ore`） | 10000 | [aggregation_deepslate_to_diamond_ore_from_block.json](../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_diamond_ore_from_block.json) |

---

## [待提交] 位置簇（PositionOp）加减运算与方向叠加体系

影响基线：`zh_cn/modifiers.md`、`zh_cn/syntax_and_structure.md`

### 一、新增位置空间运算

| 术式 | 注册 ID | 中心符文 | 参数队列 | 行为 |
| --- | --- | --- | --- | --- |
| 位置加 | `gyromancy:position_add` | 无（纯外环） | `circle_outer`（1+ 个位置簇）、`outer_circle_1`（可选，0-1 个向量簇） | 合并内部所有位置簇的实例化结果；若提供偏移向量，则将全部输出位置平移该向量 |
| 位置减 | `gyromancy:position_subtract` | 禁（`gyromancy:eliminate`） | `circle_outer`（1+ 个被减位置簇）、`outer_circle_1`（1 个减去位置簇）、`outer_circle_2`（可选，0-1 个向量簇） | 仅保留被减空间中**不落入**减去空间范围内的实例化点位；可选向量用于平移被减去的空间范围 |

### 二、新增方向操作符与层级方向叠加规则

- **层级自动叠加与密文权重规则**：所有方向型位置操作符（`gyromancy:engaging`、`gyromancy:position_toward_origin`、`gyromancy:position_direction`）自身均属于 `PositionOp`，均可嵌套包裹 1+ 个子 `PositionOp`，并支持与向量簇相同的**可选密文倍率**（`secret_text_1`..`secret_text_13` 位掩码编码，含 `壹` 时取倒数）控制自身方向权重。嵌套相加时保留权重不归一化，在最终使用时（初始发射 `PlacementEmitOp` 与每刻回调 `PlacementDirectionPayload`）统一自动归一化为单位方向向量；包裹非方向源（如 `gyromancy:spacing`）时则直接覆写默认朝向。
- **朝向法阵（`gyromancy:position_toward_origin`）**：中心符文为 魔（`gyromancy:engaging`）+ 曲（`gyromancy:curl`），可选 反（`gyromancy:revert`），包裹 1+ 个子 `PositionOp`。每刻实时计算当前点位指向法阵原点（`arrayOrigin - pos`）的单位方向向量（含 `反` 时取反为背离法阵原点）并与内层方向叠加。
- **方向叠加（`gyromancy:position_direction`）**：中心符文为 前（`gyromancy:arrow`），可选 反（`gyromancy:revert`）与密文权重，队列参数为 `circle_outer`（1+ 个位置簇）与 `outer_circle_1`（1+ 个向量簇）。在激活实例化时对向量簇求和作为常量方向（含 `反` 时取反），并在赋值与回调中与内层方向叠加。
- **随机朝向（`gyromancy:position_random_direction`）**：中心符文为 裂（`gyromancy:split`），可选密文权重，包裹 1+ 个子 `PositionOp`。在激活实例化时为每个展开出的位置实例独立生成一个 3D 球面均匀随机单位方向（按密文权重缩放并随实例持久化），并在赋值与回调中与内层方向叠加。
- **散布修饰等密度排布（`gyromancy:spacing`）**：新增可选符文 裂（`gyromancy:split`）；携带 `裂` 时将原有的随机采样切换为在形状范围内按各向同性 3D 立方晶格等密度排布（精确输出指定数量点位）。
