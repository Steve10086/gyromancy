# 动量修饰

## 速度与加速度

动量以唯一一枚${symbol.gyromancy.motion}为中心符文，广泛适用于绝大多数投射物与可运动效果，为其附加初始速度与持续加速度。

环内接纳任意数量的${symbol.gyromancy.arrow}、${symbol.gyromancy.arrow_up}以及来自[向量簇](entries:vector:menu)的子结构作为速度输入。其中${symbol.gyromancy.arrow}取垂直于当前参考轴的切向分量，${symbol.gyromancy.arrow_up}与向量子结构则直接叠加。全部速度输入在效果生成瞬间一次性并入，并与投射物自身的箭头初速度叠加。

环内还可嵌套至多一个同为动量的子结构，作为持续生效的加速度。若该嵌套动量额外附带${symbol.gyromancy.loop}，加速度将随效果的实时朝向与速度不断重算；不带${symbol.gyromancy.loop}时，则仅在生成瞬间采样一次并恒定施加。

可选添至多一枚${symbol.gyromancy.drain}，令合成出的速度与加速度向量绕参考轴持续旋转，转速与${symbol.gyromancy.drain}的长度成正比。卡修斯。

<!-- page -->

## 一张纸条

（动量修饰可接入[向量簇](entries:vector:menu)的任意多层组合。给作为加速度嵌套在内的动量添上${symbol.gyromancy.loop}，即可令加速度持续更新。）

<!-- page -->

## ？？

:::image gyromancy:textures/guide/wireless_1.png width=100 height=50
:::
<!-- [图注：无线发布端结构示意，空间符文配秘文与源外环] -->

:::image gyromancy:textures/guide/wireless_2.png width=100 height=50
:::
<!-- [图注：无线接收端结构示意，空间符文配相同秘文且无源外环] -->
