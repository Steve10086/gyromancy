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
| 参数合同与统一 binder | 已实现基础 | 稳定参数表、纯 binder、compiler-class 参数解析；Factory 在 owner compiler 前解析 raw payload |
| 空环省略 | 局部特例 | Spacing 使用 shape/vector typed queue；不是任意层空环寻址 |
| Projection 参数合同 | 已实现 | source 为 RawGroup 队列第 2 位，emit 为 EmitOp 第 1 位；Position 试编译与 source 取首已移除 |
| 整树物化与失败传播 | 已有基础 | 存在递归 materialize 和失败记录；新生成局部产物、来源替换与派生引用需逐类核对 |
| 规范化测试 | 部分实现 | 当前全量 562 项、1 个已知无关失败（LightSword）、3 skipped；Factory 参数 compiler 已有覆盖 |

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
| `WindFieldOp` | `wind + split` | `arrow, revert, ShapeOp 0..1, typed parts` | Shape 与 parts 由 factory 绑定；Momentum 和不支持 capability 的 child 在 schema 阶段拒绝 |
| `MomentumDefinitions → MomentumOp` | `motion` | `arrow, arrow_up, loop, drain, vector, MomentumOp acceleration` | 从 `OpFactoryArguments` 消费 typed vector / acceleration；raw vector 按 vector 参数编译 |
| `PlacementEmitOp` | `split` | `arrow, arrow_up, loop, positions (PositionOp/raw)` | factory 按 `positions` 参数绑定；raw 只编译为该参数的位置，不再扫描全部 inputs |
| `ProjectionOp` | `star + split` | `arrow, arrow_up, secretText, EmitOp, RawGroup` | 队列参数 1 为 plain EmitOp，参数 2 为 `outer_circle_1` RawGroup source；不再试编译 Position |
| `LoopOp` | `loop` | `PersistentOp` | 必须恰好一个 direct persistent child；局部阶段再次检查 |
| `OnDiscardOp` | `cross` | `EntityEffectOp` | 编译期从 `effects` 参数保存 discard child，生成 discard payload |
| `RotationOp` | `drain` | `revert` | 无局部输入 compiler |
| `ShapeOp` | `fix` | `split, 任意 raw group` | 自己解析 shape 参数；第二阶段物化 shape，不使用 Vector / PositionCompiler |
| `WirelessOp` | `space + secretText` | `secretText, source` | factory `source` 参数接受 compiled sourceGroup 或 raw outer circle，最多一个；`DynamicStructure` 静态解析 |

注册实际是扫描 `compile.operator` 包下的注解持有类；持有类不必自己实现 `CompiledOp`，`MomentumDefinitions` 就是现有例子。`Gyromancy` 入口还手动重复注入 Crush / LightSword 的同一 Definition 实例，这是幂等兜底。

### 2.2 Vector 匹配域：8 个 Definition，6 类产物

这些 Definition 由 `VectorOpDefinitions.definitions()` 显式列出，**没有加入全局自动注册集合**。

| Definition / 产物 | `match()` | 当前额外输入与处理 |
| --- | --- | --- |
| DIRECTION → `StaticVectorOp` | `arrow` | `raw` vector groups + typed `VectorOp` children；合成向量 |
| VELOCITY → `StaticVectorOp` | `arrow_up` | 与 DIRECTION 相同的 vector 参数；合成向量 |
| RAW_GROUP → `StaticVectorOp` | `raw` vector group 1..MANY | typed `VectorOp` 作为额外 vector；递归合成 |
| `RotationVectorOp` | `loop` | `raw` vector groups + typed `VectorOp`；递归 Vector 域 |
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
| `EngagingOp` | `engaging` | `positions` 参数（PositionOp/raw）、revert；至少一个嵌套 Position；raw 仅为 positions 编译 |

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
| G03 | P0 | 已有参数 schema、纯 binder 与 compiler-class 参数解析；完整参数形式仍待补齐 | C1、B1—B3、S6 | 保留 role、原输入、payload、壳、来源及诊断 |
| G04 | P0 | moreThanNLayer 只验证至少 n 层，无法精确区分参数 2 / 3 | S1—S4 | 复用结构检查，增加最大纯空环前缀的精确解码；未知 index 拒绝 |
| G05 | P0 | 原始 source 可以自带空环，尚无统一的显式角色入口 | S4 | 先定案并实现完整参数形式；保证任意源结构保真，避免匿名糖误剥真实结构 |
| G06 | P0 | GroupCompiler 先递归编译 child；后续 normalizer 可能替换动态结构 | L1、B3 | 参数区域先保留地址和原始 source；普通可执行 child 与被动数据 / 局部参数使用明确的解析路径 |
| G07 | P1 | rune matcher 使用 path，忽略 namespace | C2 | 使用完整符号 id；字符串简写固定 namespace，增加异 namespace 同名反例 |
| G08 | P1 | match 采用逐项贪心，注册未校验 required matcher 的交叠 | M2、R1 | 校验合法合同内不同 required matcher 互斥；重复 matcher 只表示语义对称数量 |
| G09 | P1 | Factory 参数 compiler 已统一在 owner compiler 前解析；Op 不再自行调用 Shape/Vector/Position compiler | L1—L2 | 继续核对剩余物化边界与 copy/materialize 引用 |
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
ParameterSpec(index, name, compilerClass, outputType, cardinality)
ArgumentSchema(parameters, ringAddressing, explicitForms)

BoundArgument(parameter, originalInput, sourceGroup, payloadGroup,
              shellGlyphs, normalizationRule)

bind(directInputs, schema) → CompileResult<ArgumentBindings>
resolve(compilerClass, arguments) → typed arguments
```

当前的实现对应关系：

```text
OpFactorySchema -> OpFactoryParameter
OpFactoryBinder -> OpFactoryArguments
FactoryOpDefinition -> 参数 compiler 解析 + owner compiler
```

`OpFactoryParameter` 的结构参数直接保存 compiler class（ShapeCompiler / VectorCompiler / PositionCompiler）；binder 仍不运行 compiler。`FactoryOpDefinition` 在绑定后、调用 owner compiler 前运行该 compiler，把 raw payload 变成 typed child；失败直接传播。

当前 `OpInput.Op` 可带 sourceGroup；`OpInput.RawGroup` 带原始 group 和 failures。Factory 的解析结果会替换 raw 输入，并同步 `OpFactoryArguments` 中的 compiled 值。

当前 `OpInputMatcher.op(...)` 接受的是 `Class<? extends CompiledOp>`；并非所有 capability 接口都继承 CompiledOp。不得直接假设 `op(Capability.class)` 可编译。可以先在 factory 收窄；是否增加 capability matcher 是工程选择。

## 4. 具体 Op 的目标合同与缺口

### 4.1 SpacingOp

目标结构参数合同：

| index | role | 数量 | 解释 | 匿名形式 |
| --- | --- | --- | --- | --- |
| 1 | shape | 0..1 | Shape 语法 / typed ShapeOp | payload 自身的圆 |
| 2 | vector | 0..1 | VectorCompiler，经已声明的纯输入转换 | payload 外加一层空环 |

这里的编号只针对参与寻址的结构参数；数量 secretText、revert 等 direct rune 保持独立参数合同，不占用上述结构序号。

已实现：

- `shape` / `vector` 参数直接绑定 `ShapeCompiler` / `VectorCompiler`。
- Factory 在 owner compiler 前解析 raw payload，`SpacingOp` 直接收到 typed `ShapeOp` / `VectorOp`。
- 删除 `FactoryRuntimeOp`、`resolveFactory`、`SHAPE_COMPILER`、`VECTOR_COMPILER` 与 `copy` 内的 Shape/Vector 扫描。
- `FactoryRuntimeParser` 已移除；`ArrayCompilePipeline` 只保留 StaticCompiler → LocalCompiler。

仍需核对：

1. 保持 payload 自己的 boundary 作为 Vector 几何参考；外层语法壳只参与真实 glyph 的绑定与统计。
2. `copyWithInputs` 应继续按 typed child 索引更新，不能重新扫描或重新解释。
3. 三层及更深纯空环的兼容影响仍需在完整参数形式落地时确认。

### 4.2 ProjectionOp

目标结构参数合同：

| index | role | 数量 | 解释 | 匿名形式 |
| --- | --- | --- | --- | --- |
| 1 | emit | 0..1 | `EmitOp`，实际提供 emission 位置 | plain outer circle |
| 2 | source | 1..1 | 被动 `RawGroup` 源数据 | `outer_circle_1` 包装 |

`star`、`split` 继续作为入口符文；`arrow`、`arrow_up`、`secretText` 继续作为直属设置符文，不进入队列。稳定序号不因 emit 缺省而前移，source 始终位于参数 2。

已实现：

- factory schema 以 queue `["emit", "source"]` 绑定两个参数，callback 直接消费绑定结果。
- source 严格为 RawGroup；compiled source 不再接受。
- emit 严格为 `EmitOp`；PositionOp、raw Position 不再接受。
- 删除 `positionOpsOf`、`resolveParts`、source 试编译、first source 与 `positionOps` 元数据。
- `emissions` 只应用绑定的单个 emit；`dynamicPlacement` 只读取该 emit 的 `PlacementEmitOp.dynamic()`。
- `copyWithInputs` 按保存的 source / emit 位置替换 child，不重新分类。
- 因 source 必须是 RawGroup，内容本身若能编译成 Op，就不会作为 source；这类结构需要保持为不可编译的原始数据。

兼容性变化：

- 旧 plain source 不再作为参数 2 的 source；source 必须使用 `outer_circle_1`。
- 旧 `PositionOp` / raw Position placement 不再被接受。
- 旧 compiled source 不再被接受。
- 旧的 plain EmitOp placement 现在是参数 1；`outer_circle_1` 的 EmitOp 会被拒绝。

### 4.3 MomentumOp 与 Vector 域

Momentum：

- 保留 `motion` 的全局入口。velocity 使用 Vector 域；嵌套 typed Momentum 的加速度用途必须显式确定。
- `vector` / `acceleration` 从 `OpFactoryArguments` 消费；raw vector 由 Factory 的 `VectorCompiler` 参数解析，Op 不再自行编译。
- 保留 child 失败传播和最终 Vector 执行边。
- 声明 direct arrow / arrow_up、loop、drain 的数量、合成与应用语义；它们不是自动可省略的纯接口。
- 物化后的 velocity / acceleration 字段和最终树应指向一致的产物。

Vector Definition 集合：

- DIRECTION 与 VELOCITY 在 `arrow + arrow_up` 时同分。启用 G01 前，先合并为一个规范静态向量入口，或采用明确、无最高分歧义的统一候选方案。
- 若采用“至少一个 arrow / arrow_up”的统一入口，需要补充对应 matcher 或等价声明；不能靠列表优先级继续兜底。
- 不能为了消除同分就禁止历史合法的多箭头组合。
- 五个 broad Definition 已改为 compiler-class vector 参数与 typed `VectorOp` 参数；raw 由 Factory 解析，`VectorInputCompiler` 只做绑定结果到组合输入的转换。
- 检查 raw authored 结构与 composedVectors 的保留方式：前者可以作为来源，后者必须成为唯一执行解释；新增 child 的物化不能停留在 identity 默认返回。

### 4.4 PlacementEmitOp 与 EngagingOp

- 已改为 factory `positions` 参数：typed PositionOp 或 raw position group；参数 compiler 在 owner compiler 前解析 raw。
- Placement 的 arrows、loop、positions 来自绑定结果并在 copy 时按保存索引更新；raw position 由 Factory 替换为 typed PositionOp。
- Engaging 的 nested Position 同样来自 `positions` 参数；至少一个 Position 的约束保留。
- 两个 Op 的最终输入不再保留 raw position 解释，只保留 Factory 解析后的 typed child。
- 同一来源的旧全局候选与新 Position 产物不能同时保留为可执行 child。

### 4.5 ShapeOp 与 WirelessOp

Shape：

- 参数层本身就是数据结构，默认不启用通用空环寻址，避免把既有尺寸层误当参数地址。
- 保留矩形 / 圆形选择语法，第二阶段产出物化 shape。
- malformed 参数应在形成最终结构前拒绝；runtime fallback 不能成为重新解释 raw 的常规路径。

Wireless：

- 已改为 factory `source` 参数：接受 compiled `sourceGroup` 或 raw outer circle，最多一个；key 来自 `secretText` 参数。
- 保留依赖、循环及失效路径；source 无重叠用途时不必增加空环。
- 普通可执行动态 child 与已经被参数区域接管的源数据要区别处理，不能提前抹掉 owner 的地址壳。
- 保留“尚无外部源”的可重试依赖状态与普通非法输入的区分。

### 4.6 其余全局入口与 payload

| Op / 类别 | 已有基础 | 下一步 |
| --- | --- | --- |
| FireProjectileOp / WaterProjectileOp / IlluminationOp / TornadoProjectileOp | root、direct 参数与部分非法 child 校验 | 收窄宽 child 用途，写明参数数量和组合，验证物化后引用；保持业务专属禁配 |
| ManaProjectileOp | factory 给 revert 专用拒绝诊断 | 在合同中明确该禁止组合，避免把 accepted 粗筛误写成最终允许语义；保留有价值诊断 |
| CrushSpellOp | 双 rune 入口、emission / payload 消费 | 明确额外 child 的支持能力和数量，不因粗筛 CompiledOp 而忽略无用途 child |
| LightSwordSpellOp | 严格两个 direct 输入 | 保持无 extra 的合同，验证发现 / 手动幂等注册不会影响匹配优先级 |
| WindFieldOp | 方向校验、shape 参数、typed parts | Shape 最多一个，Momentum / 非支持 capability 在 schema 阶段拒绝；不再 runtime 扫描 Shape |
| LoopOp | 恰好一个 persistent child，第二阶段再次检查 | 将基数写入合同；核对有状态 payload / runtime 的实例隔离 |
| OnDiscardOp | `effects` 参数保存 EntityEffect child、生成 payload | 明确允许的数量及触发顺序，检查 child 重建与序列化 |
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
| D：迁移结构省略 | Spacing 先验证双层圆，再迁移 Projection 的 emit / source 队列参数 | 糖与完整形式语义一致；raw 角色固定；失败不换角色；旧图案兼容策略明确 |
| E：物化与消费边界 | Momentum、Placement、Engaging、Shape、Wireless、WindField、Vector 参数已迁移；其余处理 G09—G15 | child 替换与失败传播、最终树和派生字段一致、被动源不执行、实例状态隔离 |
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
- [Placement 编译入口](src/main/java/com/astune/gyromancy/compile/operator/PlacementEmitOp.java)、[Projection 参数绑定](src/main/java/com/astune/gyromancy/compile/operator/ProjectionOp.java)、[Spacing 分流](src/main/java/com/astune/gyromancy/compile/position/SpacingOp.java)。
- [现有的至少 N 层结构工具](src/main/java/com/astune/gyromancy/array/compile/GroupStructureMatcher.java)，是拟新增参数 binder 的低层复用入口。
- [EntityEffect child 消费](src/main/java/com/astune/gyromancy/compile/operator/EntityEffectOp.java)、[payload codec 集合](src/main/java/com/astune/gyromancy/compile/operator/EntityPayloadCodecs.java)、[最终树成本遍历](src/main/java/com/astune/gyromancy/array/compile/ArrayManaCost.java)。
