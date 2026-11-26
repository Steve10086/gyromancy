# 持续旋转

以${symbol.gyromancy.loop}触发，令环内箭头合成出的向量绕指定轴线持续旋转。

其中${symbol.gyromancy.arrow}与${symbol.gyromancy.arrow_up}合成被旋转的向量（前箭头取切向，上箭头直接叠加）；环内嵌套的原始组与向量子结构则合成旋转轴。若旋转轴为零，则自动取宿主的运动速度、朝向或法阵法线为轴。

转速与${symbol.gyromancy.loop}的笔画长度成正比；绘入${symbol.gyromancy.revert}可使旋转方向反转。此向量随时间持续演变，适合作为动态输入接入动量。卡修斯。
