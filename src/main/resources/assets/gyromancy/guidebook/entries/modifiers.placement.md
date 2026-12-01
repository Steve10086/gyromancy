# 放置发射与位置簇

既然外环能嵌套出万千向量，空间中的落点与朝向自然也能拆成一套完整的算术。下面把放置发射与整套位置簇的加减、排布、方向叠加规律一并录在此处，省得后人再拿死板的单点凑合。卡修斯。

<!-- page -->

## 放置发射

放置发射以${symbol.gyromancy.split}为中心符文。它本身不产生独立投射物，而是拦截上游术式，并将其复制投放到多个位置与方向上。

环内接纳${symbol.gyromancy.arrow}、${symbol.gyromancy.arrow_up}以及位置簇子结构，可选添${symbol.gyromancy.loop}。每一个箭头都会按其方向与外环半径生成一份带初速度的发射副本；每一个位置实例同样生成一份发射副本。若两者皆空，上游术式原样通过。

附带${symbol.gyromancy.loop}不改变生成数量与位置，仅在配合投影术时将各副本的朝向对齐为当前法阵法线。

<!-- page -->

## 散布与空间加减

- **散布（${symbol.gyromancy.fix}）**：中心为唯一一枚${symbol.gyromancy.fix}，至少须含一枚秘文，所有秘文的序号之和决定输出点位数量（每多一个点位，施放魔力需求增加 10 ${unit.gyromancy.gyro}）。默认在范围内随机取点；若添入可选符文${symbol.gyromancy.split}，则改为在形状范围内按三维均匀晶格等密度排布。可选添${symbol.gyromancy.revert}反转方向，亦可选接形状子结构与向量子结构（形状在前，向量在后；无形状时默认取外环直径球体，上限 16 米）。
- **位置加（纯外环）**：不含中心符文，普通外环内包围一个以上位置簇，合并全部输出点位；可用${symbol.gyromancy.outer_circle_1}附带至多一个向量簇，将合并后的全部点位整体平移。
- **位置减（${symbol.gyromancy.eliminate}）**：普通外环内放一个以上被减位置簇，${symbol.gyromancy.outer_circle_1}内放一个减去位置簇，${symbol.gyromancy.outer_circle_2}可选放一个向量簇以平移被减去的空间范围。最终仅保留不落入减去范围内的点位。

<!-- page -->

## 方向型位置修饰与层级叠加

以下位置修饰均可嵌套包裹一个以上子位置簇，并支持用秘文按位调节自身方向权重（规则与向量簇缩放相同，含${symbol.gyromancy.secret_text_1}时取倒数缩小）。多层方向修饰嵌套时会保留各自权重直接叠加，在最终落位与飞行时统一归一为单位方向；包裹非方向源（如散布）时则直接覆写其默认朝向。

- **接触（${symbol.gyromancy.engaging}）**：赋予每个子位置沿法阵法线的方向，可选${symbol.gyromancy.revert}取反。
- **朝向法阵（${symbol.gyromancy.engaging} + ${symbol.gyromancy.curl}）**：实时计算每个点位指向法阵原点的单位方向，可选${symbol.gyromancy.revert}改为背离原点。
- **方向叠加（${symbol.gyromancy.arrow}）**：普通外环内放一个以上位置簇，${symbol.gyromancy.outer_circle_1}内放一个以上向量簇。激活时对向量簇求和作为恒定方向叠加，可选${symbol.gyromancy.revert}取反。
- **随机朝向（${symbol.gyromancy.split}）**：激活时为每个展开出的点位独立生成一个三维球面均匀随机方向，随实例持久保留并与内层方向叠加。
