# 简易法阵全解

## ${symbol.gyromancy.fire}

火球术：唯一符文${symbol.gyromancy.fire}，制造出接触时爆炸的火球，持续消耗空气中的魔力。

- 变种：
 - - 稳定 ：唯一符文${symbol.gyromancy.fix}，不再爆炸，能够用于冶炼和烹饪。仍然高温。

<!-- page -->

## ${symbol.gyromancy.water}

水球术：唯一符文${symbol.gyromancy.water}，制造出水球球，能够携带物品与溶解药水，撞击时破碎，持续消耗空气中的魔力。

- 变种：
- - 稳定 ：唯一符文${symbol.gyromancy.fix}，不再爆炸，能够用于炼药。

<!-- page -->


## ${symbol.gyromancy.star}

照明术：唯一符文${symbol.gyromancy.star}，制造出自动跟随的光球。

投影术：唯一符文${symbol.gyromancy.star} + ${symbol.gyromancy.split}，投影剩余结构，距离与箭头有关，大小和法阵一致，**投影能够和魔力共鸣**。

<!-- page -->

## ${symbol.gyromancy.mana}

魔力弹：唯一符文${symbol.gyromancy.mana}，制造出魔力弹，能够吸引周围的魔力。

<!-- page -->

## 光剑术

在同一环内绘制${symbol.gyromancy.light}与${symbol.gyromancy.motion}，瞬间向法阵正面召唤一柄光剑。不接受额外符文或嵌套结构。

光剑大小为源法阵大小的一半，以每刻1格的固定速度直线飞行，不受重力影响，总寿命为100刻。

基础伤害为2点；大小的自然对数大于1时，以该值作为伤害倍率。

<!-- page -->

## 光剑命中

光剑命中玩家或方块后会留在表面，命中其他实体后消失。持续命中同一个方块会累积破坏进度，爆炸抗性越低，破坏越快；被击碎的方块不产生掉落物。

留在完整方块上的光剑在寿命结束时，有1%的基础概率产生一枚${item.gyromancy.light_crystal}。概率随所在位置的光浓度线性增长，光浓度1000时为10%，最高100%。

命中其他生物、在空中或玩家身上消失，以及支撑方块被破坏时，都不会产生结晶。
