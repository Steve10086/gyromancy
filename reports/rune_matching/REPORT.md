# 低分辨率手绘符文匹配的特征提取与候选交互

回顾性实验报告 · 2026 年 11 月 24 日

## 摘要

本研究考察低分辨率手绘符文匹配中的三个选择：用什么特征表示笔画，在什么位置读取证据，以及是否让多个候选共同参与打分。特征比较涵盖极坐标频谱、可转向和可变形特征、不同输入布局及原生分辨率特征。空间处理涵盖单层和双层形变、动态采样和局部坐标修正。候选交互包括上游共同决定对齐，以及后端强调模板差异。配对渲染和难负例审计用来确定输入仍保留哪些可辨证据。相同训练序列下，原生 stride 1/2 BQ 在完整扰动探针上达到 280/393，普通 BQ 为 261/393，PARN+BQ 为 265/393。后端候选差异重排在另一组固定四候选诊断上从 790/1,160 提升至 817/1,160，同权重关闭门控为 809/1,160。手绘模板后训练改善了历史游戏截图上的匹配，但真实使用体验仍未达到项目要求，团队结束了该模型路线。

## 1　任务与评估框架

给定查询图像 \(q\) 和候选模板集合 \(\{t_i\}\)，模型计算相似度 \(s(q,t_i)\)，随后对候选排序。合成训练与留出按结构或母模板家族划分，评价的是模型能否利用一个给定模板匹配未见结构。对游戏模板的历史截图评价，候选由 24 个普通游戏符文构成。该场景还要求处理无匹配输入、支持 CPU 推理，以及在旋转、笔画粗细和局部书写变形下维持稳定表现。

实验按三个层次记录结果：

| 层次 | 固定条件与测量 |
|---|---|
| 几何对齐 | 提供正确的查询–模板对，测量重建后的 soft Dice、前景距离或角度误差。 |
| 模板检索与排序 | 完整库检索记录 Top-1/Top-3。难负例探针固定检索后的八候选，同时记载正确模板是否进池。 |
| 游戏域 | 在历史标注截图上复算候选排名。游戏调试入口记录前三名、输入和采样点，供真人短时检查。 |

这些层次回答不同问题。配准指标衡量输入能否对齐某个已知模板。候选排序还要求正确模板胜过形状相近的模板。游戏域另有拒识和笔画可辨性要求。后期 393 例完整扰动探针的八候选召回是 359/393，仅抖动探针为 315/320。这一上限属于固定候选协议。

来源：[八候选评估实现](../../tools/train_bq_parn_sparse.py) · [候选召回记录](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/parn64_3200/RESULTS.json) · [游戏诊断入口](../../src/main/java/com/astune/gyromancy/symbol/topo/TopoSparseDebugMatcher.java)

## 2　数据与可辨性审计

| 数据 | 规模 | 用途与边界 |
|---|---:|---|
| PM45 固定角度合成集 | 验证 80 个结构、2,880 例 | 六个角度和六档源分辨率。模型输入统一为 32×32，按标称角度决定 90° 规范化。 |
| S200 混合合成集 | 400 个结构、57,600 例 | 200 个原随机结构和 200 个符号化结构。320/80 个结构用于训练／验证，源分辨率为 16、24、32、48 px。训练角度六个区间各 7,680 例。 |
| S200 局部编辑库 | 400 个母模板、1,200 个派生模板 | 每个母模板三份派生稿，同家族保持同一划分。每份做两或三处编辑，涵盖移除短边、邻端相连、中段截断、增加平行线、打开闭合轮廓及圆角化。 |
| 局部编辑的输入与难负审计 | 38,400 个查询视图、1,600 个模板 | 按分辨率和角度做旋转重合、拓扑及当前视图可见性检查。通过的对照写入按视图的难负例白名单。 |
| 候选家族渲染与留出探针 | 1,575 个模板、151,200 个原始候选渲染 | 渲染清单为筛选池。后期评分使用另经审计的家族样本，本文主表使用完整扰动 393 例、仅抖动 320 例。两探针各有固定候选清单；长度影响另做同候选配对。 |
| 项目手绘模板的后训练集 | 70 个标签、73 份模板、10,840 个合成输入 | 从手绘模板渲染角度和笔画变化。用 60 个标签训练、10 个标签选步，再从同一预训练点用全部 70 个标签重训。早期反复使用的另一组合成诊断有 18 个标签、690 例。 |
| 历史游戏截图 | 去重与冲突排查后 387 例 | 155 个标注符文和 232 个 `none`，来自一次采集。按实际 24 模板评估时排除 2 张未注册的 `shape`，保留 153 个标注正例。 |

**矢量差异要在渲染后复核。** 局部编辑库在审计的规范位姿下没有精确重合。加入每 5° 的旋转渲染后，16、24、32 px 分别发现 410、37、3 对精确重合；16 px 包含 6 对跨划分重合。在 38,400 个输入视图中，输入审计还标出 1,277 个存在栅格歧义的视图。这解释了为什么只检查元数据或 90° 整转会低估歧义。按视图的白名单用于控制哪些同族对照能提供有效监督。画法、遮挡或笔宽造成的信息丢失仍然可能出现在白名单覆盖范围之外。

来源：[S200 数据清单审计](../../build/topo_vector_calibration_round11/corpus_pretrain_postrules_symbolic_S200/AUDIT.json) · [局部模板生成审计](../../build/topo_vector_calibration_round11/s200_local_template_variants_v1/AUDIT.json) · [难负例与旋转重合](../../build/topo_vector_calibration_round11/s200_edited_hard_negative_audit_v1/README.md) · [逐分辨率重合统计](../../build/topo_vector_calibration_round11/s200_edited_hard_negative_audit_v1/RESULTS.json) · [编辑视图审计](../../build/topo_vector_calibration_round11/s200_edited_pretrain_inputs_v1/AUDIT.json) · [家族渲染审计](../../build/topo_vector_calibration_round11/s200_family_corpus_v1/AUDIT.json) · [历史样本摘要](../../build/topo_real_clean/summary.txt)

## 3　模型路线与受控比较

### 3.1　32×32、极坐标频谱和显式角度

早期实验将输入缩到 32×32，用 BQ 比较多尺度空间特征，并尝试加入可缓存的极坐标频谱模板 token。PM45 原版在 45° 的训练结构上为 1,344/1,920（70.0%），在留出结构上为 187/480（39.0%），训练结构按四组 80 候选评估。这组结果同时表明角度拟合仍有空间，并提示未见结构的泛化损失，候选难度的差异也可能影响幅度。

| 在固定 PM45 框架下比较 | 45° Top-1 | 全部角度 Top-1 |
|---|---:|---:|
| 原版单 token | 187/480 | 2,087/2,880 |
| 径向分环 | 211/480 | 2,071/2,880 |
| 相对相位 | 203/480 | 2,051/2,880 |
| 33 个频率 token | 176/480 | 2,082/2,880 |
| 33 个 token 加频率标记 | 159/480 | 2,047/2,880 |
| 单 token 改为等比例裁剪补齐 | 204/480 | 2,153/2,880 |
| 等比例裁剪补齐加局部 C8 可转向分支 | 172/480 | 2,137/2,880 |

频谱分环改善了 45°，全角度收益没有同步出现。等比例预处理同时改变了包围框内的占比、插值和留白，45° 的配对结构簇区间跨零。该阶段的模型选步集只覆盖 16 px 下的 −30°、0°、10° 和 20°。45° 表格回应已知规范化下的排序能力，游戏端还要自行判断朝向。

随后曾比较粗角度候选的多次空间读取、直接角度标签监督，以及单角度和对称候选的少次读取。多角度汇总的实验用于测定显式对齐的潜力。直接监督角度的实验用于验证读角能力，避免将搜索多个角度得到的识别收益归因给单次角度预测。

来源：[PM45 实验维护记录](../../TOPO_MATCHER_MAINTENANCE.md) · [训练与未见结构诊断](../../build/topo_vector_calibration_round8/pm45_fit_vs_generalization/) · [直接角度监督实验](../../build/topo_vector_calibration_round8/angle360_spatial_moments/REPORT.md) · [双角度实验](../../build/topo_vector_calibration_round8/bq_angle360_dual/REPORT.md)

### 3.2　可逆形变与轮廓重建

BQ_TRAN 用全局旋转和可逆耦合变换组成连续坐标场，按模板条件改变采样位置。独立重建实验把查询采到 32×32，再与正确模板比较。最终匹配系统还要处理形变模型能否保留正负模板之间的差异。

| 实验问题 | 可核对结果 |
|---|---|
| 仅排序监督能否训练出稳定形变 | 早期 BQ_TRAN 在原合成验证为 330/11,520 Top-1。恢复候选排序损失、加入角度监督并采用 batch 256 的 400 步实验为 1,128/11,520。两轮同时改变了监督和训练设置。 |
| 更换特征算子能否改善独立重建 | 同为 400 步、batch 256 的已归档比较中，4×4 基线 soft Dice 为 0.482，离散 SimConv 为 0.478，接作者 RSESF 编码器的组表示版与相对组注意力版分别为 0.436 和 0.423。这个比较针对本任务的特征接入和场读取器。 |
| 四个方向如何选取 | 固定识别器，分别用学习到的置信度或实际像素 Dice 选重采样视图。后端排序由 8,864/11,520 提升到 10,678/11,520（92.7%）。结果对应旧随机合成库和 80 个候选。 |
| S200 上扩大容量是否有用 | 相同 S200 清单上，400 步 4×4 的 soft Dice 为 0.444。续训组在 1,600 步的 4×4 基线、加宽 4×4、8×8 分别为 0.466、0.463、0.455。这个结果支持更长优化有作用，单纯加宽或提高空间网格在该比较中没有额外收益。 |

全图重采样在结构简单、起始姿态合适时可以把输入拉回模板。当粗角度有误或内部笔画很小，同一个重叠目标也可能偏向对齐外轮廓。固定单对输入进一步优化场的检查中，复杂的 star 仍能继续纠正。因此目前能支持的是**单对拟合能力与模型跨输入预测能力不同**。边对应、前景假阳性惩罚、分阶段监督和限制局部应变等实验进一步说明，轮廓重叠与内部笔画位置需要分别观测。游戏期间观察到的 45° 偏好、笔画残缺仍高分、不同模板的分数基线不一致，均来自阶段性实测反馈，缺少统一的前瞻评测。旧四视图系统的缓存性能测试在 4 线程、24 个模板、32 px 输入、全部打分时给出约 248 ms 中位数，该数字属于历史 Python CPU 路径。

来源：[BQ_TRAN 排序实验](../../build/topo_vector_calibration_round10/bq_tran_rank_batch256/METRICS.json) · [4×4 重建基线](../../build/topo_vector_calibration_round10/bq_tran_reconstruct_quadrant_equal_data/METRICS.json) · [SimConv](../../build/topo_vector_calibration_round10/bq_tran_simconv_4x4/METRICS.json) · [RSESF 相对组读取](../../build/topo_vector_calibration_round10/bq_tran_rsesf_relative_400/METRICS.json) · [四视图选择](../../build/topo_vector_calibration_round10/bq_quadrant_pixel_overlap/METRICS.json) · [S200 续训组](../../build/topo_vector_calibration_round11/bq_s200_capacity_continue600_to1600/) · [固定单对场优化](../../build/topo_vector_calibration_round11/bq_fixed_pair_loss_landscape/) · [历史 CPU 测速](../../build/topo_vector_calibration_round11/bq_quadrant_posttrain/pixel_topk_audit/CPU_TIMING_24.json)

### 3.3　从重采样整图转向读取原生特征

后期首先在原始分辨率提取共享特征。查询前景居中填充为边长至少 32 的方形，保留原始像素尺度。每个候选选择一个 90° 档位，通过模板与查询的几何分支获得粗相似变换。模板锚点随后在查询特征图中做局部修正和双线性读取。最终评分汇总前景锚点与邻近背景锚点的匹配证据。stride 1/2 版本额外使用共享 CNN 的早期高分辨率特征，既保留空间读取，也减少整图液化造成的信息损失风险。

独立 PARN 使用居中填充的 84×84 输入、可变形特征和双相关注意力，随后用自己的关系评分器打分。混合版让 PARN 的可变形特征和相关操作服务于 BQ 的姿态估计及原生尺寸上的稀疏读取。两者的差值包含输入和后端等多项因素。下面三组 scratch 结果复用同一训练抽样序列、batch 256、前 400 步和固定候选，比较的是三个完整方案。

| 模型 | 训练池 998 例 | 完整扰动 393 例 | 仅抖动 320 例 |
|---|---:|---:|---:|
| 旧 BQ 稀疏读取参考 | — | 259 | 246 |
| 独立 PARN 读取参考 | — | 167 | 156 |
| BQ scratch，400 步 | 937 | 261 | **257** |
| PARN+BQ scratch，400 步 | 909 | 265 | 245 |
| BQ stride 1/2 scratch，400 步 | **944** | **280** | 255 |
| PARN+BQ scratch，续到 600 步 | — | 267 | 246 |
| BQ stride 1/2 scratch，续到 600 步 | — | 279 | **271** |

400 步时，相对普通 BQ，stride 1/2 在完整扰动有 40 例由错变对、21 例由对变错，在仅抖动有 25 例由错变对、27 例由对变错。续训 600 步改善仅抖动，完整扰动维持在同一水平。研究选用完整扰动成绩为 280/393 的第 400 步模型。独立 PARN 换上 BQ 后端后的收益与后端及训练一起发生；同层次 scratch 对照支持优先保留 BQ 的原生细节读取。

![三组 scratch 模型在固定候选上的学习曲线](scratch_learning_curves.png)

来源：[同训练序列比较](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/MATCHED_SCRATCH_COMPARISON.json) · [学习曲线数据](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/SCRATCH_LEARNING_CURVES.json) · [stride 1/2 续训结果](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_600/RESULTS.json) · [PARN+BQ 续训结果](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/parn_bq_scratch_600/RESULTS.json)

### 3.4　候选交互放在对齐阶段还是打分阶段

多模板交互指同一查询的一组候选可以互相影响。PARN 的双相关则发生在查询与单个候选的比较内部。上游候选交互让模板集合参与决定对齐，后端候选交互让差异笔画影响局部打分。动态密度读取由查询独立给出读取位置，再按候选位姿取得对应特征。

| 对照 | 在各自协议下观察到的结果 |
|---|---|
| 模板交互前移到形变分支 | 相同训练序列、参数数目和冻结评分器下，完整扰动排名由独立对齐的 265/393 到融合对齐的 267/393。 |
| 候选集合决定一次共享查询形变 | 31 例上，局部编辑位置误差中位数由 3.39 px 降到 2.62 px。完整扰动的组合排名由查询独立形变的 220/393 到 223/393，原参考为 266/393。 |
| 规则网格与动态密度读取 | 在相同的粗位姿方案下，完整扰动排名为 255/393 和 257/393。32 px、八候选、缓存模板的读取与打分中位数分别为 12.58 ms 和 11.75 ms。 |
| 对齐后的候选差异门控 | 在 384 个差异可见样本和估计位姿下，开关门控使平均正确分差从 1.35 到 3.78，排名从 356/384 到 357/384。 |
| 将差异门控用于固定四候选重排 | 70 模板、1,160 样本的诊断中，原排序为 790/1,160，加入局部重排为 817/1,160，同权重关闭门控为 809/1,160。 |

后端对识别的贡献用同一候选下的排名和困难样本分差衡量。运行效率则看模板缓存和候选数量增长的代价。历史测量的计时范围各异。独立 PARN 在八候选时的缓存全路径约 100 ms，动态密度的约 12 ms 只包括读取和打分。这些记录无法给出完整模型之间统一的延迟排名。

来源：[早期模板融合](../../build/topo_vector_calibration_round11/bq_early_template_fusion/matched120/RESULTS.json) · [共享查询形变](../../build/topo_vector_calibration_round11/bq_shared_query_warp/matched120/RESULTS.json) · [动态密度读取](../../build/topo_vector_calibration_round11/bq_query_density/kept120_pair_pose/RESULTS.json) · [候选差异门控](../../build/topo_vector_calibration_round11/bq_aligned_template_gate_200/RESULTS.json) · [固定四候选重排](../../build/topo_vector_calibration_round11/bq_aligned_template_rerank/RESULTS.json) · [独立 PARN 缓存测速](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/parn64_3200/RESULTS.json)

## 4　受控扰动与错误机制

| 干预 | 固定的部分 | 第 400 步 stride 1/2 的观察 |
|---|---|---|
| 改变长度 | 320 个同源样本及固定八候选 | 原角度加长度扰动由 238/320 降至 227/320，22 例由对变错。改成 0° 后由 231/320 降至 208/320，35 例由对变错。长度敏感在摆正后仍存在。 |
| 整体粗对齐误差 | 原图、CNN 特征、候选档位固定，重新取样和打分 | 角度加 −10° 或 +10° 后分别为 264/393、262/393，各有 29 例由对变错；旧 BQ 分别有 52 和 75 例由对变错。 |
| 整图旋转 | 原候选名单，原始栅格精确整转 | 重跑整个模型，90°、180°、270° 分别为 270、263、255/393。 |
| 原始像素的局部扭转 | 候选名单固定，局部区域覆盖墨迹中位数为 27% | 二值化并重跑前端后，±10° 为 279–284/393，约一半样本的二值像素完全相同。±20° 时为 267–272/393。 |

前述干预分别作用于几何、估角结果和输入像素，不能用同一组掉分来互相替代。局部测试在保留插值灰度、固定原位姿时，±10° 为 270–271/393。用游戏式二值输入后影响减小，重新估计整体位姿只挽回或损失少量样本。低分辨率栅格化在这里既能吞掉轻微扰动，也能吞掉某些用来区分近似模板的笔画。

免训练的几何规则提供了额外诊断。裁掉重复直段锚点得到 284/393；按方向进行一对一笔画匹配得到 285/393，并从按失败选出的 42 条局部扰动记录中找回 13 条。只比较前两名的独有笔画可得到 281/393；正确模板已排第二的 41 例中有 38 例无法产生明确的差异证据。圆方规则能够排除部分与输入明确冲突的候选，例如 #71450 的方框查询和 #67037 局部扭转后的圆形查询。但两例都转向了另一个同类的错误模板，严格阈值下总体仍为 280/393。规则能改善某个局部判断，与它改善最终精确匹配，是两个可独立检验的结果。

来源：[长度与估角干预](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/LENGTH_ANGLE_AUDIT.json) · [输入局部旋转](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/LOCAL_ROTATION_AUDIT.json) · [局部旋转错例图](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/LOCAL_ROTATION_FAILURES.png) · [逐例长度对照图](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/FULL_PERTURBATION_FAILURES.png) · [笔画匹配](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/STROKE_CORRESPONDENCE_AUDIT.json) · [独有笔画和角度备选](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/EXCLUSIVE_GEOMETRY_AND_QUADRANT_AUDIT.json) · [圆方筛选](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/OPEN_CONTOUR_SHAPE_GATE_AUDIT.json)

## 5　手绘模板后训练与游戏决定

最后一轮从 280/393 的检查点出发，冻结共享 CNN、姿态和读取坐标，只更新局部关系打分及汇总评分层。训练沿用手绘模板生成的旧合成集，batch 64，目标为八候选交叉熵加 0.5 倍二元交叉熵。选步阶段在 10 个留出标签的 320 例上由 197/320 提升至 216/320，按 Top-1、Top-3 和最早同分检查点选择第 80 步，再用全部 70 个标签重训 80 步。

| 评价条件 | 后训练前 | 后训练后 |
|---|---:|---:|
| 历史游戏正例，24 模板，Top-1 | 78/153（51.0%） | 84/153（54.9%） |
| 同一历史正例，Top-3 | 98/153 | 109/153 |
| 反复使用的留出手绘模板合成集，Top-1 | 381/690（55.2%） | 432/690（62.6%） |
| 原完整扰动，固定八候选，Top-1 | 280/393（71.2%） | 272/393（69.2%） |
| 原仅抖动，固定八候选，Top-1 | 255/320（79.7%） | 249/320（77.8%） |

导出包含模板编码和运行时打分两段。ONNX 与 PyTorch 的均衡对照涵盖多个输入边长和候选数量，选中档位一致，分数最大绝对误差约 \(1.15\times 10^{-5}\)。Java 测试覆盖全 24 模板及 45 px 原生输入。游戏调试留下了输入、采样点及模板预览，未形成带真值的独立新测试集。项目根据真人使用体验停止了这条模型路线，历史 Top-1 结论限于这一个采集会话；本轮游戏正例表也未设定可用于计算 `none` 误收率的固定决策阈值。

来源：[后训练配置及结果](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_round7_post/RESULTS.json) · [24 模板重算](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_round7_post/GAME_REGISTRY_RESULTS.json) · [导出一致性](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_round7_post/game_export/EXPORT.json) · [Java 运行时测试](../../src/test/java/com/astune/gyromancy/symbol/topo/TopoSparseDebugMatcherTest.java)

## 6　结论与证据边界

1. **特征提取的收益受输入和扰动条件影响。** 原生 stride 1/2 特征在同训练序列下改善完整扰动排名。不同前端需要连同输入适配和后端一起交代，尤其是独立 PARN 和混合实现的比较。
2. **候选交互的效果取决于它作用的环节。** 早期融合和共享形变的几何改进很少转化为排名提升。后端局部重排能利用模板差异并改善自己的固定四候选探针。两类收益来自不同评估集，支持分阶段解读。
3. **数据审计界定比较可以解释的错误。** 已看不见的笔画差异无法用于检验模型对该差异的判别。游戏能否使用还取决于跨会话识别、拒识、分数稳定性和 CPU 成本。现有记录以单次训练种子和多次查看的开发集为主，适合解释路线取舍。

## 7　复核入口与相关工作

| 复核对象 | 入口 |
|---|---|
| 生成与检查数据 | [家族渲染](../../tools/s200_family_corpus.py) · [局部模板变体](../../tools/build_s200_local_variants.py) · [难负例审计](../../tools/audit_s200_hard_negatives.py) |
| 受控的 400 步模型比较 | [训练入口](../../tools/train_bq_parn_sparse.py) · [第 400 步指标及抽样摘要](../../build/topo_vector_calibration_round11/bq_sparse_readout/coordinate_residual/bq_stride12_scratch_400/RESULTS.json) |
| 手绘模板后训练与游戏复核 | [后训练脚本](../../tools/train_bq_sparse_posttrain.py) · [导出和一致性脚本](../../tools/export_bq_sparse_game.py) |
| 历史对照与失败路线 | [维护记录](../../TOPO_MATCHER_MAINTENANCE.md) · [匹配器研究记录](../../topo_matcher_research.md) |

可微坐标采样与 Spatial Transformer Networks 属于同类技术背景。RSESF 的核心是以高斯导数和尺度空间约束构造旋转、尺度可转向滤波器。本文的实验将作者编码器接入自有形变头，结论限于这种接入。PARN 能用可变形特征和双相关注意力构建少样本度量。本文区分独立 PARN 与 PARN 特征接入 BQ 后端的两条实现。 [Spatial Transformer Networks](https://papers.nips.cc/paper/2015/hash/33ceb07bf4eeb3da587e268d663aba1a-Abstract.html) · [Rotation-Scale Equivariant Steerable Filters](https://proceedings.mlr.press/v227/yang24a.html) · [PARN](https://arxiv.org/abs/1909.04332)

## 8　研究定位与发表价值

手写字符单模板识别已有成熟先例，候选难度与训练划分会改变实验结论。本项目的候选贡献是一次面向实际输入限制的**架构实证比较**。它把保留笔画信息、对齐读取位置和利用候选差异分成三个决策，说明哪些改动带来排名收益，哪些主要改变了中间指标。易错副本和旋转审计为这一比较提供控制。发表价值取决于其他细粒度模板匹配的研究者能否据此选择前端、读取方式或候选交互位置。 [The Omniglot challenge](https://arxiv.org/abs/1902.03477) · [S200 难负例审计](../../build/topo_vector_calibration_round11/s200_edited_hard_negative_audit_v1/RESULTS.json)

现有证据足以支持技术报告。较有把握的对照包括原生细节在完整扰动下的相对收益，以及特定后端重排在固定候选上的改善。更广的结论，例如候选交互普遍优于独立打分，或某种结构在固定时延下更高效，超出了现有比较的共同协议。游戏采集可以说明应用动机和部署取舍。

报告中的实验链接指向本地 `build/` 产物。对外复核需要随文归档对应的模板和输入清单、划分、渲染配置、候选清单及逐例分数。
