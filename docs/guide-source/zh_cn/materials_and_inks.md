# 材料与墨水（副本）

本篇记录银树的获取、基础物品合成、研钵研磨、粉碎配方、粉末与墨水调配。常规静态配方以相对路径链接到对应 JSON，仅补充 JSON 未完整表达的动态逻辑。

## 一、银树与初始材料获取

银树是所有墨水基础原料（银树粉）的唯一来源。

- **世界生成**：银树自然生成于河流群系（`#minecraft:is_river`）的岸边/浅水处，见 [silver_tree.json](../../../src/main/resources/data/gyromancy/neoforge/biome_modifier/silver_tree.json)。
- **银树原木（`gyromancy:silver_log`）**：
  - 1 个银树原木可无序合成为 4 个银树木板（`gyromancy:silver_planks`），见 [silver_planks.json](../../../src/main/resources/data/gyromancy/recipe/silver_planks.json)。
  - 自然生成的银树原木带有天然标记；被采集并由玩家重新放置的原木不再具有天然标记。
  - 对带有天然标记的原木使用骨粉，且该树连通的银树原木总数不少于 9 个时，可消耗骨粉使银树继续生长；玩家放置的原木不响应骨粉。
- **银树树叶（`gyromancy:silver_leaves`）与枯萎机制**：
  - 玩家手动放置的树叶（持久状态）不会枯萎。
  - 自然生长的银树树叶不会像原版树叶那样直接腐烂消失：在随机刻中，若其半径 4 格球形范围内不存在“非枝梢的银树原木”（枝梢指天然且六面恰好只与 1 个银树原木相邻的原木），该树叶会转化为**枯萎的银树树叶（`gyromancy:withered_silver_leaves`）**。
  - 破坏活的银树树叶（不使用剪刀或精准采集）按 5%（时运 I/II/III 分别为 6.25% / 8.33% / 10%）概率掉落**银树树苗（`gyromancy:silver_sapling`），见 [silver_leaves.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/silver_leaves.json)。
- **枯萎的银树树叶（`gyromancy:withered_silver_leaves`）与银树树枝（`gyromancy:silver_branch`）**：
  - 破坏枯萎的银树树叶（不使用剪刀或精准采集）必定掉落 1 个**银树树枝（`gyromancy:silver_branch`）**，见 [withered_silver_leaves.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/withered_silver_leaves.json)。

## 二、基础材料与工具合成

| 物品 | 注册 ID | 合成配方 JSON | 说明 |
| --- | --- | --- | --- |
| 法阵学手册 | `gyromancy:guidebook` | [guidebook.json](../../../src/main/resources/data/gyromancy/recipe/guidebook.json) | 书 + 铜粒（无序） |
| 笔 | `gyromancy:pen` | [pen.json](../../../src/main/resources/data/gyromancy/recipe/pen.json) | 有序合成 |
| 研钵 | `gyromancy:mortar` | [mortar.json](../../../src/main/resources/data/gyromancy/recipe/mortar.json) | 使用燧石与**石头**（非圆石）；耐久上限 256 |
| 墨水瓶（空） | `gyromancy:ink_bottle` | [ink.json](../../../src/main/resources/data/gyromancy/recipe/ink.json) | 有序合成 |
| 铜粒 | `gyromancy:copper_nugget` | [copper_nugget.json](../../../src/main/resources/data/gyromancy/recipe/copper_nugget.json) | 1 铜锭 → 9 铜粒 |
| 铜环 | `gyromancy:copper_ring` | [copper_ring.json](../../../src/main/resources/data/gyromancy/recipe/copper_ring.json) | 4 个铜粒呈菱形排列（上下左右各 1 个） |
| 圆规 | `gyromancy:compass` | [compass.json](../../../src/main/resources/data/gyromancy/recipe/compass.json) | 有序合成 |
| 画布 | `gyromancy:canvas` | [canvas.json](../../../src/main/resources/data/gyromancy/recipe/canvas.json) | 另支持复制与升级特殊配方，见《工具》第六节 |
| 符文雕刻台 | `gyromancy:rune_carving_table` | [rune_carving_table.json](../../../src/main/resources/data/gyromancy/recipe/rune_carving_table.json) | 当前版本缺少方块战利品表（破坏不掉落） |
| 奥术印章 | `gyromancy:stamp` | [stamp.json](../../../src/main/resources/data/gyromancy/recipe/stamp.json) | 需 1 个指定雕刻铜环，雕刻结构见《雕刻》第四节 |
| 法杖 | `gyromancy:wand` | [wand.json](../../../src/main/resources/data/gyromancy/recipe/wand.json) | 需 4 个指定雕刻铜环（两种各 2 个），雕刻结构见《雕刻》第四节 |
| 土元素晶种 | `gyromancy:earth_crystal_seed` | [earth_crystal_seed.json](../../../src/main/resources/data/gyromancy/recipe/earth_crystal_seed.json) | 土元素结晶粉 + 沙子（`#minecraft:sand`）无序 1+1；挖掘掉落土元素结晶粉（精准采集掉落自身），见 [earth_crystal_seed.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/earth_crystal_seed.json) |
| 元素共鸣眼镜 | `gyromancy:element_resonance_glasses` | [element_resonance_glasses.json](../../../src/main/resources/data/gyromancy/recipe/element_resonance_glasses.json) | 丝线 + 玻璃板×2 + 魔力结晶 + 雕刻铜环 `{外圈{魔力, 魔, 旋, 外圈{风, 水, 火, 土}}}` |
| 魔晶法杖 | `gyromancy:mana_wand` | [mana_wand.json](../../../src/main/resources/data/gyromancy/recipe/mana_wand.json) | 二代法杖，将一代法杖的玻璃板换为魔力结晶、木棍换为银树树枝，保留相同雕刻铜环 |
| 橡皮 | `gyromancy:eraser` | [eraser.json](../../../src/main/resources/data/gyromancy/recipe/eraser.json) | 雕刻纸 `{外圈{魔, 水, 反}}` + 面包或皮革（无序） |
| 风晶跃迁靴 | `gyromancy:wind_boots` | [wind_boots.json](../../../src/main/resources/data/gyromancy/recipe/wind_boots.json) | 雕刻皮革靴子 `{外圈{风, 上}}` + 风元素结晶 |
| 土晶矿镐 | `gyromancy:earth_pickaxe` | [earth_pickaxe.json](../../../src/main/resources/data/gyromancy/recipe/earth_pickaxe.json) | 雕刻铁镐 `{外圈{土, 裂}}` + 土元素结晶 |
| 水晶战剑 | `gyromancy:water_sword` | [water_sword.json](../../../src/main/resources/data/gyromancy/recipe/water_sword.json) | 雕刻铁剑 `{外圈{水, 魔}}` + 水元素结晶 |
| 铁晶 | `gyromancy:iron_crystal` | [iron_crystal.json](../../../src/main/resources/data/gyromancy/recipe/iron_crystal.json) | 铁晶药水右键深板岩或无序合成（铁晶药水 + 深板岩）；聚合术铁矿催化剂；挖掘掉落深板岩（精准采集掉自身），见 [iron_crystal.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/iron_crystal.json) |
| 金晶 | `gyromancy:gold_crystal` | [gold_crystal.json](../../../src/main/resources/data/gyromancy/recipe/gold_crystal.json) | 金晶药水右键深板岩或无序合成（金晶药水 + 深板岩）；聚合术金矿催化剂；挖掘掉落深板岩（精准采集掉自身），见 [gold_crystal.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/gold_crystal.json) |
| 钻石晶种 | `gyromancy:diamond_crystal_seed` | [water_brewing_diamond_crystal_seed.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_diamond_crystal_seed.json) | 水球配方（钻石 + 土元素结晶粉，400 刻）；聚合术钻石矿催化剂；挖掘掉落钻石（精准采集掉自身），见 [diamond_crystal_seed.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/diamond_crystal_seed.json) |
| 铁晶药水 | `gyromancy:iron_crystal_potion` | [water_brewing_iron_crystal_potion.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_iron_crystal_potion.json) | 水球配方（铁粉 + 土元素结晶粉，400 刻）；饮用获 1:20 铁皮（`gyromancy:iron_skin`，护甲 +4、攻击力 +2）并返还玻璃瓶；右键深板岩转化为铁晶 |
| 金晶药水 | `gyromancy:gold_crystal_potion` | [water_brewing_gold_crystal_potion.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_gold_crystal_potion.json) | 水球配方（金粉 + 土元素结晶粉，400 刻）；饮用获 1:20 闪亮（`gyromancy:shiny`）、单次瞬间治疗、4 点伤害吸收（1:20）与饥饿（1:20）并返还玻璃瓶；右键深板岩转化为金晶 |
| 魔力富集溶液 | `gyromancy:mana_enriched_solution` | [water_brewing_mana_enriched_solution.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_mana_enriched_solution.json) / [water_brewing_mana_enriched_solution_from_shards.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_mana_enriched_solution_from_shards.json) | 水球配方（火/水/风/土结晶粉各 1，魔力 ≥ 10000，400 刻；或 3 枚魔力结晶碎片，400 刻）；施加 2 秒魔力化（`gyromancy:manaification`），结束时以魔法伤害致死并在原地留下魔力结晶块 |
| 魔力结晶块 | `gyromancy:mana_crystal_block` | 魔力化致死生成 | 发光晶体方块（亮度 7）；挖掘掉落 2–4 枚魔力结晶碎片（精准采集掉自身），见 [mana_crystal_block.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/mana_crystal_block.json) |
| 魔力结晶碎片 | `gyromancy:mana_crystal_shard` | 挖掘魔力结晶块 | 3 枚碎片投入水球可炼制 1 瓶魔力富集溶液 |
| 魔力结晶 | `gyromancy:mana_crystal` | [smelt_mana_crystal.json](../../../src/main/resources/data/gyromancy/recipe/smelt_mana_crystal.json) | 火球专用熔炼（魔力富集溶液，魔力 ≥ 10000，200 刻）；合成元素共鸣眼镜与魔晶法杖的核心材料 |
| 浸魔石砖 | `gyromancy:mana_infused_stone_bricks` | [water_brewing_mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/recipe/water_brewing_mana_infused_stone_bricks.json) | 水球配方（石砖，要求水球处于魔力富集溶液状态，不消耗状态，100 刻）；支持绘画、挖掘保留、同内容堆叠与朝向旋转；单格洗净见 [clear_mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/recipe/clear_mana_infused_stone_bricks.json)，掉落见 [mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/mana_infused_stone_bricks.json) |
| 红石浸魔石砖 | `gyromancy:redstone_mana_infused_stone_bricks` | [redstone_mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/recipe/redstone_mana_infused_stone_bricks.json) | 浸魔石砖 + 红石粉（无序）；继承浸魔石砖全部特性，表面符文所属法阵激活时输出 15 级强/弱红石信号；单格洗净见 [clear_redstone_mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/recipe/clear_redstone_mana_infused_stone_bricks.json)，掉落见 [redstone_mana_infused_stone_bricks.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/redstone_mana_infused_stone_bricks.json) |

### 土元素结晶原矿（`gyromancy:earth_crystal_ore`）

- **自然生成**：在主世界（`#minecraft:is_overworld`）以与原版金矿相同的概率与高度分布自然生成（主层 −64 至 32 梯形分布、每区块 4 脉；深层 −64 至 −48 均匀分布、每区块 0–1 脉；单脉规模 9，暴露空气丢弃率 0.5），见 [earth_crystal_ore.json（结构）](../../../src/main/resources/data/gyromancy/worldgen/configured_feature/earth_crystal_ore.json)、[earth_crystal_ore.json（主层）](../../../src/main/resources/data/gyromancy/worldgen/placed_feature/earth_crystal_ore.json)、[earth_crystal_ore_lower.json（深层）](../../../src/main/resources/data/gyromancy/worldgen/placed_feature/earth_crystal_ore_lower.json) 与 [earth_crystal_ore.json（群系修饰）](../../../src/main/resources/data/gyromancy/neoforge/biome_modifier/earth_crystal_ore.json)。
- **聚合再生**：也可在聚合术（`gyromancy:aggregation_field`）中以土元素晶种催化深板岩转化得到，见《聚合术》。
- **开采掉落**：需铁镐及以上工具采集；挖掘掉落**土元素结晶粉**（`gyromancy:earth_crystal_powder`，受时运影响，精准采集掉落原矿自身），见 [earth_crystal_ore.json](../../../src/main/resources/data/gyromancy/loot_table/blocks/earth_crystal_ore.json)。

注：**法阵配置器（`gyromancy:array_configurator`）**当前版本无生存合成配方与战利品来源（仅创造模式或指令获取）；**创造模式墨水（`gyromancy:creative_ink`）**、**创造法杖（`gyromancy:creative_wand`）**与**调试笔刷（`gyromancy:debug_brush`）**为创造/调试物品。

## 三、研磨与粉碎

### 1. 研钵研磨（特殊配方）

- 研钵（`gyromancy:mortar`）最大耐久为 **256**。
- 在合成格中将研钵与待研磨物品一起合成时，研钵保留在合成格中并消耗 1 点耐久；耐久耗尽时研钵损坏。

| 输入 | 产物 | 产物注册 ID | 配方 JSON |
| --- | --- | --- | --- |
| 银树树枝（`gyromancy:silver_branch`） | 银树粉 | `gyromancy:silver_powder` | [silver_powder.json](../../../src/main/resources/data/gyromancy/recipe/silver_powder.json) |
| 向日葵 | 向日葵粉 | `gyromancy:sunflower_powder` | [sunflower_powder.json](../../../src/main/resources/data/gyromancy/recipe/sunflower_powder.json) |
| 羽毛 | 羽毛粉 | `gyromancy:feather_powder` | [feather_powder.json](../../../src/main/resources/data/gyromancy/recipe/feather_powder.json) |
| 深板岩 | 深板岩粉 | `gyromancy:deepslate_powder` | [deepslate_powder.json](../../../src/main/resources/data/gyromancy/recipe/deepslate_powder.json) |
| 木炭 | 木炭粉 | `gyromancy:charcoal_powder` | [charcoal_powder.json](../../../src/main/resources/data/gyromancy/recipe/charcoal_powder.json) |
| 鱼类（`#minecraft:fishes`） | 鱼粉 | `gyromancy:fish_powder` | [fish_powder.json](../../../src/main/resources/data/gyromancy/recipe/fish_powder.json) |
| 铁锭 | 铁粉 | `gyromancy:iron_powder` | [iron_powder.json](../../../src/main/resources/data/gyromancy/recipe/iron_powder.json) |
| 金锭 | 金粉 | `gyromancy:gold_powder` | [gold_powder.json](../../../src/main/resources/data/gyromancy/recipe/gold_powder.json) |
| 火元素结晶（`gyromancy:fire_crystal`） | 火元素结晶粉 | `gyromancy:fire_crystal_powder` | [fire_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/fire_crystal_powder.json) |
| 水元素结晶（`gyromancy:water_crystal`） | 水元素结晶粉 | `gyromancy:water_crystal_powder` | [water_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/water_crystal_powder.json) |
| 风元素结晶（`gyromancy:wind_crystal`） | 风元素结晶粉 | `gyromancy:wind_crystal_powder` | [wind_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/wind_crystal_powder.json) |
| 土元素结晶（`gyromancy:earth_crystal`） | 土元素结晶粉 | `gyromancy:earth_crystal_powder` | [earth_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/earth_crystal_powder.json) |
| 光元素结晶（`gyromancy:light_crystal`） | 光元素结晶粉 | `gyromancy:light_crystal_powder` | [light_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/light_crystal_powder.json) |
| 暗元素结晶（`gyromancy:dark_crystal`） | 暗元素结晶粉 | `gyromancy:dark_crystal_powder` | [dark_crystal_powder.json](../../../src/main/resources/data/gyromancy/recipe/dark_crystal_powder.json) |

### 2. 粉碎术配方

粉碎术（`gyromancy:crush`）的施放条件、壳层等级计算、方块破坏与伤害规则见《其他效果》第一节。下表仅列粉碎术对掉落物生效的转换配方（要求等级 ≤ 该位置的壳层等级时生效）：

| 输入 | 产物 | 要求等级 | 配方 JSON |
| --- | --- | --- | --- |
| 向日葵 | 向日葵粉（`gyromancy:sunflower_powder`） | 1 | [crush_sunflower.json](../../../src/main/resources/data/gyromancy/recipe/crush_sunflower.json) |
| 银树树枝 | 银树粉（`gyromancy:silver_powder`） | 1 | [crush_silver_branch.json](../../../src/main/resources/data/gyromancy/recipe/crush_silver_branch.json) |
| 羽毛 | 羽毛粉（`gyromancy:feather_powder`） | 1 | [crush_feather.json](../../../src/main/resources/data/gyromancy/recipe/crush_feather.json) |
| 圆石 | 砂砾 | 1 | [crush_cobblestone.json](../../../src/main/resources/data/gyromancy/recipe/crush_cobblestone.json) |
| 深板岩 | 深板岩粉（`gyromancy:deepslate_powder`） | 1 | [crush_deepslate.json](../../../src/main/resources/data/gyromancy/recipe/crush_deepslate.json) |
| 木炭 | 木炭粉（`gyromancy:charcoal_powder`） | 1 | [crush_charcoal.json](../../../src/main/resources/data/gyromancy/recipe/crush_charcoal.json) |
| 鱼类（`#minecraft:fishes`） | 鱼粉（`gyromancy:fish_powder`） | 1 | [crush_fish.json](../../../src/main/resources/data/gyromancy/recipe/crush_fish.json) |
| 铁锭 | 铁粉（`gyromancy:iron_powder`） | 1 | [crush_iron_ingot.json](../../../src/main/resources/data/gyromancy/recipe/crush_iron_ingot.json) |
| 金锭 | 金粉（`gyromancy:gold_powder`） | 1 | [crush_gold_ingot.json](../../../src/main/resources/data/gyromancy/recipe/crush_gold_ingot.json) |
| 砂砾 | 沙子 | 2 | [crush_gravel.json](../../../src/main/resources/data/gyromancy/recipe/crush_gravel.json) |
| 火元素结晶 | 火元素结晶粉（`gyromancy:fire_crystal_powder`） | 2 | [crush_fire_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_fire_crystal.json) |
| 水元素结晶 | 水元素结晶粉（`gyromancy:water_crystal_powder`） | 2 | [crush_water_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_water_crystal.json) |
| 风元素结晶 | 风元素结晶粉（`gyromancy:wind_crystal_powder`） | 2 | [crush_wind_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_wind_crystal.json) |
| 土元素结晶 | 土元素结晶粉（`gyromancy:earth_crystal_powder`） | 2 | [crush_earth_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_earth_crystal.json) |
| 光元素结晶 | 光元素结晶粉（`gyromancy:light_crystal_powder`） | 2 | [crush_light_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_light_crystal.json) |
| 暗元素结晶 | 暗元素结晶粉（`gyromancy:dark_crystal_powder`） | 2 | [crush_dark_crystal.json](../../../src/main/resources/data/gyromancy/recipe/crush_dark_crystal.json) |

## 四、墨水与动态调配（特殊配方）

### 1. 墨水瓶动态填充规则

墨水调配配方 JSON 仅声明原料、墨水类型与单次注入量；墨水瓶的实际合并逻辑由动态合成规则决定：

- 墨水瓶（`gyromancy:ink_bottle`）可以是空的，也可以已装有墨水。单瓶容量上限为 **6400 点**。
- 调配时必须同时放入 1 个墨水瓶。原墨水瓶作为原料消耗，产物为填充后的墨水瓶。
- **同种墨水叠加**：若原瓶已装有相同类型的墨水，则原有点数加上本次加入的点数（每次固定 6400），上限截断为 6400。
- **空瓶或不同墨水替换**：若原瓶为空或装有不同墨水，原内容被清空替换，产物只保留本次加入的 6400 点新墨水。

### 2. 墨水目录、颜色与配方

所有调配配方均不包含普通“暗墨”（只有暗魔墨）。各墨水每像素携带的元素数值与符文面积换算见《元素与魔力》第二节。

| 墨水 | 墨水 ID | 颜色（RGB） | 配方 JSON |
| --- | --- | --- | --- |
| 魔力墨 | `gyromancy:mana_ink` | `FFFFFF` | [mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/mana_ink.json) |
| 水墨 | `gyromancy:water_ink` | `7FC8F8` | [water_ink.json](../../../src/main/resources/data/gyromancy/recipe/water_ink.json) |
| 火墨 | `gyromancy:fire_ink` | `FF8A80` | [fire_ink.json](../../../src/main/resources/data/gyromancy/recipe/fire_ink.json) |
| 土墨 | `gyromancy:earth_ink` | `CFA47A` | [earth_ink.json](../../../src/main/resources/data/gyromancy/recipe/earth_ink.json) |
| 风墨 | `gyromancy:wind_ink` | `B7E8A0` | [wind_ink.json](../../../src/main/resources/data/gyromancy/recipe/wind_ink.json) |
| 光墨 | `gyromancy:light_ink` | `FFE9A0` | [light_ink.json](../../../src/main/resources/data/gyromancy/recipe/light_ink.json)（荧石粉或向日葵粉二选一） |
| 水魔墨 | `gyromancy:water_mana_ink` | `2F6FA8` | [water_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/water_mana_ink.json) |
| 火魔墨 | `gyromancy:fire_mana_ink` | `C43A2A` | [fire_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/fire_mana_ink.json) |
| 土魔墨 | `gyromancy:earth_mana_ink` | `8A6238` | [earth_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/earth_mana_ink.json) |
| 风魔墨 | `gyromancy:wind_mana_ink` | `5F9E58` | [wind_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/wind_mana_ink.json) |
| 光魔墨 | `gyromancy:light_mana_ink` | `D9B84A` | [light_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/light_mana_ink.json) |
| 暗魔墨 | `gyromancy:dark_mana_ink` | `5B3FA8` | [dark_mana_ink.json](../../../src/main/resources/data/gyromancy/recipe/dark_mana_ink.json) |
| 创造模式墨水 | `gyromancy:creative_ink` | — | 无配方（创造模式物品，无限墨水） |
