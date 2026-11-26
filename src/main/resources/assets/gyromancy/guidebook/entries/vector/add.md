# 方向、初速与缩放

## 基础合成

方向与初速是向量簇最基本的构成单元，分别以${symbol.gyromancy.arrow}与${symbol.gyromancy.arrow_up}触发。

${symbol.gyromancy.arrow}提供沿箭头正面方向、长度等于笔画长度的向量；${symbol.gyromancy.arrow_up}提供沿法阵法线方向、长度等于笔画长度的向量。两者均可同时接纳环内其他向量子结构，与自身箭头叠加合成。对于父法阵而言，整座向量簇等价于单个向量输入。

在任意向量簇中，皆可通过秘文按位调整输出比例：秘文位次累加后折半作为倍率；若其中包含${symbol.gyromancy.secret_text_1}，则取其倒数（缩小），否则按倍率放大。加入${symbol.gyromancy.revert}可使输出方向整体取反。卡修斯。
