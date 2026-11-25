# 当前 Op 规范化 Guide

状态：**工厂化迁移已完成（2026-11-25，由维护者确认）**；G11 搁置，其余条目按本节说明处理  
依据：[Op Protocol 1.0（已冻结）](op_matching_protocol.md)  
状态核对日期：2026-11-25（按源码重新核对，不沿用 2026-10-24 的旧结论）  
源码基点：分支 `feature/topological-rune-debug`，HEAD `bfff83b`，并包含核对时工作区已有的未提交修改。

本文件记录当前实现事实、剩余缺口、具体 Op 合同的目标映射、实施顺序与验证要求。“已完成”指定义构造、匹配声明与参数绑定均已由 factory 托管，且代码中没有旧路径残留；“基本完成”指主路径已托管，但仍有待核对的边界；“部分”与“未完成”按代码中的具体证据标注。“目标”与“建议”均不表示已经实现。

## 1. 状态总览

| 范围 | 状态 | 工程结论 |
| --- | --- | --- |
| 内置入口与分域注册 | 已完成 | 17 个 `@RegisteredOp` 持有类（含 `SecretTextOp`、`MomentumDefinitions`）的 Definition 全部由 `FactoryOpDefinition` 构造；8 个 Vector Definition、2 个 Position Definition 同样由 factory 构造；`ElementOp` 有 Definition 但未注册（设计如此）；另有独立 payload codec 表 |
| 必需输入与 extra 粗筛 | 已完成 | `match()` / `accepted()` 由 schema 生成（`FactoryOpDefinition.buildMatch` / `buildAccepted`）；`accepted` 仍是粗粒度白名单，业务禁配写在 op 代码中（见 4.7） |
| 最长完整候选 | 未完成 | `GroupCompiler` 以 `>` 比较匹配长度，同长时保留首项（G01） |
| 参数合同与统一 binder | 已完成 | `OpFactoryBinder` 纯结构绑定，数量超界在编译前拒绝；compiler-class 参数在 owner compiler 前解析 raw payload |
| 贪心匹配 | 未完成 | `firstMatch` 按 matcher 逐项取首个可用输入，未校验交叠（G08） |
| 注册顺序 | 未完成 | 发现后注册的定义插到队首，用于覆盖同长匹配（G02） |
| 空环省略 | 局部特例 | Spacing 与 Projection 使用 queue + marker（`outer_circle_1..3`）寻址；不是任意层空环寻址 |
| Projection 参数合同 | 已完成 | queue `["emit", "source"]`；source 为 RawGroup，emit 为 EmitOp；Position 试编译与 source 取首已移除 |
| 整树物化与失败传播 | 部分 | 存在递归 materialize 与失败记录；新生成局部产物、来源替换与派生引用未逐类核对（G09、G13、G14） |
| 规范化测试 | 部分 | 本次仅运行 factory 相关 14 项（全部通过，见 6.2）；全量测试本次未运行 |

## 2. 当前 Op 盘点

### 2.1 全局匹配域：16 个注册入口

以下为源码声明的内置入口，不包含运行中临时注入的扩展。表格来自注解与 Definition。`C` 表示任意已编译 child（`op(CompiledOp.class)`）；它只是当前的宽白名单，不代表这些 child 均有实际效果。

状态列含义：**已完成** 指 schema 托管匹配与绑定、代码中无旧路径残留；**部分** 指 schema 已托管，但仍有宽白名单或代码内的业务判断。

| Op / Definition 持有者 | schema id | `match()`（最少必需） | `accepted()`（额外允许） | 状态 | 代码中的残留 |
| --- | --- | --- | --- | --- | --- |
| `FireProjectileOp` | `fireball` | `fire` | `arrow, engaging, fix, effects(宽)` | 部分 | `ShapeOp` 拒绝在 `ProjectileEntityOp.compile`（代码，非 schema）；`effects` 无类型限制（G11） |
| `WaterProjectileOp` | `water_projectile` | `water` | `arrow, engaging, fix, effects(宽)` | 部分 | 同上 |
| `ManaProjectileOp` | `mana_projectile` | `mana` | `arrow, revert, effects(宽)` | 部分 | `revert` 在 `ManaProjectileOp` 代码中拒绝（schema 仍接受 `revert`） |
| `TornadoProjectileOp` | `tornado_projectile` | `wind` | `engaging, revert, effects(宽)` | 部分 | schema 无 `arrow` 参数；`ShapeOp` 拒绝同上 |
| `IlluminationOp` | `illumination` | `star` | `arrow, engaging, fix, effects(宽)` | 部分 | `ShapeOp` 拒绝同上 |
| `CrushSpellOp` | `crush` | `earth, revert` | `arrow, arrow_up, effects(宽)` | 部分 | 代码按 rune 名称扫描 `earth` / `revert` 等（约第 119–147 行）；`effects` 宽 |
| `LightSwordSpellOp` | `light_sword` | `star, motion` | 无 | 已完成 | — |
| `WindFieldOp` | `wind_field` | `wind, split` | `arrow, revert, shape(0..1), parts(typed)` | 已完成 | `parts` 谓词在 schema 中排除 `MomentumOp` 与 `ShapeOp`；方向校验见 4.7 |
| `MomentumDefinitions → MomentumOp` | `momentum_motion` | `motion` | `arrow, arrow_up, loop, drain, vector, acceleration(0..1)` | 已完成 | `MomentumOp` 对 `vector` 参数做 `instanceof VectorOp` 检查（第 143 行） |
| `PlacementEmitOp` | `placement_emit` | `split` | `arrow, arrow_up, loop, positions` | 已完成 | `instanceof PositionOp` 检查（第 46、129 行） |
| `ProjectionOp` | `projection` | `star, split` | `arrow, arrow_up, secret, emit(0..1), source(RawGroup)` | 已完成 | `instanceof EmitOp` 检查（第 106、150 行） |
| `LoopOp` | `loop` | `loop, child(PersistentOp 1..1)` | 无 | 已完成 | 实例隔离未验证（G15） |
| `OnDiscardOp` | `on_discard` | `cross` | `effects(EntityEffectOp 0..MANY)` | 部分 | 数量与触发顺序未写入合同 |
| `RotationOp` | `rotation` | `drain` | `revert` | 部分 | 重复策略未写入合同 |
| `ShapeOp` | `field_shape` | `fix` | `split, length, width, height, circular` | 已完成 | — |
| `WirelessOp` | `wireless` | `space` | `key(secretText), source(0..1)` | 已完成 | 动态结构的依赖与失效路径未单独核对 |
| `SecretTextOp` | `secret_text` | `value`（secretText 1..MANY） | — | 已完成 | 此前指南表格漏列，现补上 |

注册实际是扫描 `compile.operator` 包下的注解持有类；持有类不必自己实现 `CompiledOp`，`MomentumDefinitions` 就是现有例子。`Gyromancy` 入口还手动重复注入 Crush / LightSword 的同一 Definition 实例，这是幂等兜底。

### 2.2 Vector 匹配域：8 个 Definition，6 类产物

这些 Definition 由 `VectorOpDefinitions.definitions()` 显式列出，**没有加入全局自动注册集合**。8 个 Definition 均由 factory 构造（schema id 为 `vector_*`），匹配与绑定已托管；`VectorCompiler` 是域内解析器（`GroupCompiler` 子类），持有域内 Definition 列表（`VectorOpDefinitions`），由 factory 的 compiler 参数调用；这是有意的域内注册入口，用于缩小检索范围，不是遗留代码。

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

这些 Definition 由 `PositionOpDefinitions.definitions()` 显式列出。两者均由 factory 构造：`EngagingOp` 使用 schema `engaging`，`SpacingOp` 使用 `SpacingFactoryDefinition` 自带的 SCHEMA。`PositionCompiler` 同样保留为 factory 调用的辅助类。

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
状态列为 2026-11-25 代码核对结果。“未核对”表示本次没有读代码确认；维护者已表示除 G11 外其余条目没有当前问题，因此 G10、G13、G14、G15 不作为阻断项，但代码层面仍未逐条验证。

| 编号 | 优先级 | 当前状态 / 代码证据 | 对应协议 | 下一步 |
| --- | --- | --- | --- | --- |
| G01 | P0 | **未解决**：`GroupCompiler` 以 `definition.match().size() > best...` 比较，同长保留首项 | M4 | 收集最高分候选，同分返回明确歧义；修复内置同分入口后启用 |
| G02 | P0 | **未解决**：`OpDefinitionRegistry.register` 在发现完成后把新定义插到队首，注释写明用于覆盖同长匹配 | R1 | 移除隐式覆盖；扩展使用互斥语法或独立定义集合，调整依赖该行为的测试 |
| G03 | P0 | **部分**：`OpFactorySchema`、纯 binder 与 compiler-class 参数解析已实现；完整参数形式（显式形式）未定案 | C1、B1—B3、S6 | 保留 role、原输入、payload、壳、来源及诊断 |
| G04 | P0 | **部分**：marker 0..3（`outer_circle_1..3`）与 queue 寻址已实现（`OpFactoryMarkers`、`OpFactoryBinder`）；G04 原列的“最大纯空环前缀精确解码”未单独核对 | S1—S4 | 补反例测试：参数 2 / 3 精确、未知 index 拒绝 |
| G05 | P0 | **未解决**：完整参数形式未定案；原始 source 前导空环的保真没有统一验证 | S4 | 先定案并实现完整参数形式；保证任意源结构保真，避免匿名糖误剥真实结构 |
| G06 | P0 | **部分**：`FactoryOpDefinition.resolveArguments` 在 owner compiler 前解析 raw 参数并替换输入；动态结构的参数壳保留未单独验证 | L1、B3 | 参数区域先保留地址和原始 source；普通可执行 child 与被动数据使用明确的解析路径 |
| G07 | P1 | **已解决（工厂路径）**：`FactorySchemas` 用完整 `ResourceLocation`，`RuneId` 比较完整 id。旧 `OpInputMatcher.rune(String)` 仍存在，调用方未逐一核对 | C2 | 核对剩余 `rune(String)` 调用方；字符串简写固定 namespace |
| G08 | P1 | **实现约束，不是缺口**：工厂在定义时对包含集与重复集排序；直属符文不参与该排序，且不存在单符文位置的通配 matcher，因此直属符文不会被其他输入占用。实现时需遵守该规则。 | M2、R1 | 无（规则已由实现遵守） |
| G09 | P1 | **基本解决**：op 代码中已无 `ShapeCompiler` / `VectorCompiler` / `PositionCompiler` 的直接调用，只通过 factory 参数调用；仍有 `instanceof` 类型检查 | L1—L2 | 继续核对剩余物化边界与 copy/materialize 引用 |
| G10 | P1 | 未核对 | L3、E1 | 记录解释域和参数归属；区分其他不适用域诊断、被动数据与已选解释的终局失败 |
| G11 | P1 | **搁置**（维护者决定，等进度推后再设计；接口归类方向保留）：`fireball`、`water_projectile`、`mana_projectile`、`tornado_projectile`、`illumination`、`crush` 的 `effects` 为 `compiledAny`，任何已编译 op 都接受；`on_discard` 的 `effects` 按 `EntityEffectOp` 类型限制，但同样不检查用途。`EntityEffectOp.emissions` 运行时只消费 `EmitOp` 与 `EntityEmissionModifier`，其他子节点被接受后忽略 | C3、M3 | 用接口归类：为“可作为效果子节点且已验证用途”的 op 定义一个接口（如 effect child 接口），`effects` 参数按该接口收窄，一次性覆盖全部已验证 op；不为每个 op 单独加输入。运行时扫描改为使用绑定结果 |
| G12 | P1 | **基本解决**：`OpFactoryBinder.bind` 在编译前检查 min / max 数量。业务层面的禁配仍在 op 代码中（见 4.7） | C3、B2 | 把业务禁配移入合同或绑定时检查 |
| G13 | P1 | 未核对 | L2、L4 | owner 完成新增产物的物化；重建缓存引用并验证最终执行边 |
| G14 | P1 | 未核对 | L4 | 明确执行边与来源证据，排除旧 / 新解释同时执行及重复成本 |
| G15 | P1 | 未核对（`LoopOp` 持有可变 child 与 copy 行为，尚未验证实例隔离） | L4—L5 | 对有状态 payload、Loop 和位置实例检查模板复用 |
| G16 | P1 | **基本解决**：全仓 grep 未找到直接调用 `DEFINITION.compile` 的位置；但 Definition 仍是 public，保护靠约定 | M2—M3、R2 | 统一带校验的调用入口，或在类型层面限制直接调用 |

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
- arrow / arrow_up 与 secretText 均从 `OpFactoryArguments` 读取，不再在运行时扫描 inputs。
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
- 五个 broad Definition 已改为 compiler-class vector 参数与 typed `VectorOp` 参数；raw 由 Factory 解析。
- direct arrow / scale / revert / curl 以及 `secretScale` 均从 `OpFactoryArguments` 读取；`VectorInputCompiler` 只做绑定结果到组合输入的转换，不再扫描 inputs。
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

| Op / 类别 | 当前状态（代码） | 剩余工作 |
| --- | --- | --- |
| FireProjectileOp / WaterProjectileOp / IlluminationOp / TornadoProjectileOp | 匹配与绑定已由 factory 托管；`effects` 为宽白名单；`ShapeOp` 拒绝在 `ProjectileEntityOp` 代码中 | 收窄 `effects` 用途与数量（G11）；把 `ShapeOp` 拒绝移入合同或绑定时检查 |
| ManaProjectileOp | `revert` 在 op 代码中拒绝（schema 仍接受）；`effects` 宽 | 在合同中明确该禁止组合，并让 schema 与代码一致 |
| CrushSpellOp | 双 rune 入口由 factory 绑定；代码仍按 rune 名称扫描 | 把 rune 扫描改为绑定结果；明确额外 child 的支持能力和数量 |
| LightSwordSpellOp | 已完成：严格 `star` + `motion`，无 extra | 验证注册幂等不影响匹配优先级（G02） |
| WindFieldOp | 已完成：shape、arrow、revert、typed parts 由 factory 绑定；Momentum 在 `parts` 谓词中排除 | 物化后的一致性核对（G09、G13） |
| LoopOp | 已完成：schema 要求恰好一个 persistent child | 实例隔离（G15） |
| OnDiscardOp | `effects` 参数由 factory 绑定，生成 payload | 明确允许数量及触发顺序，检查 child 重建与序列化 |
| RotationOp | `drain` / `revert` 由 factory 绑定 | 明确参数重复策略；与 Vector 域同名符号的隔离 |
| ElementOp | 有 Definition，无全局注册（设计如此） | 无需迁移；若将来启用，按协议独立设计注册 |
| 纯 payload 与 codec | codec 表独立；含旧 id 的兼容映射 | 验证 round-trip 与生命周期回归（F 阶段） |

已由 factory 直接绑定读取（不再扫描 inputs）：WindField、Projection、Rotation、SecretText、Loop、LightSword、Momentum、PlacementEmit、Engaging、Shape、Wireless，以及 8 个 Vector Definition。仍保留类型扫描的宽 root effect 见 G11。

### 4.7 当前业务组合约束

以下是工程业务规则，不属于通用 Protocol 的内置特例：

- stationary Field 不接受 direct Momentum。
- ProjectileEntityOp 家族不接受 direct Shape（代码拒绝，位于 `ProjectileEntityOp.compile`，不在 schema 中）。
- WindField 要求有效 arrow 方向（未核对具体位置）。
- Tornado 不接受 direct arrow（schema 中无 `arrow` 参数）。
- Mana 的 revert 组合被 `ManaProjectileOp` 代码拒绝（schema 仍接受 `revert`）。
- Loop 要求恰好一个 persistent child（schema 1..1）。
- LightSword 只允许 star + motion，无 extra（schema 无 extra 参数）。

参数糖的引入不能绕过这些功能约束。业务规则若调整，在此处及对应 Op 合同中记录，不往冻结协议加入具体 Op 名称。

## 5. 实施顺序与阶段验收

| 阶段 | 工作 | 进入下一阶段前的验证 | 当前状态（2026-11-25 代码核对） |
| --- | --- | --- | --- |
| A：建立基线与合同 | 导出实际定义集合，为各 Op 补参数 / extra / 数量合同；整理旧数据与现有测试 | 区分已存在行为、协议目标与业务禁配；完整参数形式及角色语法定案 | 部分：2.1 / 2.2 / 2.3 的定义集合已按 schema 重新导出；完整参数形式（G03 / G05）未定案 |
| B：参数基础设施 | G03—G06：schema、纯 binder、精确空环与来源保真；接入静态阶段的角色保留 | 参数 1 / 2 / 3 精确，未知编号拒绝；完整形式可保留前导空环；不调用 compiler | 部分：schema、纯 binder、marker 寻址已实现（G03、G04、G06 部分）；G05 未做 |
| C：候选选择与注册 | 先处理 Vector 同分入口，再启用 G01 / G02 / G07 / G08 | 合法多箭头保留；同分明确失败；打乱注册顺序不改变结果 | 未开始：G01、G02、G08 未解决；G07 工厂路径已解决 |
| D：迁移结构省略 | Spacing 先验证双层圆，再迁移 Projection 的 emit / source 队列参数 | 糖与完整形式语义一致；raw 角色固定；失败不换角色；旧图案兼容策略明确 | 部分：Projection 队列与 Spacing 的 shape / vector 参数已迁移；双层圆糖的语义验证未做 |
| E：物化与消费边界 | Momentum、Placement、Engaging、Shape、Wireless、WindField、Vector 参数已迁移；其余处理 G09—G15 | child 替换与失败传播、最终树和派生字段一致、被动源不执行、实例状态隔离 | 部分：参数迁移已完成；G09、G12 基本解决；G10、G13、G14、G15 未核对；G11 宽 effects 与运行时扫描仍在 |
| F：其余 Op 与维护 | 收窄 root extra、提前基数检查、codec / lifecycle 回归、同步 operator.md | 每个已迁移 Op 的合同与代码一致；更新本 guide 状态，记录剩余缺口 | 未开始；`operator.md` 与本指南的状态此前不一致，本次已按代码更新本指南 |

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

**2026-11-25（本次核对）**：运行了 factory 相关测试，结果来自已有的 Gradle 测试报告（`build/test-results`，Gradle 标记为 UP-TO-DATE，即源码未变化）：

- `FactoryDefinitionCoverageTest`：4 项通过
- `OpFactoryBinderTest`：5 项通过
- `SpacingFactoryMigrationTest`：3 项通过
- `WirelessPublisherTreeTest`：2 项通过

共 **14 项全部通过**。全量测试本次未运行，因此不能据此宣称整体通过。

**2026-10-24（历史记录，未在本次重跑）**：当时运行 9 个测试类，共 83 项，82 通过、1 失败。失败项为 `StaticCompilerTest.localCompilerMaterializesFieldShapeThroughTheParent`，在第 63 行静态成功断言失败。该失败的原因是测试 fixture 的根层缺少 WindField 所需的 split，且 Tornado 不接收 direct arrow，因此在静态阶段被拒绝，尚未进入 shape 物化。修复应改 fixture 使其表达合法的 WindField，而不是放宽生产语法。该失败在本次核对中未重新确认。

上述历史 baseline 与本次结果都不证明 Protocol 1.0 已实现。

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
