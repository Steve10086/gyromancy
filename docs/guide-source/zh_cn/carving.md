# 雕刻（副本）

雕刻把符文刻在可雕刻物品上，使该物品成为合成配方的原料或直接附带附魔。当前支持在符文雕刻台上进行 64 × 64 雕刻的物品包括：**铜环**（`gyromancy:copper_ring`，合成配方见 [copper_ring.json](../../../src/main/resources/data/gyromancy/recipe/copper_ring.json)）、**纸**（`minecraft:paper`）、**皮革靴子**（`minecraft:leather_boots`）、**铁镐**（`minecraft:iron_pickaxe`）、**铁剑**（`minecraft:iron_sword`）以及**铁盔甲四件套**（`minecraft:iron_helmet` / `iron_chestplate` / `iron_leggings` / `iron_boots`）。

## 一、铜环

- 铜环（`gyromancy:copper_ring`）的雕刻画布为 64 × 64 像素。
- 只有圆环形区域可以雕刻：外半径 31 像素，内半径 14 像素，圆环以外的像素不可用。
- 雕刻在铜环上的符文，构成该铜环的结构。

## 二、雕刻台

- 符文雕刻台（`gyromancy:rune_carving_table`，合成配方见 [rune_carving_table.json](../../../src/main/resources/data/gyromancy/recipe/rune_carving_table.json)）内有一个输入槽，用于放入可雕刻物品。
- 槽中放入可雕刻物品后，打开雕刻界面，界面的操作方式与画布编辑界面相同（见《工具》第六节）。
- 提交雕刻后，结果直接写入槽中的物品。
- 注：符文雕刻台当前版本缺少方块战利品表，破坏时不会掉落物品。

## 三、雕刻配方（特殊匹配规则）

雕刻配方 JSON 除常规物品格位外，还要求输入铜环的雕刻结构与配方一致：

- **符文**：配方列出的符文，必须在物品的结构中全部出现。
- **外环层级**：配方的外环层级，必须与物品中的外环结构一一对应。每一层外环的符文和子外环，都要与配方一致。
- 结构不匹配的物品不能用于该配方。

## 四、用到雕刻的配方

| 产物 | 注册 ID | 雕刻铜环要求 | 完整配方 JSON |
| --- | --- | --- | --- |
| 奥术印章 | `gyromancy:stamp` | 1 个铜环：外环中含 `gyromancy:split`（裂）、`gyromancy:earth`（土）、`gyromancy:fix`（固）× 2。 | [stamp.json](../../../src/main/resources/data/gyromancy/recipe/stamp.json) |
| 法杖 | `gyromancy:wand` | 共 4 个铜环（两种各 2 个）：第一种外环含 `gyromancy:split`（裂）、`gyromancy:star`（光）、`gyromancy:arrow`（前）× 2、`gyromancy:cross`（叉）；第二种外环含 `gyromancy:drain`（旋）、`gyromancy:mana`（魔力）、`gyromancy:arrow_up`（上）、`gyromancy:cross`（叉）。 | [wand.json](../../../src/main/resources/data/gyromancy/recipe/wand.json) |
| 魔晶法杖 | `gyromancy:mana_wand` | 与法杖相同的雕刻铜环要求（玻璃板换为魔力结晶，木棍换为银树树枝）。 | [mana_wand.json](../../../src/main/resources/data/gyromancy/recipe/mana_wand.json) |
| 元素共鸣眼镜 | `gyromancy:element_resonance_glasses` | 1 个铜环：`{外环{魔力, 魔, 旋, 外环{风, 水, 火, 土}}}`。 | [element_resonance_glasses.json](../../../src/main/resources/data/gyromancy/recipe/element_resonance_glasses.json) |
| 橡皮 | `gyromancy:eraser` | 1 张雕刻纸：`{外环{魔, 水, 反}}`。 | [eraser.json](../../../src/main/resources/data/gyromancy/recipe/eraser.json) |
| 风晶跃迁靴 | `gyromancy:wind_boots` | 雕刻皮革靴子：`{外环{风, 上}}`。 | [wind_boots.json](../../../src/main/resources/data/gyromancy/recipe/wind_boots.json) |
| 土晶矿镐 | `gyromancy:earth_pickaxe` | 雕刻铁镐：`{外环{土, 裂}}`。 | [earth_pickaxe.json](../../../src/main/resources/data/gyromancy/recipe/earth_pickaxe.json) |
| 水晶战剑 | `gyromancy:water_sword` | 雕刻铁剑：`{外环{水, 魔}}`。 | [water_sword.json](../../../src/main/resources/data/gyromancy/recipe/water_sword.json) |

## 五、自动附魔：抑魔（`gyromancy:mana_suppression`）

- 对任意铁盔甲四件套雕刻 `{外环{魔, 禁}}`（`gyromancy:engaging`、`gyromancy:eliminate`）并在雕刻台完成编译后，自动附加 **抑魔 I**（见 [mana_suppression.json](../../../src/main/resources/data/gyromancy/enchantment/mana_suppression.json)）。
- 每穿戴一件带抑魔的护甲，受到的魔法伤害减少 **20%**（全套上限 **80%**），并免疫**魔力化（`gyromancy:manaification`）**。

印章与法杖的完整合成位置与其余非雕刻材料见上表链接的 JSON 与《材料与墨水》第二节。
