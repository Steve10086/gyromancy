# 符文目录（副本）

本篇列出全部内置符文及其注册 ID。每个符文的功能只写已注册法术与修饰中实际使用它的方式。

## 一、符文的角色

| 角色 | 说明 |
| --- | --- |
| 外环 | 包围整个法阵的边界圆。外环有普通外环，以及带序号的外环一、二、三。序号外环用于在嵌套结构中指定参数位置。 |
| 中心符文 | 决定法阵功能的核心符文。一个法阵的中心符文决定它是哪一种法术。 |
| 参数符文 | 修改法术参数的符文，可与中心符文同时出现。 |

## 二、中心符文

| 符文 | 注册 ID | 是否允许旋转 | 绘制颜色（RGB） | 使用它的法术 |
| --- | --- | --- | --- | --- |
| 火 | `gyromancy:fire` | 否 | `FF8888` | 火球（`gyromancy:fireball`） |
| 水 | `gyromancy:water` | 否 | `8888FF` | 水球（`gyromancy:water_projectile`） |
| 风 | `gyromancy:wind` | 是 | `88FFFF` | 龙卷（`gyromancy:tornado_projectile`）、风场（`gyromancy:wind_field`） |
| 土 | `gyromancy:earth` | 否 | `8B4513` | 粉碎（`gyromancy:crush`，需同时带反符文）、聚合术（`gyromancy:aggregation_field`，需同时带旋符文与唯一形状子结构） |
| 魔力 | `gyromancy:mana` | 否 | `9D7AA7` | 魔力弹（`gyromancy:mana_projectile`） |
| 光（星） | `gyromancy:star` | 是 | `FFFF88` | 照明（`gyromancy:illumination`）、光剑（`gyromancy:light_sword`，需同时带动量符文）、投影（`gyromancy:projection`，需同时带裂符文） |
| 空间 | `gyromancy:space` | 否 | `7AA7FF` | 无线（`gyromancy:wireless`）、重力向量（`gyromancy:vector_gravity`） |
| 暗 | `gyromancy:dark` | 否 | `121116` | 无已注册法术使用 |

补充：
- 暗符文（`gyromancy:dark`）尚未被任何已注册的全局法术使用，因此在游戏中不触发任何效果。

## 三、参数符文

以下参数符文均不允许旋转，绘制颜色均为 `FFFFFF`。

| 符文 | 注册 ID | 作用 |
| --- | --- | --- |
| 前（箭头） | `gyromancy:arrow` | 提供方向与速度，见《投射物：火球》与《修饰：向量》 |
| 上（箭头向上） | `gyromancy:arrow_up` | 提供沿法阵法线方向的速度或位移 |
| 反 | `gyromancy:revert` | 反转；用于龙卷、风场、粉碎、旋转、接触、散布与向量。魔力弹不接受该符文，编译时拒绝 |
| 固 | `gyromancy:fix` | 固定；火球、水球、照明的修饰；形状与散布的中心符文 |
| 裂 | `gyromancy:split` | 分裂；投影、放置发射、形状、风场的核心/参数符文 |
| 魔 | `gyromancy:engaging` | 接触；火球、水球、龙卷、照明的转化修饰；接触修饰与法阵法线/速率向量 |
| 旋 | `gyromancy:drain` | 旋转；聚合术的必需符文；旋转效果、动量与定角旋转向量的参数 |
| 曲 | `gyromancy:curl` | 弯曲；速率向量与定角旋转向量的参数 |
| 轮 | `gyromancy:loop` | 循环；循环修饰、放置发射、动量与旋转向量的参数 |
| 动量 | `gyromancy:motion` | 动量；动量修饰与光剑的必需符文 |
| 叉 | `gyromancy:cross` | 丢弃触发（`gyromancy:on_discard`） |
| 禁 | `gyromancy:eliminate` | 位置减（`gyromancy:position_subtract`）中心符文；铁盔甲抑魔附魔雕刻必需符文 |

## 四、秘文

秘文是数字符文，共 13 种，注册 ID 为 `gyromancy:secret_text_1` 至 `gyromancy:secret_text_13`，依次对应：壹、貳、參、肆、伍、陸、柒、捌、玖、拾、拾壹、拾貳、拾參。

已注册法术与修饰中使用秘文的位置：
- 投影（`gyromancy:projection`）：按位掩码决定投影尺寸。
- 形状（`gyromancy:field_shape`）：按位掩码决定长、宽、高。
- 散布（`gyromancy:spacing`）：秘文序号之和决定数量。
- 无线（`gyromancy:wireless`）：秘文集合作为无线键，至少需要一个。
- 向量：按位掩码决定缩放比例。

## 五、外环

- 普通外环（`gyromancy:circle_outer`）包围整个法阵或子结构。
- 序号外环一、二、三（`gyromancy:outer_circle_1`、`gyromancy:outer_circle_2`、`gyromancy:outer_circle_3`）用于在嵌套结构中指定参数位置，序号从一开始。
