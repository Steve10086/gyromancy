# 游戏内指南副本

本目录保存游戏内指南（法阵学手册）的中文副本。副本是与具体代码实现解耦的事实清单，作为重构正式引导文本（refine 版本）的唯一事实对照，记录玩家可见的规则，以及玩家不可直接看到的内部数值与公式。

## 结构

| 位置 | 内容 |
| --- | --- |
| `docs/guide-source/zh_cn/` | 中文副本（唯一维护版本） |

## 副本的编写规则

1. 不写 Java 类名、方法名、代码常量名或代码片段；**必须保留物品、方块、实体、符文、术式等注册 ID**（以减轻与语言文件同步的压力）。
2. 常规合成配方、战利品表、世界生成与材质等静态数据，使用相对路径超链接指向对应的 JSON 文件；仅对 JSON 无法完整表达的动态或特殊规则（如墨水瓶动态叠加与替换、研钵耐久消耗、画布复制与升级、雕刻结构匹配等）补充文字说明。
3. 只写可以由游戏内行为、数值或公式推导出的事实；每条事实必须来自代码、数据文件或界面文本的核对结果。
4. 同一事实尽量只在一处权威定义，其他副本通过引用指向，避免多处维护产生漂移。

## 文件

| 主题 | 文件 |
| --- | --- |
| 核心流程与进度路线（从零开始到高阶法阵） | `zh_cn/progression.md` |
| 银树、材料、研磨、粉碎、墨水 | `zh_cn/materials_and_inks.md` |
| 元素与魔力（存储、平衡、扩散、施放需求） | `zh_cn/elements_and_mana.md` |
| 符文目录（角色、中心与参数符文、秘文、外环） | `zh_cn/runes.md` |
| 法阵结构（外环、层、序号外环、编译、破坏） | `zh_cn/arrays_structure.md` |
| 投射物：火球（体积、增长、合并、巨型火球、结晶、修饰、熔炼） | `zh_cn/projectiles_fireball.md` |
| 投射物：水球（酿造、携带物品、水流冲击） | `zh_cn/projectiles_water.md` |
| 投射物：魔力弹 | `zh_cn/projectiles_mana.md` |
| 投射物：龙卷 | `zh_cn/projectiles_tornado.md` |
| 投射物：照明 | `zh_cn/projectiles_illumination.md` |
| 光剑 | `zh_cn/effects_light_sword.md` |
| 风场 | `zh_cn/effects_wind_field.md` |
| 聚合术（土元素场与聚合配方） | `zh_cn/effects_aggregation_field.md` |
| 其他效果（粉碎术、丢弃触发、旋转） | `zh_cn/effects_other.md` |
| 修饰：放置发射 | `zh_cn/modifier_placement.md` |
| 修饰：投影 | `zh_cn/modifier_projection.md` |
| 修饰：循环 | `zh_cn/modifier_loop.md` |
| 修饰：动量 | `zh_cn/modifier_momentum.md` |
| 修饰：向量 | `zh_cn/modifier_vectors.md` |
| 修饰：无线 | `zh_cn/modifier_wireless.md` |
| 修饰：形状 | `zh_cn/modifier_shape.md` |
| 修饰：散布 | `zh_cn/modifier_spacing.md` |
| 修饰：接触 | `zh_cn/modifier_engaging.md` |
| 元素结晶 | `zh_cn/crystals.md` |
| 雕刻（铜环、雕刻台、雕刻配方） | `zh_cn/carving.md` |
| 工具（笔、圆规、印章、法杖、画布、绘画视角、配置器、眼镜） | `zh_cn/tools.md` |
| 故障排查（编译与运行提示） | `zh_cn/troubleshooting.md` |
