# 卷起一阵风

用羽毛磨粉调出的${ink.gyromancy.wind_ink}墨水画一道大圈，在里面填上${symbol.gyromancy.wind}，一阵小龙卷就会原地卷起来。

:::image gyromancy:textures/guide/tornado_basic.png width=60 height=60
:::
<!-- [图注：一个外环内画有风符文] -->

注意它可不认箭头，别白费墨水往里画方向。平时不用动它，它就能把附近散落一地的杂物往中间拢过来。要是你不想它只顾着往里拽，也可以在环里顺手添上一笔${symbol.gyromancy.revert}。

<!-- page -->

龙卷施放需 20 ${unit.gyromancy.gyro}风元素。接受${symbol.gyromancy.engaging}、${symbol.gyromancy.revert}与子术式，不接受箭头、${symbol.gyromancy.split}、${symbol.gyromancy.fix}与旋转符文。

默认向内牵引半径为自身大小 5 倍范围内的实体，并带动其绕竖直轴旋转。掉落物受牵引的力度远高于生物，越接近中心径向速度越小。撞击方块时，在自身大小 2 倍半径内将所有实体向外推开，随后消散。

不加${symbol.gyromancy.revert}时，向内吸引会叠加为双倍力度；加入${symbol.gyromancy.revert}后，同时产生向内与向外两种牵引。

加入${symbol.gyromancy.engaging}后持续抽干覆盖范围内的正值魔力，均分给每个方块化为风元素。风元素累积超过 8000 ${unit.gyromancy.gyro}时，覆盖的空气中可能长出风元素结晶。
