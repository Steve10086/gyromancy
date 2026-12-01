# 聚合术（副本）

聚合术（`gyromancy:aggregation_field`）是一种土元素场类效果（实体 `gyromancy:aggregation_field`）。它在固定形状覆盖的区域内，按数据驱动的聚合配方（`gyromancy:aggregation`）同步转化方块。

## 一、参数与符文

- 中心符文：土（`gyromancy:earth`）与旋（`gyromancy:drain`），两者各必须且只能存在一个。
- 可选参数符文：魔（`gyromancy:engaging`），可出现任意数量；存在时附加魔力转化效果（每 10 刻抽取场内所有正值魔力并平均分配为土元素加入场内每个方块）。
- 形状子结构：必须且只能存在**唯一一个**形状子结构（`gyromancy:field_shape`，见《修饰：形状》）。
- 不接受其他直属符文或子结构（包括动量、箭头、反符文等）。
- 施放需求：**20 点土元素**（见《元素与魔力》第五节）。

## 二、覆盖范围与转化规则

- 聚合场为固定位置的静态魔场，法阵被破坏时消散；同类重合的聚合场中平均能量较低的一方消散。
- 场内覆盖的**所有方块位置均可同时独立进行转化**。
- 当某位置当前方块满足一个或多个聚合配方（输入方块匹配，且配方要求的可选催化方块在“有效存在集合”中）时：
  - **链式反推（`chain`，可选布尔值，默认 `true`）**：若配方允许 `chain` 且其催化方块已处于有效存在集合中，则该配方的输入方块也会被视为有效存在，如此反复扩展直到收敛。例如场内仅放入**土元素晶种**（`gyromancy:earth_crystal_seed`）时，会依次反推视为存在深板岩、石头与泥土，从而使空气一路经由泥土、石头、深板岩转化为土元素结晶原矿；若某配方显式设置 `"chain": false`，则不参与反推。
  - 若存在多个可行配方，每次开始转化时从所有可行配方中**均匀随机**选择一个执行。
  - 若转化过程中该位置的方块被外部改变，或所需的催化方块不再处于有效存在集合中，该位置的转化进度清除。
  - 进度累计达到配方的 `duration`（基础刻数）时，该位置方块直接替换为产物方块。

## 三、效率倍率

聚合场内每个位置每刻推进的转化进度为：

$$\text{每刻进度} = \text{位置系数} \times \text{元素系数}$$

- **位置系数**：从形状边界的 **0.5** 到形状中心的 **1.5** 线性递增（`1.5 − clamp(归一化距离, 0, 1)`）。
  - 圆形/椭球形状按椭球归一化径向距离计算；矩形形状按局部三轴归一化切比雪夫距离计算。
- **元素系数**：`max(0.1，ln(max(0，场内平均土元素浓度) ÷ 1000 + 1))`（对数加速）。

## 四、内置聚合配方

所有配方均通过 `gyromancy:aggregation` 类型 JSON 配置读取（均默认 `chain: true`）：

| 输入方块 | 场内催化方块要求 | 产物方块 | 基础刻数（`duration`） | 配方 JSON |
| --- | --- | --- | --- | --- |
| 空气（`minecraft:air`，含洞穴/虚空空气） | 无 | 泥土（`minecraft:dirt`） | 200 | [aggregation_air_to_dirt.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_air_to_dirt.json) |
| 泥土（`minecraft:dirt`） | 石头（`minecraft:stone`） | 石头（`minecraft:stone`） | 300 | [aggregation_dirt_to_stone.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_dirt_to_stone.json) |
| 石头（`minecraft:stone`） | 深板岩（`minecraft:deepslate`） | 深板岩（`minecraft:deepslate`） | 400 | [aggregation_stone_to_deepslate.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_stone_to_deepslate.json) |
| 深板岩（`minecraft:deepslate`） | 土元素晶种（`gyromancy:earth_crystal_seed`） | 土元素结晶原矿（`gyromancy:earth_crystal_ore`） | 600 | [aggregation_deepslate_to_earth_crystal_ore.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_earth_crystal_ore.json) |
| 深板岩（`minecraft:deepslate`） | 铁晶（`gyromancy:iron_crystal`） | 深板岩铁矿石（`minecraft:deepslate_iron_ore`） | 1000 | [aggregation_deepslate_to_iron_ore.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_iron_ore.json) |
| 深板岩（`minecraft:deepslate`） | 铁块（`minecraft:iron_block`） | 深板岩铁矿石（`minecraft:deepslate_iron_ore`） | 1000 | [aggregation_deepslate_to_iron_ore_from_block.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_iron_ore_from_block.json) |
| 深板岩（`minecraft:deepslate`） | 金晶（`gyromancy:gold_crystal`） | 深板岩金矿石（`minecraft:deepslate_gold_ore`） | 2000 | [aggregation_deepslate_to_gold_ore.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_gold_ore.json) |
| 深板岩（`minecraft:deepslate`） | 金块（`minecraft:gold_block`） | 深板岩金矿石（`minecraft:deepslate_gold_ore`） | 2000 | [aggregation_deepslate_to_gold_ore_from_block.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_gold_ore_from_block.json) |
| 深板岩（`minecraft:deepslate`） | 钻石晶种（`gyromancy:diamond_crystal_seed`） | 深板岩钻石矿石（`minecraft:deepslate_diamond_ore`） | 10000 | [aggregation_deepslate_to_diamond_ore.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_diamond_ore.json) |
| 深板岩（`minecraft:deepslate`） | 钻石块（`minecraft:diamond_block`） | 深板岩钻石矿石（`minecraft:deepslate_diamond_ore`） | 10000 | [aggregation_deepslate_to_diamond_ore_from_block.json](../../../src/main/resources/data/gyromancy/recipe/aggregation_deepslate_to_diamond_ore_from_block.json) |
