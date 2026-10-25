# 当前 Op 规范化 Guide

状态：**待实施的工程对照与迁移指南**  
依据：[Op Protocol 1.0（已冻结）](op_matching_protocol.md)  
状态核对日期：2026-10-24  
源码基点：`b378e57`，并包含核对时工作区已有的未提交修改。

本文件记录当前实现事实、协议缺口、具体 Op 合同的目标映射、实施顺序与验证要求。实现推进时更新本文件的状态，不因工程历史调整冻结协议。以下“已有”只表示存在相应基础，不表示整体已经符合 Protocol 1.0；“目标”与“建议”均不表示已经实现。

## 1. 状态总览

| 范围 | 状态 | 工程结论 |
| --- | --- | --- |
| 内置入口与分域注册 | 已有基础 | 16 个全局入口、8 个 Vector Definition、2 个 Position Definition，另有独立 payload codec 表 |
| 必需输入与 extra 粗筛 | 已有基础 | 支持 direct 输入匹配与 extra 白名单；尚缺协议级合同校验与参数用途校验 |
| 最长完整候选 | 部分成立 | 选择最长完整候选；最高分同分仍取首项 |
| 参数合同与统一 binder | 未实现 | 没有稳定参数表、完整参数形式及通用绑定结果 |
| 空环省略 | 局部特例 | Spacing 有至少两层圆的 Vector 分流；不是精确参数寻址 |
| Projection 角色分类 | 有缺口 | 试编译 raw 为 Position，失败再当 source，source 取首个 |
| 整树物化与失败传播 | 已有基础 | 存在递归 materialize 和失败记录；新生成局部产物、来源替换与派生引用需逐类核对 |
| 规范化测试 | 尚未齐备 | 历史 focused baseline 为 82/83；新协议与新糖尚无实现证明 |

## 2. 当前 Op 盘点

### 2.1 全局匹配域：16 个注册入口

以下为源码声明的内置入口，不包含运行中临时注入的扩展。表格来自注解与 Definition。`C` 表示任意已编译 child（`op(CompiledOp.class)`）；它只是当前的宽白名单，不代表这些 child 均有实际效果。

| Op / Definition 持有者 | `match()` | 当前 `accepted()` | 局部处理 / 额外约束 |
| --- | --- | --- | --- |
| `FireProjectileOp` | `fire` | `arrow, engaging, fix, C` | 拒绝 direct `ShapeOp`；child 递归物化；无局部输入 compiler |
| `WaterProjectileOp` | `water` | `arrow, engaging, fix, C` | 同上 |
| `ManaProjectileOp` | `mana` | `arrow, revert, C` | `create()` 实际拒绝 `revert`；无局部输入 compiler |
| `TornadoProjectileOp` | `wind` | `engaging, revert, C` | 不接收 direct arrow；拒绝 direct `ShapeOp` |
| `IlluminationOp` | `star` | `arrow, engaging, fix, C` | 拒绝 direct `ShapeOp` |
| `CrushSpellOp` | `earth + revert` | `arrow, arrow_up, C` | 消费 emission / payload 贡献；无局部输入 compiler |
| `LightSwordSpellOp` | `star + motion` | 空 | 严格只允许这两个 direct 输入 |
| `WindFieldOp` | `wind + split` | `arrow, revert, ShapeOp, C` | 至少一个有效方向 arrow；拒绝 direct `MomentumOp`；多个 Shape 到 runtime 才拒绝 |
| `MomentumDefinitions → MomentumOp` | `motion` | `arrow, arrow_up, loop, drain, MomentumOp, 已编译外圆, raw 外圆` | 第二阶段使用 `VectorCompiler`；嵌套 Momentum 表示加速度来源 |
| `PlacementEmitOp` | `split` | `arrow, arrow_up, loop, PositionOp, raw 外圆` | Definition 内已调用 `PositionCompiler`；替换输入为 PositionOp |
| `ProjectionOp` | `star + split` | `arrow, arrow_up, secretText, PositionOp, 已编译外圆, raw 外圆` | 构造及重建时试编译 raw 为 Position；不成功的外圆成为源候选，取首个 |
| `LoopOp` | `loop` | `PersistentOp` | 必须恰好一个 direct persistent child；局部阶段再次检查 |
| `OnDiscardOp` | `cross` | `EntityEffectOp` | 编译期保存 direct child，生成 discard payload；无局部输入 compiler |
| `RotationOp` | `drain` | `revert` | 无局部输入 compiler |
| `ShapeOp` | `fix` | `split, 任意 raw group` | 自己解析 shape 参数；第二阶段物化 shape，不使用 Vector / PositionCompiler |
| `WirelessOp` | `space + secretText` | `secretText, 已编译外圆, raw 外圆` | 最多一个 direct 源圆；`DynamicStructure` 静态解析，保留无线依赖 |

注册实际是扫描 `compile.operator` 包下的注解持有类；持有类不必自己实现 `CompiledOp`，`MomentumDefinitions` 就是现有例子。`Gyromancy` 入口还手动重复注入 Crush / LightSword 的同一 Definition 实例，这是幂等兜底。

### 2.2 Vector 匹配域：8 个 Definition，6 类产物

这些 Definition 由 `VectorOpDefinitions.definitions()` 显式列出，**没有加入全局自动注册集合**。

| Definition / 产物 | `match()` | 当前额外输入与处理 |
| --- | --- | --- |
| DIRECTION → `StaticVectorOp` | `arrow` | 其他 arrow / arrow_up、curl、revert、secretText、嵌套圆；合成向量 |
| VELOCITY → `StaticVectorOp` | `arrow_up` | 与 DIRECTION 相同的白名单；合成向量 |
| RAW_GROUP → `StaticVectorOp` | 一个任意 raw group | 其他 raw、已编译外圆、curl、revert、secretText；递归合成 |
| `RotationVectorOp` | `loop` | arrow / arrow_up、revert、secretText、嵌套圆；递归 Vector 域 |
| `StaticRotationVectorOp` | `drain` | 同上，另允许 curl；递归 Vector 域 |
| `ArrayNormalVectorOp` | `engaging` | 仅 revert、secretText |
| `SpeedOp` | `engaging + curl` | 仅 revert、secretText |
| `GravityVectorOp` | `space` | 仅 revert、secretText |

`VectorCompiler.MAX_DEPTH = 1` 表示一次 GroupCompiler 调用保留下一层 raw；具体 vector Definition 再显式递归。它不等于整个向量结构最多一层。

**现有真实同分冲突**：同一 Vector group 包含 `arrow + arrow_up` 时，DIRECTION 与 VELOCITY 都完整匹配，分数均为 1。当前按列表顺序选 DIRECTION。两者 factory 都会合成全部 direct arrows，但 Definition / Op id 仍然不同，不能据此认为没有匹配歧义。

### 2.3 Position 匹配域：2 个 Definition

这些 Definition 由 `PositionOpDefinitions.definitions()` 显式列出。

| Op | `match()` | 当前额外输入与处理 |
| --- | --- | --- |
| `SpacingOp` | `fix + secretText` | secretText、revert、ShapeOp、MomentumOp、raw；数量为 secretText 序号之和；最多一个 Shape 和一个 Vector。双层外圆剥去一层后交给 VectorCompiler，其余 source group 按 Shape 语法解析 |
| `EngagingOp` | `engaging` | PositionOp、raw、revert；至少一个嵌套 Position；Definition 内递归 PositionCompiler |

`PositionCompiler` 同样单次只解析一层，再由 owner Definition 继续递归。`SpacingOp` 的 Shape / Vector 分流已经依赖结构判据，不能简单归为“两个 compiler 都试一下”。目标是将其双层圆纳入统一的参数语法糖，省略纯 Vector 输入转换接口；参数映射见第 4 节。普通 Momentum 的完整运行行为不能自动省略。

### 2.4 不参与上述匹配的 payload 与基类

- `ElementOp` 虽然有 `DEFINITION`，**当前没有 `@RegisteredOp`，也没有被全局注册**；只在直接调用 Definition 或默认 payload 组装中使用。不能把 `engaging` 写成当前全局 ElementOp 的入口。
- 纯 payload：`BrewingOp`、`CarryItemsOp`、`CrushOp`、`ElementConversionOp`、`ElementVolumeOp`、`ExplosionOp`、`FollowingOp`、`SmeltOp`、`SummonLightSwordOp`、`TornadoAttractionOp`、`TornadoImpactOp`、`WaterBurstOp`、`WindFieldPushOp`、六个 `*CrystalOp`、`RemoveOnHitOp`，以及 `OnDiscardPayload`、`PlacementDirectionPayload`。它们不因类名含 Op 就参与 group 匹配。
- `EntityPayloadCodecs` 是另一套 codec 注册表；`RemoveOnHitOp` 的旧 id 当前映射至 `OnDiscardPayload.CODEC`，属于序列化兼容。
- 基类 / capability：`CompiledOp`、`PersistentOp`、`EntityEffectOp`、`ProjectileEntityOp`、`FieldOp`、`EmitOp`、`OnEntityTickOp`、`TriggerOp`、`CrystalGenOp`、`VectorOp`、`PositionOp`；以及 emission / payload contribution 接口。它们本身不是一个匹配入口。

## 3. 通用编译基础设施缺口

优先级 P0 表示需要先完成的协议基础或可能导致错误解释的阻断项；P1 表示消费边界、定型完整性与回归收敛项。这里的编号用于跟踪实施，不是冻结协议条款。

| 编号 | 优先级 | 当前状态 / 证据 | 对应协议 | 下一步 |
| --- | --- | --- | --- | --- |
| G01 | P0 | GroupCompiler 的 bestMatch 仅在分数更高时替换，同分保留第一项 | M4 | 收集最高分候选，同分返回明确歧义；修复内置同分入口后启用 |
| G02 | P0 | discovery 后注册的定义被插到队首，明确用来覆盖同分 | R1 | 移除隐式覆盖；扩展使用互斥语法或独立定义集合，调整依赖该行为的测试 |
| G03 | P0 | 没有参数 schema、完整参数形式和统一绑定结果 | C1、B1—B3、S6 | 建立稳定参数合同和纯 binder；保留 role、原输入、payload、壳、来源及诊断 |
| G04 | P0 | moreThanNLayer 只验证至少 n 层，无法精确区分参数 2 / 3 | S1—S4 | 复用结构检查，增加最大纯空环前缀的精确解码；未知 index 拒绝 |
| G05 | P0 | 原始 source 可以自带空环，尚无统一的显式角色入口 | S4 | 先定案并实现完整参数形式；保证任意源结构保真，避免匿名糖误剥真实结构 |
| G06 | P0 | GroupCompiler 先递归编译 child；后续 normalizer 可能替换动态结构 | L1、B3 | 参数区域先保留地址和原始 source；普通可执行 child 与被动数据 / 局部参数使用明确的解析路径 |
| G07 | P1 | rune matcher 使用 path，忽略 namespace | C2 | 使用完整符号 id；字符串简写固定 namespace，增加异 namespace 同名反例 |
| G08 | P1 | match 采用逐项贪心，注册未校验 required matcher 的交叠 | M2、R1 | 校验合法合同内不同 required matcher 互斥；重复 matcher 只表示语义对称数量 |
| G09 | P1 | 部分 Op 在 Definition 中局部编译，部分在 localCompile 中编译 | L1—L2 | 静态阶段只锁定合同、角色与可静态校验项；局部域编译统一在物化阶段执行 |
| G10 | P1 | 任意嵌套 NoCandidate / Failure 可以保留为 RawGroup | L3、E1 | 记录解释域和参数归属；区分其他不适用域诊断、被动数据与已选解释的终局失败 |
| G11 | P1 | 多个 root 允许 CompiledOp 粗类型，但无用途 child 可能被忽略 | C3、M3 | factory / 参数合同验证实际能力与用途；未知 child 拒绝 |
| G12 | P1 | 部分单值约束晚到 runtime，或只取首个 | C3、B2 | 编译阶段验证数量，最终结构不得携带已知重复单值 |
| G13 | P1 | LocalCompiler 不自动再次遍历 localCompile 返回的新根 | L2、L4 | owner 完成新增产物的物化；重建缓存引用并验证最终执行边 |
| G14 | P1 | 编译树、来源数据、合成向量可能同时保留相似结构 | L4 | 明确执行边与来源证据，排除旧 / 新解释同时执行及重复成本 |
| G15 | P1 | runtime 实例隔离尚未作为统一合同验证 | L4—L5 | 对有状态 payload、Loop 和位置实例检查模板复用；未核对前不判定存在缺陷 |
| G16 | P1 | Definition 可被直接调用，绕过 matcher 与白名单 | M2—M3、R2 | 统一带校验的调用入口，或保证内部手动调用做等价校验 |

### 3.1 建议的工程接入点

可在 `array.compile` 增加 `GroupArgumentBinder`；此名称是工程建议，不属于冻结协议要求。建议复用 `GroupStructureMatcher` 的基础树结构检查，避免各 Op 重复实现剥环。

建议的工程数据轮廓：

```text
ParameterSpec(index, name, kind, domain, outputType, cardinality, adapter)
ArgumentSchema(parameters, ringAddressing, explicitForms)

BoundArgument(parameter, originalInput, sourceGroup, payloadGroup,
              shellGlyphs, normalizationRule)

bind(directInputs, schema) → CompileResult<ArgumentBindings>
```

这些类型与方法尚未实现。binder 不运行 VectorCompiler / PositionCompiler，也不认识 Momentum / Projection 的具体行为。局部 compiler 的调用放在 owner 的物化逻辑中。

当前 `OpInput.Op` 可带 sourceGroup；`OpInput.RawGroup` 带原始 group 和 failures。接入时需要决定绑定结果存在哪里，保证早先的全局候选不抢占匿名糖的角色，也不会在重解释前被错误物化。

当前 `OpInputMatcher.op(...)` 接受的是 `Class<? extends CompiledOp>`；并非所有 capability 接口都继承 CompiledOp。不得直接假设 `op(Capability.class)` 可编译。可以先在 factory 收窄；是否增加 capability matcher 是工程选择。

## 4. 具体 Op 的目标合同与缺口

### 4.1 SpacingOp

目标结构参数合同：

| index | role | 数量 | 解释 | 匿名形式 |
| --- | --- | --- | --- | --- |
| 1 | shape | 0..1 | Shape 语法 / typed ShapeOp | payload 自身的圆 |
| 2 | vector | 0..1 | VectorCompiler，经已声明的纯输入转换 | payload 外加一层空环 |

这里的编号只针对参与寻址的结构参数；数量 secretText、revert 等 direct rune 保持独立参数合同，不占用上述结构序号。

当前基础：

- 双层圆剥一层后交给 VectorCompiler，语义方向与参数 2 的省略一致。
- create 已检查最多一个 Shape、最多一个 Vector。
- 第二阶段会重建 shape / vector 派生引用。

待规范化：

1. 用 G03 / G04 的统一绑定替代按“至少两层”分支。
2. 明确可省略的是 Momentum 的纯 Vector 输入转换接口；普通 Momentum 的加速度、应用阶段和其他行为不自动消失。
3. 当前 accepted 含 MomentumOp，create 又可能通过 sourceGroup 重新解释；需要明确完整接口的适用结构，移除没有真实用途的入口。
4. raw Shape 路径手工构造输入并直接调用 Shape Definition，需补齐等价的合同校验。
5. 保持 payload 自己的 boundary 作为 Vector 几何参考；外层语法壳只参与真实 glyph 的绑定与统计。
6. 三层及更深纯空环此前可能也进入 Vector 分支；新规则下是精确参数地址。上线前识别兼容影响，提供显式完整写法或迁移方式，不能静默改变含义。

### 4.2 ProjectionOp

目标结构参数合同：

| index | role | 数量 | 解释 | 匿名形式 |
| --- | --- | --- | --- | --- |
| 1 | source | 1..1 | 被动原始源数据 | payload 自身的圆 |
| 2 | placement | 0..N | Position 域，结果提供 emission 位置 | payload 外加一层空环 |

完整形式的具体可绘制接口尚待定案，是启用该糖前的 P0 事项。source 自带任意前导空环时，必须能通过完整形式原样保留。

当前缺口与目标：

- `positionOpsOf` 会试编译 raw Position；失败后仍作为 source 候选。改成先按 index / 显式角色绑定。
- `resolveParts` 对多个 source 取首个。改为严格 1..1；不能取遍历中的第一个。
- 当前位置分类保留元数据但不替换所有 raw，emissions 主要消费 EmitOp。规范展开必须使 placement 产生实际发射位置，不能只“识别出位置”。
- source 内容即使能编译为 Position，也必须保持 source；placement 失败不能回退 source。
- 已有 typed PlacementEmitOp、direct arrow / arrow_up、secretText 的用途和组合顺序需要写入完整参数合同。糖不得无意移除实际的 emission 行为。
- source 作为数据不能被提前当作可执行 child 物化；新生成投影法阵再开始它自己的编译管线。
- 多个 placement 使用同一个 index；与 source 的 raw 输入排列交换后，角色不应变化。

### 4.3 MomentumOp 与 Vector 域

Momentum：

- 保留 `motion` 的全局入口。velocity 使用 Vector 域；嵌套 typed Momentum 的加速度用途必须显式确定。
- 当前 resolver 对有 sourceGroup 的 Op 先试 Vector，再判断 Momentum。改为按绑定角色选择解释，不以试编译成功抢占用途。
- 保留第二阶段向量解析、child 失败传播和最终 Vector 执行边。
- 声明 direct arrow / arrow_up、loop、drain 的数量、合成与应用语义；它们不是自动可省略的纯接口。
- 物化后的 velocity / acceleration 字段和最终树应指向一致的产物。

Vector Definition 集合：

- DIRECTION 与 VELOCITY 在 `arrow + arrow_up` 时同分。启用 G01 前，先合并为一个规范静态向量入口，或采用明确、无最高分歧义的统一候选方案。
- 若采用“至少一个 arrow / arrow_up”的统一入口，需要补充对应 matcher 或等价声明；不能靠列表优先级继续兜底。
- 不能为了消除同分就禁止历史合法的多箭头组合。
- 检查 raw authored 结构与 composedVectors 的保留方式：前者可以作为来源，后者必须成为唯一执行解释；新增 child 的物化不能停留在 identity 默认返回。

### 4.4 PlacementEmitOp 与 EngagingOp

- 当前都在 Definition.compile 中调用 PositionCompiler；改为先保存参数绑定，再在所属物化阶段解释。
- 它们当前只有一种位置结构输入用途时，不要求增加无功能空环。参数 schema 必须固定哪些区域启用糖。
- Placement 的多位置输入、direct arrows 与 loop 的实际行为需继续保留。
- Engaging 至少一个嵌套 Position 的约束保持；完整 inner chain 和序列化实例的引用需要验证。
- 同一来源的旧全局候选与新 Position 产物不能同时保留为可执行 child。

### 4.5 ShapeOp 与 WirelessOp

Shape：

- 参数层本身就是数据结构，默认不启用通用空环寻址，避免把既有尺寸层误当参数地址。
- 保留矩形 / 圆形选择语法，第二阶段产出物化 shape。
- malformed 参数应在形成最终结构前拒绝；runtime fallback 不能成为重新解释 raw 的常规路径。

Wireless：

- 保留唯一可选 direct source 与 key 合同，保留依赖、循环及失效路径。
- source 无重叠用途时不必增加空环；完整原始数据仍必须保真。
- 普通可执行动态 child 与已经被参数区域接管的源数据要区别处理，不能提前抹掉 owner 的地址壳。
- 保留“尚无外部源”的可重试依赖状态与普通非法输入的区分。

### 4.6 其余全局入口与 payload

| Op / 类别 | 已有基础 | 下一步 |
| --- | --- | --- |
| FireProjectileOp / WaterProjectileOp / IlluminationOp / TornadoProjectileOp | root、direct 参数与部分非法 child 校验 | 收窄宽 child 用途，写明参数数量和组合，验证物化后引用；保持业务专属禁配 |
| ManaProjectileOp | factory 给 revert 专用拒绝诊断 | 在合同中明确该禁止组合，避免把 accepted 粗筛误写成最终允许语义；保留有价值诊断 |
| CrushSpellOp | 双 rune 入口、emission / payload 消费 | 明确额外 child 的支持能力和数量，不因粗筛 CompiledOp 而忽略无用途 child |
| LightSwordSpellOp | 严格两个 direct 输入 | 保持无 extra 的合同，验证发现 / 手动幂等注册不会影响匹配优先级 |
| WindFieldOp | 方向校验、拒绝 direct Momentum | 多 Shape 提前到编译阶段拒绝，明确支持的贡献能力 |
| LoopOp | 恰好一个 persistent child，第二阶段再次检查 | 将基数写入合同；核对有状态 payload / runtime 的实例隔离 |
| OnDiscardOp | 保存 direct EntityEffect child、生成 payload | 明确允许的数量及触发顺序，检查 child 重建与序列化 |
| RotationOp | drain / revert 的专用解释 | 明确参数重复策略，保持其全局入口与 Vector 域同名符号的隔离 |
| ElementOp | 有 Definition，无全局注册；存在 payload 用途 | 记录为未注册状态；不为了“统一”自动增加入口。若将来启用，按协议独立设计注册 |
| 纯 payload 与 codec | codec 表独立；含旧 id 的兼容映射 | 保持独立接入职责，验证 round-trip，不因名称带 Op 就加入 group 匹配 |

### 4.7 当前业务组合约束

以下是工程业务规则，不属于通用 Protocol 的内置特例：

- stationary Field 不接受 direct Momentum。
- ProjectileEntityOp 家族不接受 direct Shape。
- WindField 要求有效 arrow 方向。
- Tornado 不接受 direct arrow。
- Mana 的 revert 组合被 factory 拒绝。
- Loop 要求恰好一个 persistent child。
- LightSword 只允许 star + motion，无 extra。

参数糖的引入不能绕过这些功能约束。业务规则若调整，在此处及对应 Op 合同中记录，不往冻结协议加入具体 Op 名称。

## 5. 实施顺序与阶段验收

| 阶段 | 工作 | 进入下一阶段前的验证 |
| --- | --- | --- |
| A：建立基线与合同 | 导出实际定义集合，为各 Op 补参数 / extra / 数量合同；整理旧数据与现有测试 | 区分已存在行为、协议目标与业务禁配；完整参数形式及角色语法定案 |
| B：参数基础设施 | G03—G06：schema、纯 binder、精确空环与来源保真；接入静态阶段的角色保留 | 参数 1 / 2 / 3 精确，未知编号拒绝；完整形式可保留前导空环；不调用 compiler |
| C：候选选择与注册 | 先处理 Vector 同分入口，再启用 G01 / G02 / G07 / G08 | 合法多箭头保留；同分明确失败；打乱注册顺序不改变结果 |
| D：迁移结构省略 | Spacing 先验证双层圆，再迁移 Projection source / placement 和完整 source 接口 | 糖与完整形式语义一致；raw 角色固定；失败不换角色；旧图案兼容策略明确 |
| E：物化与消费边界 | Momentum、Placement、Engaging、Shape、Wireless；G09—G15 | child 替换与失败传播、最终树和派生字段一致、被动源不执行、实例状态隔离 |
| F：其余 Op 与维护 | 收窄 root extra、提前基数检查、codec / lifecycle 回归、同步 operator.md | 每个已迁移 Op 的合同与代码一致；更新本 guide 状态，记录剩余缺口 |

普通新增 Op 在基础设施完成后，只增加自身合同、实现、正确 scope 注册与必要验证。不得为每个新 Op 重复修改通用匹配器或 dispatcher。

## 6. 验证清单

### 6.1 新增的协议验证

以下尚未作为实现完成项：

- 纯 binder 的参数 1 / 2 / 3、未知 index、重复单值、重复多值和可选参数缺省。
- 同类型不同角色，以及同 owner 两个已消歧的 compiler 参数。
- 没有 source 的 typed 输入是否足以唯一绑定；显式形式与匿名糖入口是否互斥。
- 壳内 rune / sibling 不被静默丢弃；非糖区域不自动剥层。
- 原始 source 含任意前导空环时完整保真；其内容恰好能编译也不改变角色。
- 已选域失败不改试其他域、不改当 source，不退回次优 Definition。
- 完整转换接口与语法糖的结果、几何参考、功能、Op 成本和真实 glyph 统计一致。
- 静态 / 动态结构解析不丢参数壳、来源和依赖；循环仍被拒绝。
- 最终树不同时执行旧来源解释和局部产物；新 child 与 owner 缓存字段一致。
- 注册顺序、direct input 排列变化不影响参数角色与匹配结果。
- 有状态实例不共享，payload codec 与生命周期仍按各自合同工作。

### 6.2 已执行过的 focused baseline

此前核对运行了以下 9 个测试类，共 **83 项：82 通过、1 失败**：

- ArrayNodeCompilerTest
- StaticCompilerTest
- VectorCompilerTest
- OpResolutionTest
- MomentumOpTest
- PlacementEmitOpTest
- ShapeOpTest
- SpacingOpProviderTest
- EngagingOpTest

失败项：`StaticCompilerTest.localCompilerMaterializesFieldShapeThroughTheParent`，在第 63 行静态成功断言失败。

测试根层为 wind、arrow 与一个嵌套 shape，缺少 WindField 当前入口所需的根层 split；Tornado 又不接收 direct arrow，因此静态阶段拒绝，尚未进入测试原本要验证的 shape 物化。规范化时应使 fixture 表达合法 WindField，再验证 shape 物化；这不是通过放宽生产语法来修复的理由。

本次文档拆分没有修改该测试或生产代码，也未重跑测试。上述历史 baseline 不证明新参数糖或 Protocol 1.0 已实现。

## 7. 文档与状态维护

- Protocol 1.0 维护通用规则与虚构 use cases；不得回填当前类名、源码位置、缺口或测试结果。
- 本 guide 维护实际 Op、目标参数映射、状态、实现路径和迁移记录。完成一项后写明实现与验证证据。
- operator.md 需要在迁移时同步：当前其中“只有 NoCandidate 可降为 raw”的描述与实现不符，也不能继续把未注册 ElementOp 写成现成全局入口。
- .codex/project-guides 属于生成的项目上下文；普通 Op 规范化不手工改写生成索引来制造合规状态。
- 协议变更按 Protocol 的版本规则发布；工程特例不改写协议，未完成项如实保留。

主要源码依据：

- [OpDefinition / matcher 合同](src/main/java/com/astune/gyromancy/array/compile/OpDefinition.java)、[输入类型](src/main/java/com/astune/gyromancy/array/compile/OpInput.java)、[matcher](src/main/java/com/astune/gyromancy/array/compile/OpInputMatcher.java)。
- [候选选择与贪心匹配](src/main/java/com/astune/gyromancy/array/compile/GroupCompiler.java)、[自动发现与手动注册](src/main/java/com/astune/gyromancy/array/compile/OpDefinitionRegistry.java)。
- [静态替换与 raw 保留](src/main/java/com/astune/gyromancy/array/compile/StaticCompiler.java)、[整树物化](src/main/java/com/astune/gyromancy/array/compile/LocalCompiler.java)、[失败传播 context](src/main/java/com/astune/gyromancy/array/compile/LocalCompileContext.java)、[默认递归与重建](src/main/java/com/astune/gyromancy/compile/operator/CompiledOp.java)。
- [VectorCompiler](src/main/java/com/astune/gyromancy/array/compile/VectorCompiler.java)、[Vector Definition 集合](src/main/java/com/astune/gyromancy/compile/vector/VectorOpDefinitions.java)、[PositionCompiler](src/main/java/com/astune/gyromancy/array/compile/PositionCompiler.java)、[Position Definition 集合](src/main/java/com/astune/gyromancy/compile/position/PositionOpDefinitions.java)。
- [Momentum 输入解释](src/main/java/com/astune/gyromancy/compile/operator/MomentumInputResolver.java)、[Placement 编译入口](src/main/java/com/astune/gyromancy/compile/operator/PlacementEmitOp.java)、[Projection 角色分类](src/main/java/com/astune/gyromancy/compile/operator/ProjectionOp.java)、[Spacing 分流](src/main/java/com/astune/gyromancy/compile/position/SpacingOp.java)。
- [现有的至少 N 层结构工具](src/main/java/com/astune/gyromancy/array/compile/GroupStructureMatcher.java)，是拟新增参数 binder 的低层复用入口。
- [EntityEffect child 消费](src/main/java/com/astune/gyromancy/compile/operator/EntityEffectOp.java)、[payload codec 集合](src/main/java/com/astune/gyromancy/compile/operator/EntityPayloadCodecs.java)、[最终树成本遍历](src/main/java/com/astune/gyromancy/array/compile/ArrayManaCost.java)。
