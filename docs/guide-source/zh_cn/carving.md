# 雕刻（副本）

雕刻把符文刻在可雕刻物品上，使该物品成为合成配方的原料。目前唯一的可雕刻物品是铜环（`gyromancy:copper_ring`，合成配方见 [copper_ring.json](../../../src/main/resources/data/gyromancy/recipe/copper_ring.json)）。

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

印章与法杖的完整合成位置与其余非雕刻材料见上表链接的 JSON 与《材料与墨水》第二节。
