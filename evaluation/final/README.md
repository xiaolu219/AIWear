# AIWear 自动化评测与性能验证报告

## 0. 评测摘要

| 评测维度 | 核心结果 |
|---|---|
| BGE 第二独立盲测 | Hit@1 96.00%，Hit@3 100.00%，MRR 0.9767，负例拒绝率 80.00% |
| BGE 第一独立盲测 | Hit@1 87.88%，Hit@3 100.00%，MRR 0.9394，负例拒绝率 100.00% |
| BGE 查询归一化回归 | Hit@1 81.25% → 93.75%，MRR 0.8438 → 0.9688 |
| CLIP 原图检索 | Hit@1 100%，Hit@3 100%，MRR 1.0000 |
| CLIP 变换鲁棒性 | resize_50 / jpeg_q45 / center_crop_75 全部 Hit@1 100% |
| CLIP 相似推荐 | 自身 Hit@1 100%，排除自身 Hit@1 58.33%，Hit@3 66.67% |
| Redis 用户隔离 | 4 场景通过率 100% |
| Java JWT 鉴权 | AUTH01-AUTH06 全部通过，伪造 userId 无效 |
| 上传闭环 | 9/9 通过，上传耗时 5133.30 ms |
| 编辑/合并闭环 | 9/9 通过，编辑约 24.41s，合并约 20.54s |
| 图片列表性能 | 20 并发 767.22 req/s，P95 49.62 ms |
| 文搜图吞吐平台 | 约 30 req/s（5 并发后） |
| 图搜图吞吐平台 | 约 4.25 req/s（5 并发附近） |

> **声明**：全部数据均为本地单机测试环境结果，不得解释为生产 SLA 或生产环境最大容量。

---

## 1. 评测目标与边界

### 评测覆盖范围

1. **检索准确性** — BGE 中文文搜图的 Hit@1 / Hit@3 / MRR / 负例拒绝率
2. **检索鲁棒性** — CLIP 对缩放、压缩、裁剪变换的不变性
3. **负例拒绝** — 困难负例（图库不存在的商品）的返回抑制能力
4. **用户数据隔离** — Redis / Python 层面对多用户图库的隔离验证
5. **JWT 鉴权** — Java 对外接口的 Token 校验与 userId 防伪
6. **业务闭环** — 上传 → 向量化 → 检索、编辑 → 合并 → 历史记录的完整链路
7. **性能与阶梯并发** — 普通 Java 接口与 AI 推理接口的吞吐、延迟与排队行为

### 评测边界

- 评测目标是**验证当前实现的正确性和稳定性**，不是证明生产环境最大容量
- 所有结果基于固定测试集和固定部署快照，不代表通用场景
- 性能数据为单机评测，不涉及分布式或多节点负载

---

## 2. 历史评测快照说明

部分上传、编辑、合并闭环结果生成于历史部署快照，当时对象存储使用**腾讯云 COS**。

历史 summary 中的 URL 示例：

```
https://aiwear-1406195251.cos.ap-shanghai.myqcloud.com/...
```

当前主分支已迁移至**阿里云 OSS**。本报告保留历史 COS 地址原样，不做替换。

> 历史地址只代表评测执行时的环境，保留是为了可追溯性。当前项目实际存储后端以 OSS 为准。

---

## 3. 评测资产

### 目录结构

```
evaluation/final/
├── scripts/       # 自动化评测与压测脚本（16 个）
├── cases/         # 固定测试用例 CSV
└── results/       # 评测汇总、失败明细及结果文件
```

### 脚本—用途表

| 脚本 | 用途 | 输出 |
|---|---|---|
| `eval_bge_blind_http.py` | BGE 第一阶段独立盲测（40 条） | summary / failures |
| `eval_bge_blind_v2_http.py` | BGE 第二冻结独立盲测（60 条） | summary / failures |
| `eval_bge_normalized_http.py` | 查询归一化回归验证（40 条） | summary / failures |
| `eval_bge_online_http.py` | BGE 线上 HTTP 回归评测（37 条） | summary / failures |
| `eval_bge_chinese_retrieval.py` | BGE 中文检索离线对照 | summary |
| `eval_clip_original_image_http.py` | CLIP 原图图搜图回归（10 张） | summary / failures |
| `eval_clip_transformed_image_http.py` | CLIP 图像变换鲁棒性（10×3 类） | summary / failures |
| `eval_clip_similar_image_http.py` | CLIP 相似服装推荐（12 张） | summary / failures |
| `eval_clip_user_isolation_http.py` | Redis/Python 用户隔离（4 场景） | summary / failures |
| `eval_java_jwt_image_search.py` | Java JWT 鉴权与 userId 防伪（6 场景） | summary / failures |
| `eval_upload_closed_loop.py` | 上传完整闭环（9 检查项） | summary / failures |
| `eval_edit_merge_closed_loop.py` | 编辑/合并闭环（9 检查项） | summary / failures |
| `bench_my_images_java.py` | `/api/file/my-images` 并发压测（20 并发） | summary |
| `bench_text_search_java.py` | 文搜图阶梯并发压测（1/5/10/20） | summary |
| `bench_image_search_java.py` | 图搜图阶梯并发压测（1/2/5/10） | summary |
| `eval_clip_english.py` | CLIP 英文查询对照 | summary |

### 固定测试数据集

| 文件 | 用途 |
|---|---|
| `aiwear_bge_blind_cases.csv` | 第一阶段 40 条盲测用例 |
| `aiwear_bge_blind_v2_60_cases.csv` | 第二阶段 60 条冻结用例（5 类） |
| `aiwear_bge_regression_44_cases.csv` | 回归测试用例 |
| `aiwear_clip_similar_12_cases.csv` | 12 张相似服装图片 |
| `aiwear_image_search_original_10_cases.csv` | 10 张原图检索 |
| `aiwear_text_search_cases.csv` | 文搜图通用用例 |

第二阶段 60 条冻结用例分为 5 类：

| 类型 | 数量 | 规则 |
|---|---|---|
| 精确属性 | 15 | Hit@1 |
| 语义改写 | 15 | Hit@3 |
| 相似干扰 | 10 | Hit@3 |
| 鲁棒性 | 10 | Hit@3 |
| 困难负例 | 10 | Empty |

---

## 4. 指标定义

| 指标 | 含义 |
|---|---|
| **Hit@1** | 正确图片出现在返回结果第 1 位的比例 |
| **Hit@3** | 正确图片出现在返回结果前 3 位的比例 |
| **MRR** | Mean Reciprocal Rank，所有正例排名倒数的平均值，衡量排序质量 |
| **负例拒绝率** | 对不应返回结果的查询（Empty 规则），正确返回空结果的比例 |
| **按规则通过率** | 逐用例按规则（Hit@1 / Hit@3 / Empty）判定的通过率 |
| **Average** | 平均响应时间（ms） |
| **P50** | 中位数响应时间（ms） |
| **P95** | 95 分位响应时间（ms），95% 的请求在此时间内完成 |
| **P99** | 99 分位响应时间（ms） |
| **Throughput** | 吞吐量（req/s），单位时间内完成的请求数 |
| **Error Rate** | 错误率，失败请求占比 |

---

## 5. BGE 中文文搜图

### 5.1 第一阶段独立盲测

> 来源：`results/blind_bge_http_summary.txt`，脚本：`eval_bge_blind_http.py`

| 项目 | 数值 |
|---|---|
| 图库规模 | 44 张 |
| 测试用例 | 40 条（正例 33，负例 7） |
| 正式 HTTP 请求 | 120 次 |
| **Hit@1** | **87.88%** |
| Hit@3 | 100.00% |
| MRR | 0.9394 |
| 负例拒绝率 | 100.00% |
| 按用例规则通过率 | 100.00% |
| HTTP 错误 | 0 |
| 平均响应 | 33.34 ms |
| P50 | 31.16 ms |
| P95 | 41.26 ms |
| P99 | 73.73 ms |

**分析**：Hit@1（87.88%）未达到当时 90% 的目标线，但按不同用例规则（Hit@1 / Hit@3 / Empty）计算的整体规则通过率为 100%。Hit@3 和负例拒绝率均表现良好。两者不应混淆。

### 5.2 查询归一化实验

> 来源：`results/normalized_bge_http_summary.txt`，脚本：`eval_bge_normalized_http.py`

| 指标 | 原始查询 | 归一化查询 | 提升 |
|---|---|---|---|
| Hit@1 | 81.25% | 93.75% | +12.50 个百分点 |
| Hit@3 | 87.50% | 100.00% | +12.50 个百分点 |
| MRR | 0.8438 | 0.9688 | +0.1250 |
| 负例拒绝率 | 100.00% | 100.00% | — |

**说明**：此 40 条测试集已参与过错误分析，因此本轮属于回归验证，不再称为独立盲测。结果表明，确定性查询归一化在该 40 条回归集上取得明显提升。

### 5.3 第二套冻结独立盲测

> 来源：`results/blind_v2_bge_http_summary.txt`，脚本：`eval_bge_blind_v2_http.py`

**固定条件**：

| 配置项 | 值 |
|---|---|
| 模型 | BAAI/bge-small-zh-v1.5 |
| 模式 | without_instruction |
| threshold | 0.57 |
| TopK | 10 |
| repeat | 3 |
| warmup | 2 |

**用例分布**：60 条（正例 50，负例 10），分为 5 类：精确属性(15)、语义改写(15)、相似干扰(10)、鲁棒性(10)、困难负例(10)。

| 项目 | 数值 |
|---|---|
| 正式 HTTP 请求 | 60 × 3 = **180 次** |
| **Hit@1** | **96.00%** |
| Hit@3 | 100.00% |
| **MRR** | **0.9767** |
| 负例拒绝率 | 80.00% |
| 按用例规则通过率 | 96.67% |
| HTTP 错误 | 0 |
| 平均响应 | 37.61 ms |
| P50 | 32.08 ms |
| P95 | 74.47 ms |
| P99 | 94.59 ms |

### 5.4 失败分析

> 来源：`results/blind_v2_bge_http_failures.csv`

本轮共 2 条失败用例，均为困难负例类型：

| case_id | 查询 | 类型 | 实际相似度 | 预期 | 原因 |
|---|---|---|---|---|---|
| V2-055 | 蓝色羽绒服 | 困难负例 | **0.5883** | Empty | 图库不存在羽绒服，相似度略高于 threshold=0.57 |
| V2-060 | 紫色西装套装 | 困难负例 | **0.5744** | Empty | 图库有粉色套装和米色西装，相似度略高于 threshold=0.57 |

**结论**：两个失败负例均位于 0.57 阈值附近，说明当前阈值在正例召回与困难负例拒绝之间存在权衡。提高阈值通常有助于抑制此类低置信度结果，但也可能损失部分正例召回，因此不应仅依据本轮盲测直接调整阈值。

**脚本原则**：不得根据盲测结果立即调整模型、阈值、TopK；应先进行失败分类，再决定优化方向。

---

## 6. CLIP 图搜图

### 6.1 原图回归

> 来源：`results/clip_original_http_summary.txt`，脚本：`eval_clip_original_image_http.py`

| 项目 | 数值 |
|---|---|
| 图库规模 | 44 张 |
| 测试图片 | 10 张 |
| 正式 HTTP 请求 | 30 次 |
| Hit@1 | 100.00% |
| Hit@3 | 100.00% |
| MRR | 1.0000 |
| HTTP 错误 | 0 |
| 平均响应 | 333.10 ms |
| P95 | 357.40 ms |

### 6.2 图像变换鲁棒性

> 来源：`results/clip_transformed_http_summary.txt`，脚本：`eval_clip_transformed_image_http.py`

自动生成三类图像变换：

| 变换类型 | 参数 | 样本数 |
|---|---|---|
| `resize_50` | 尺寸缩放到 50% | 10 |
| `jpeg_q45` | JPEG 质量压缩至 45 | 10 |
| `center_crop_75` | 中心裁剪至 75% | 10 |

**分变换结果**：

| 变换 | Hit@1 | Hit@3 | MRR |
|---|---|---|---|
| resize_50 | 100.00% | 100.00% | 1.0000 |
| jpeg_q45 | 100.00% | 100.00% | 1.0000 |
| center_crop_75 | 100.00% | 100.00% | 1.0000 |

| 整体项目 | 数值 |
|---|---|
| 总样本 | 30 |
| 整体 Hit@1 | 100.00% |
| 整体 Hit@3 | 100.00% |
| HTTP 错误 | 0 |
| P95 | 329.09 ms |

### 6.3 相似服装推荐

> 来源：`results/clip_similar_http_summary.txt`，脚本：`eval_clip_similar_image_http.py`

| 项目 | 数值 |
|---|---|
| 查询图片 | 12 张 |
| 正式 HTTP 请求 | 36 次 |
| 自身 Hit@1 | **100.00%** |
| 排除自身 Hit@1 | **58.33%** |
| 排除自身 Hit@3 | **66.67%** |
| 排除自身 MRR | 0.6863 |
| HTTP 错误 | 0 |
| 失败用例 | 4 |

**说明**：相似服装采用人工标签组，具有主观性。同图检索（原图回归）100% 准确率不能等价为相似服装推荐能力。后者衡量的是细粒度语义相似度，当前 CLIP 模型在此任务上仍有提升空间。

---

## 7. 用户隔离与 JWT

### 7.1 Redis / Python 用户隔离

> 来源：`results/clip_user_isolation_summary.txt`，脚本：`eval_clip_user_isolation_http.py`

| 项目 | 数值 |
|---|---|
| 用户 A | 10000001，图库 44 张 |
| 用户 B | 10000003，图库 2 张 |
| 测试场景 | 4 个 |
| 正式 HTTP 请求 | 12 次 |
| 隔离通过率 | **100.00%** |
| HTTP 错误 | 0 |
| P95 | 400.83 ms |

**说明**：这一层只验证 Python / Redis 层的用户数据隔离。JWT 鉴权和伪造 userId 防护通过 Java 对外接口单独验证。

### 7.2 Java JWT 鉴权与 userId 防伪

> 来源：`results/java_jwt_image_search_summary.txt`，脚本：`eval_java_jwt_image_search.py`

**6 个测试场景**：

| 场景 ID | 描述 | 预期 |
|---|---|---|
| AUTH01 | 有效 Token 获取本人图库 | 返回本人数据 |
| AUTH02 | 有效 Token + 本人原图图搜图 | 原图排第 1，全部结果属于本人 |
| AUTH03 | 有效 Token + 伪造 userId=10000003 | 忽略伪造 userId，仍按 JWT 用户检索 |
| AUTH04 | A Token + B 原图 + 伪造 B userId | 不得返回 B 的数据 |
| AUTH05 | 缺失 Token | 拒绝访问 |
| AUTH06 | 无效 Token | 拒绝访问 |

**核心验证**：客户端提交的 `userId` 无法覆盖 JWT 中解析的用户身份。

| 项目 | 数值 |
|---|---|
| 场景通过 | **6 / 6** |
| 通过率 | **100.00%** |
| 失败场景 | 0 |
| 平均响应 | 217.00 ms |

---

## 8. 业务闭环

### 8.1 上传闭环

> 来源：`results/upload_closed_loop_summary.txt`，脚本：`eval_upload_closed_loop.py`

**9 个检查点**：

| # | 检查项 | 内容 |
|---|---|---|
| 1 | Java 上传接口 | `/api/file/upload/image` 返回成功 |
| 2 | MySQL 落库 / my-images 可见 | 列表数量 +1，新 URL 可见 |
| 3 | COS 对象可访问 | HTTP GET 返回 200 + 有效内容 |
| 4 | Redis 用户集合新增 | `clip:user:{userId}:image_ids` +1 |
| 5 | Redis 主记录存在 | `clip:image:{imageId}` 描述非空 |
| 6 | CLIP 512 维向量有效 | 维度 512，L2 范数约 1 |
| 7 | BGE 512 维向量有效 | 维度 512，L2 范数约 1 |
| 8 | 新上传图片图搜图 Top1 | 原图图搜图命中新图片 |
| 9 | 生成描述文搜图 Top1 | 使用 Redis 描述文搜图命中新图片 |

**结果**：

| 项目 | 数值 |
|---|---|
| 图库变化 | 44 → 45 |
| Redis Set 变化 | 44 → 45 |
| 通过项 | **9 / 9** |
| 通过率 | **100.00%** |
| 上传耗时 | **5133.30 ms** |
| 接口平均耗时 | 1113.73 ms |

> **历史说明**：本轮上传 URL 为 `aiwear-1406195251.cos.ap-shanghai.myqcloud.com`（腾讯云 COS），按第 2 节"历史评测快照"处理。当前项目对象存储为阿里云 OSS。

### 8.2 编辑 / 合并闭环

> 来源：`results/edit_merge_closed_loop_summary.txt`，脚本：`eval_edit_merge_closed_loop.py`

**9 个检查点**：

| # | 检查项 |
|---|---|
| 1 | 编辑接口跨用户拒绝 |
| 2 | 合并接口跨用户拒绝 |
| 3 | 编辑接口返回 url 与 saveUrl |
| 4 | 合并接口返回 url 与 saveUrl |
| 5 | 编辑结果 saveUrl 可访问 |
| 6 | 合并结果 saveUrl 可访问 |
| 7 | 编辑历史记录落库（+1） |
| 8 | 合并历史记录落库（+1） |
| 9 | 原始图库数量保持不变 |

**结果**：

| 项目 | 数值 |
|---|---|
| 图库变化 | 45 → 45 |
| 通过项 | **9 / 9** |
| 通过率 | **100.00%** |
| 编辑耗时 | **24410.11 ms**（约 24.41s） |
| 合并耗时 | **20540.40 ms**（约 20.54s） |
| 全部接口平均耗时 | 4521.30 ms |

**结论**：功能闭环成立，但同步 AI 图片处理延迟较高（编辑约 24s、合并约 21s），后续适合异步任务化。本报告不声称已完成异步优化。

> **历史说明**：编辑/合并 saveUrl 同样位于腾讯云 COS，按第 2 节处理。

---

## 9. 性能与阶梯并发

> **全部数字为本地单机评测结果，不是生产容量。**

### 9.1 `/api/file/my-images`（图片列表）

> 来源：`results/my_images_benchmark_summary.txt`，脚本：`bench_my_images_java.py`

| 项目 | 数值 |
|---|---|
| 并发数 | 20 |
| 预热时间 | 10 秒 |
| 正式持续时间 | 120 秒 |
| 图库规模 | 45 张 |
| Samples | **92066** |
| Failures | 0 |
| Error % | 0.0000% |
| **Throughput** | **767.22 req/s** |
| Average | 26.06 ms |
| P50 (Median) | 23.91 ms |
| P90 | 42.72 ms |
| **P95** | **49.62 ms** |
| **P99** | **64.87 ms** |
| Max | 131.57 ms |

**说明**：这是 Java 普通业务接口，不经过 Python 模型推理，仅查询 MySQL 数据并返回。相对脚本记录的历史基线约 108 req/s，当前测试结果约为其 7.1 倍。

### 9.2 BGE 文搜图阶梯并发

> 来源：`results/text_search_benchmark_summary.txt`，脚本：`bench_text_search_java.py`

每阶段预热 5 秒，正式 30 秒。

| 并发 | Throughput | Average | P95 | Error |
|---|---|---|---|---|
| **1** | 25.43 req/s | 39.33 ms | 44.86 ms | 0% |
| **5** | **30.10 req/s** | 165.93 ms | 194.32 ms | 0% |
| **10** | 29.47 req/s | 338.96 ms | 392.78 ms | 0% |
| **20** | 29.87 req/s | 668.89 ms | 757.75 ms | 0% |

**结论**：当前单机链路约在 5 并发后出现明显吞吐平台（~30 req/s）；继续增加并发主要增加排队与尾延迟（P95 从 194ms 升至 758ms）。

> **注意**：未经充分证据指定 CPU、GIL、Flask worker、Redis、BGE 模型中的任何一个为唯一瓶颈。

### 9.3 CLIP 图搜图阶梯并发

> 来源：`results/image_search_benchmark_summary.txt`，脚本：`bench_image_search_java.py`

每阶段预热 3 秒，正式 20 秒。

| 并发 | Throughput | Average | P95 | Error |
|---|---|---|---|---|
| **1** | 3.00 req/s | 336.04 ms | 354.09 ms | 0% |
| **2** | 3.50 req/s | 574.95 ms | 644.08 ms | 0% |
| **5** | **4.25 req/s** | 1177.90 ms | 1338.10 ms | 0% |
| **10** | 4.05 req/s | 2397.73 ms | 2649.41 ms | 0% |

**结论**：约 5 并发附近进入吞吐平台（~4.25 req/s），10 并发时吞吐没有继续提高，但延迟显著增加（P95 从 1338ms 升至 2649ms）。

上述数据仅用于识别当前单机环境下的饱和趋势，不构成最大并发、最大 QPS 或生产容量结论。

### 9.4 三类接口比较

| 接口 | 链路 | 代表性本地单机结果 |
|---|---|---|
| 图片列表 (`/api/file/my-images`) | Java 业务链路 | **20 并发：767.22 req/s** |
| BGE 文搜图 | Java + Python + BGE 文本向量模型 | **约 30 req/s** 吞吐平台（5 并发后） |
| CLIP 图搜图 | Java + Python + CLIP 图像编码模型 | **约 4.25 req/s** 吞吐平台（5 并发附近） |

**说明**：当前本地端到端图搜图链路的代表性吞吐约为文搜图的 1/7。图搜图还包含图片传输、解码与图像编码等额外开销，但现有测试不足以量化各环节占比或定位唯一瓶颈。

---

## 10. 综合结论

1. **BGE 正例召回较好**：第二冻结盲测 Hit@1 96%，Hit@3 100%，MRR 0.9767。但困难负例中仍存在阈值附近误召回（蓝色羽绒服 0.5883、紫色西装套装 0.5744）。

2. **CLIP 对同图及图像变换具有高鲁棒性**：原图、缩放、压缩、裁剪均为 100% Hit@1。但细粒度相似服装推荐能力有限（排除自身 Hit@1 仅 58.33%）。

3. **Redis + JWT 两层隔离测试通过**：Python/Redis 层数据隔离 100%，Java JWT 鉴权 6/6 场景通过，客户端伪造 userId 无法覆盖 JWT 身份。

4. **上传 / 编辑 / 合并业务闭环成立**：上传闭环与编辑/合并闭环均为 9/9 通过，覆盖从 MySQL、Redis、对象存储到检索验证的完整链路。

5. **普通 Java 接口吞吐较高**（767 req/s），BGE / CLIP 推理链路存在明显单机吞吐平台（分别约 30 req/s 和 4.25 req/s）。

> 以上全部结论限定为：当前测试数据集、当前代码版本、当前本地/单机评测环境。

---

## 11. 已知问题与改进方向

基于已有评测证据：

1. 暂无图片删除接口，缺少 MySQL / 对象存储 / Redis 一致清理链路
2. 无效 JWT / 越权 HTTP 状态语义仍需规范
3. AI 图片编辑 / 合并同步调用约 20～24 秒，后续适合异步任务化
4. 相似服装推荐细粒度语义能力有限（排除自身 Hit@1 58.33%）
5. BGE 困难负例存在阈值附近误召回（0.57 附近 2 条误召回）
6. 当前性能结果仅为单机评测，不代表分布式或生产环境表现

---

## 12. 可追溯性与复现条件

当前仓库已经保留主要评测脚本、固定用例和汇总结果，可追溯评测设计与最终结论。但部分历史脚本仍依赖原评测环境中的绝对路径、运行时图库或辅助模块，因此尚不等同于 fresh clone 后零配置即可完整复跑。

### 资产关系

```
scripts/  ──读取──▶  cases/  ──执行──▶  results/
   │                                     │
   │  输出                               ├── *_summary.txt  指标汇总
   │                                     ├── *_failures.csv  失败明细
   │                                     └── *_results.csv   全量结果
```

### 脚本输出约定

不同类型脚本的输出形式略有差异。

功能 / 检索质量评测通常输出：

| 文件 | 内容 |
|---|---|
| `*_results.csv` | 全量逐用例结果（包含所有用例的详细字段） |
| `*_failures.csv` | 失败用例子集（passed=False 的行） |
| `*_summary.txt` | 指标汇总（Hit@1、MRR、延迟等） |

性能 benchmark 通常输出：

| 文件 | 内容 |
|---|---|
| `*_summary.txt` | 吞吐、延迟等汇总指标 |
| `*_requests.csv` | 逐请求明细（包含每个请求的响应时间） |

逐请求大型 requests 文件可以不提交 Git。

### 运行前置条件

- Java 后端运行于 `http://127.0.0.1:8081`
- Python AI 服务运行于 `http://127.0.0.1:5000`
- Redis 可访问，图库数据已导入
- 有效的 JWT Token（通过 `AIWEAR_TOKEN` 环境变量传入）
- `cases/` 中测试用例对应的图片在 Redis 中存在

### 已知复现依赖

以下依赖关系限制了在 fresh clone 后直接复跑所有脚本的可行性，后续可单独整理：

- 部分脚本使用 `/home/ubuntu/aiwear-eval` 绝对路径
- 部分脚本使用 `/opt/bite_wear/python` 作为 Python 路径
- `eval_bge_normalized_http.py` 依赖 `query_normalizer` 模块
- 部分 CLIP 评测依赖评测环境图库数据 / gallery 文件

### 关于大文件

原始大日志、逐请求压测明细（`*_requests.csv`）、模型文件不提交 Git。需要时可在评测环境生成。
