# AIWear — AI 服装检索与搭配平台

基于 Java + Python + Vue 构建的 AI 服装检索与搭配平台，融合 BGE 中文语义检索、CLIP 图像向量检索、DashScope 多模态模型与 Redis 用户图库，实现图片上传、文搜图、图搜图、相似服装推荐以及 AI 图片编辑与合并。

## 项目亮点

- **Java + Python AI 协同** — Spring Boot 负责认证、业务和文件管理，Flask 负责模型推理和向量检索
- **BGE 中文文搜图** — 使用 bge-small-zh-v1.5 编码中文查询，基于用户图库进行语义向量检索
- **CLIP 图搜图** — 使用 clip-vit-base-patch16 提取图片向量，通过余弦相似度完成图搜图和相似服装推荐
- **多模态 AI 能力** — 使用 qwen-vl-max 生成图片描述，并通过 DeepAgents + LangChain + DashScope 实现图片编辑与合并
- **用户图库隔离** — JWT userId + Redis 用户级图库索引，保证检索范围限定在当前用户图库
- **可量化评测** — 建立 evaluation 测试资产，覆盖语义检索、图像鲁棒性、用户隔离、业务闭环和单机性能

## 系统架构

```
┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│   Client     │────▶│  Controller  │────▶│   Service    │
└──────────────┘     └──────┬───────┘     └──────┬───────┘
       Vue                   │                    │
                         ┌───┴────┐          ┌────┴─────┐
                         │  JWT   │          │  MySQL    │
                         └────────┘          └──────────┘
                                                │     │
                    ┌───────────────────────────┘     │
                    │                                 │
             ┌──────┴───────┐               ┌─────────┴─────────┐
             │  Python AI   │               │      Redis       │
             │  Flask 服务  │               │  用户图库/向量索引 │
             └──────┬───────┘               └───────────────────┘
                    │
      ┌─────────────┼─────────────┬───────────────┐
      │             │             │               │
┌─────┴─────┐ ┌─────┴─────┐ ┌────┴────┐ ┌────────┴────────┐
│    BGE    │ │   CLIP    │ │qwen-vl │ │  DeepAgents +   │
│ 文搜图    │ │ 图搜图    │ │ 图片描述│ │  LangChain      │
└───────────┘ └───────────┘ └─────────┘ │  图片编辑/合并   │
                                         └───────────────────┘
```

## 技术栈

### Java 后端
| 分类 | 技术 |
|---|---|
| 语言 | Java 17 |
| 框架 | Spring Boot 3.2.0 |
| ORM | MyBatis-Plus 3.5.7 |
| 认证 | jjwt 0.11.5 |
| 存储 | Redis、MySQL、阿里云 OSS |

### Python AI 服务
| 分类 | 技术 |
|---|---|
| 框架 | Flask |
| 文搜图 | bge-small-zh-v1.5 |
| 图搜图 | clip-vit-base-patch16 |
| 图片描述 | qwen-vl-max |
| 图片编辑 | DeepAgents + LangChain + DashScope |
| 向量存储 | Redis |

### 前端
| 分类 | 技术 |
|---|---|
| 框架 | Vue |

## 核心业务

### 图片上传与向量化

```
Vue → Java 接收图片 → 本地临时保存
→ Python /api/validate-image → qwen-vl-max 生成描述 + qwen-plus 判断内容合法性
→ 阿里云 OSS → Python /api/upload-image
→ qwen-vl-max 生成检索描述 → CLIP 生成 512 维图像向量
→ BGE 生成 512 维描述向量 → Redis 保存 AI 检索数据
→ MySQL 保存图片业务元数据
```

- 上传阶段包含 AI 图片内容审核（qwen-vl-max + qwen-plus），未通过审核的图片将被拒绝
- 向量化阶段使用 qwen-vl-max + CLIP + BGE 三种模型
- Redis 保存向量与描述等 AI 检索数据
- MySQL 保存业务元数据

### 文搜图（BGE）

```
文本查询 → Java → Python POST /api/search-image（query）
→ BGE 编码中文查询 → 当前用户图库（BGE 描述向量）
→ 余弦相似度排序 → 返回 Top-K filePath / similarity
→ Java 根据 OSS URL 补充 fileName → Vue 展示
```

说明：Flask 使用统一接口 `/api/search-image`，通过 query / file 参数区分 BGE 文搜图和 CLIP 图搜图。

- 使用 BGE 中文语义检索，而非 CLIP
- 默认 TopK = 10，BGE threshold = 0.57
- 保留文本相似度降级路径（Legacy Fallback）

### 图搜图（CLIP）

```
查询图片 → Java → Python POST /api/search-image（file）
→ CLIP Image Encoder → 当前用户图库（CLIP 图像向量）
→ cosine similarity → 返回 filePath / similarity → Java 补充 fileName
```

- 使用 CLIP 图像向量与用户图库进行余弦相似度匹配
- 阈值 0.7，按相似度倒序返回

### 相似服装推荐

复用 CLIP 图搜图机制，排除查询图片自身，返回 Top-K 相似服装。

### AI 图片编辑与合并

- **Java 接口**：`POST /api/file/edit`、`POST /api/file/merge`
- **Python 内部接口**：`POST /api/skill/image`
- **Agent**：DeepAgents + LangChain
- **图像模型**：qwen-image-edit-plus
- 单图输入（file + instruction）执行 `edit_image_tool`，双图输入（file1 + file2 + instruction）执行 `merge_image_tool`
- 当前为同步调用，等待模型完成处理后返回结果

## Redis 数据结构

### clip:image:{imageId}

- **类型**：Redis String / JSON
- **核心字段**：
  - `userId` — 所属用户 ID
  - `imageId` — 图片唯一标识
  - `ossUrl` — OSS 存储地址
  - `description` — qwen-vl-max 生成的图片描述
  - `embedding512` — CLIP 512 维图像向量
  - `descriptionEmbedding512` — BGE 512 维描述向量
  - `descriptionEmbeddingModel` — BGE 模型名称
  - `descriptionEmbeddingVersion` — 向量版本号
- **作用**：保存单张图片的 CLIP 图像向量、BGE 描述向量和相关 AI 数据。

### clip:user:{userId}:image_ids

- **类型**：Redis Set
- **内容**：imageId 集合
- **作用**：当前用户图库索引。

> **注意**：文搜图和图搜图共用 `clip:user:{userId}:image_ids`，不存在独立的 BGE 用户索引。

## 鉴权与用户隔离

```
JWT → Java 提取 userId → 请求 Python 时携带 userId
→ Python 读取 clip:user:{userId}:image_ids
→ 加载当前用户 clip:image:{imageId}
→ 文搜图读取 descriptionEmbedding512
→ 图搜图读取 embedding512
```

基于 JWT userId 的用户图库隔离，确保检索范围限定在当前用户图库。

## 最终评测

以下为 `evaluation/final` 中记录的本地单机评测结果，用于开发环境功能与性能验证，不代表生产 SLA。

### 文搜图（BGE 独立盲测）

| 指标 | 结果 |
|---|---|
| 图库规模 | 44 张 |
| 测试用例 | 60 条（正例 50，负例 10） |
| HTTP 请求 | 180 次 |
| Hit@1 | 96.00% |
| Hit@3 | 100.00% |
| MRR | 0.9767 |
| 负例拒绝率 | 80.00% |
| P95 | 74.47 ms |
| HTTP 错误率 | 0% |

### 图搜图（CLIP）

| 测试类型 | 结果 |
|---|---|
| 10 张原图 Hit@1 | 100% |
| 10 张图片 × 缩放/压缩/裁剪 Hit@1 | 100% |
| 相似服装推荐（排除自身）Hit@1 | 58.33% |
| 相似服装推荐（排除自身）Hit@3 | 66.67% |

### 数据隔离与业务闭环

| 指标 | 结果 |
|---|---|
| Redis 用户隔离通过率 | 100% |
| Java JWT 鉴权与越权测试通过率 | 100% |
| 上传闭环 | 9/9 项通过 |
| 编辑与合并闭环 | 9/9 项通过 |

## 性能测试

| 场景 | 本地单机结果 |
|---|---|
| 图片列表 | 20 并发约 767.22 req/s，P95 49.62 ms |
| 文搜图 | 吞吐平台约 30 req/s |
| 图搜图 | 吞吐平台约 4.25 req/s |

说明：
- 图片列表为 Java 业务接口，不经过 Python 模型推理
- 文搜图 / 图搜图为 Java + Python + 模型推理端到端链路表现
- 以上为本地单机评测环境中的测量结果

## 项目结构

```
AIWear/
├── AIWear/             # Java Spring Boot 后端
├── AIWearPython/       # Python AI 服务
├── fronted/            # Vue 前端
├── deploy/             # 部署相关文件
├── evaluation/         # 自动化评测资产
├── README.md           # 项目说明文档
└── .gitignore
```

## 快速开始

### 环境要求

- Java 17
- Python 3.x
- MySQL
- Redis
- Node.js
- 阿里云 OSS
- DashScope（AI 模型服务）

### 配置说明

#### Python 环境变量

来源：`AIWearPython/.env.example`

| 变量名 | 说明 |
|---|---|
| `DASHSCOPE_API_KEY` | DashScope API 密钥 |
| `REDIS_HOST` | Redis 主机 |
| `REDIS_PORT` | Redis 端口 |
| `REDIS_DB` | Redis 数据库编号 |
| `REDIS_TIMEOUT_SECS` | Redis 连接超时（秒） |

#### Java application.yml 配置

来源：`AIWear/src/main/resources/application-example.yml`

| 配置项 | 说明 |
|---|---|
| `spring.datasource.*` | MySQL 数据源配置 |
| `spring.data.redis.*` | Redis 连接配置 |
| `jwt.*` | JWT 密钥与过期时间 |
| `aliyun.oss.*` | 阿里云 OSS 存储配置 |
| `mail.*` | 邮件服务配置 |
| `python.service.base-url` | Python AI 服务地址 |

> 注意：当前源码读取 `python.service.base-url`；配置时请以该 key 为准。

### 启动步骤

1. **MySQL** — 执行 `AIWear/init.sql` 初始化数据库
2. **Redis** — 启动 Redis 服务
3. **Java 后端** — 复制 `application-example.yml` 为 `application.yml`，再根据本地环境填写实际配置，运行 `AIWearApplication`
4. **Python AI 服务** — 在 `AIWearPython/` 下配置 `.env`，安装依赖后运行 `python server.py`
5. **Vue 前端** — 在 `fronted/` 下安装依赖，配置 `.env`，运行 `npm run dev`

## 部署

项目保留 Docker Compose 中间件部署示例，用于部署 MySQL、Redis 与 Nginx：

- `deploy/docker-compose-mid.example.yml` — 中间件编排示例
- `deploy/mysql/init/init.sql` — 数据库初始化脚本
- `deploy/nginx/conf/nginx.example.conf` — Nginx 配置模板

> 部署模板需根据实际环境调整密码、数据挂载目录及 Redis/Nginx 配置路径，不建议直接用于生产环境。

## 已知限制

1. 尚未实现图片删除接口及 MySQL / OSS / Redis 的统一清理链路
2. 无效 JWT 和越权操作的 HTTP 状态码仍有规范化空间
3. AI 图片编辑和合并当前为同步调用，单次约 20～24 秒
4. 相似服装推荐细粒度语义仍有提升空间

## Evaluation

完整评测报告请查阅 [evaluation/final/README.md](evaluation/final/README.md)，其中包含：

- 测试范围
- 检索质量指标（Hit@1、Hit@3、MRR）
- 鲁棒性测试结果
- 用户隔离验证
- 业务闭环测试
- 性能测试结果
