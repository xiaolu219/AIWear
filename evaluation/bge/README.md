# AIWear BGE 中文文搜图优化

归档日期：2026-08-03

## 一、改造目标

将原字符相似度文搜图升级为基于 BGE 中文描述向量的语义检索，
提升同义词、简称和语义改写场景下的召回效果，并降低无关查询误召回。

## 二、核心实现

- 使用 BAAI/bge-small-zh-v1.5 生成 512 维中文描述向量
- Redis 新增 descriptionEmbedding512
- 保存 descriptionEmbeddingModel 和 descriptionEmbeddingVersion
- 使用余弦相似度进行排序
- 生产过滤阈值为 0.57
- 文搜图 TopK 为 10
- CLIP embedding512 继续用于图搜图
- 历史图片通过回填脚本生成 BGE 向量
- 新上传图片自动生成 CLIP 与 BGE 两套向量
- 仅当候选记录全部缺失 BGE 向量时，降级为旧字符匹配

## 三、线上评测

测试集：
- 正例 31 条
- 负例 6 条
- 共 37 条
- 每条重复请求 3 次
- 共 111 次 HTTP 请求

指标：
- Hit@1：96.77%
- Hit@3：100.00%
- MRR：0.9839
- 负例拒绝率：100.00%
- HTTP 错误数：0
- 平均响应时间：22.30 ms
- P95：26.16 ms
- P99：55.63 ms

原字符匹配基线：
- Hit@1：90.32%
- Hit@3：96.77%
- MRR：0.9355
- 负例拒绝率：83.33%

## 四、生产位置

- Python 服务：/opt/bite_wear/python/server.py
- BGE 模块：/opt/bite_wear/python/bge_retrieval.py
- BGE 模型：/opt/bite_wear/python/models/bge-small-zh-v1.5
- 评测目录：/home/ubuntu/aiwear-eval
- systemd 服务：aiwear-python.service

## 五、回滚

使用 backups 目录中的上线前 server.py 替换生产 server.py，
删除生产目录中的 bge_retrieval.py 后重启 aiwear-python.service。

## 六、安全说明

归档不包含：
- API Key
- .env
- 数据库密码
- Redis 密码
- 模型权重
- 用户原始图片文件
