# 部署说明（README_DEPLOY）

## 0. 前置

- Docker Desktop（或 Linux Docker Engine）+ Docker Compose v2/v5。
- 外网可达：ghcr.io、Docker Hub/国内镜像源、硅基流动 API、对话模型 API。

## 1. 底座：FastGPT（独立部署，官方脚本生成）

```bash
cd base-stacks/fastgpt-run          # 已生成好的官方 compose（FastGPT v4.18.3 + pgvector）
# 如镜像源不可达：把 docker-compose.yml 中 ghcr.dockerproxy.net/ 改为 ghcr.io/
docker compose --profile prepull pull
docker compose up -d
docker compose ps                   # 12 容器 Up/healthy
# 访问 http://localhost:3000  （账号 root，初始密码见 install.sh 输出；首次登录需激活改密）
```

> 底座不混入薄层 compose，来源于官方 `https://doc.fastgpt.cn/deploy/install.sh` 非交互生成；仅自动随机化了密钥并替换了不可达的镜像前缀。

## 2. 自研薄层（本仓库代码）

```bash
cd deploy
cp .env.example .env                # 填入真实 LLM / Embedding / Rerank 配置（勿提交）
docker compose up -d --build        # backend:8000（容器内），frontend:8080（nginx）
```

- 浏览器访问 `http://localhost:8080`（前端 nginx，`/api/` 反代到 backend:8000）。
- 数据持久化：`deploy/data/`（SQLite、uploads、images）。
- 运行期密钥只来自 `.env`（env_file），不写入源码/前端/日志/仓库；`.env` 在 `.gitignore` 中。

### 不使用 Docker 的本机运行方式（已实测）

```bash
cd backend
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 前端若未构建：cd frontend && npm install && npm run build
# 打开 http://127.0.0.1:8000/
```

## 3. 环境变量（见 .env.example）

| 变量 | 说明 |
|---|---|
| LLM_BASE_URL / LLM_API_KEY / LLM_MODEL / LLM_TEMPERATURE / LLM_MAX_TOKENS | 对话模型（OpenAI 兼容 /chat/completions） |
| EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL / EMBEDDING_DIM | 向量模型（OpenAI 兼容 /embeddings，bge-m3 1024 维） |
| RERANK_BASE_URL / RERANK_API_KEY / RERANK_MODEL / RERANK_ENABLED | 重排模型（/rerank；失败自动降级 RRF 并在界面提示） |
| TOP_K / RERANK_TOP_N | 召回与重排保留条数 |
| RAG_PLATFORM / RAG_URL / RAG_API_KEY | 底座接入预留（当前仅健康检查探测 RAG_URL） |
| DATA_DIR | 数据目录（Compose 内为 /data） |

未配置 LLM 时：前端可启动、文档管理可用、问答返回 503 并明确提示「对话模型未配置」；未配置 Embedding 时：文档会标记 failed 且不留下切片。

## 4. 验证清单

```bash
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/settings/status
curl -X POST http://127.0.0.1:8000/api/documents/upload -F "files=@../evaluation/samples/星海通信2024年校园套餐知识库.docx"
curl -X POST http://127.0.0.1:8000/api/chat/ask -H "Content-Type: application/json" -d "{\"question\":\"青春卡月租多少钱？\"}"
```

## 5. 注意事项

- 薄层 Compose 配置已写但**尚未实际执行 `docker compose build` 验证**（本机验证使用的是 venv + uvicorn + 预构建 dist）。首次 build 若遇到 `requirements.txt` 在 Python 3.11-slim 下的 wheel 问题，可换 `python:3.12-slim` 或补装系统依赖。
- 本机验证用 Python 3.13；requirements.txt 由该环境 freeze 生成。
- 正式环境请替换所有示例密钥，并把 `LLM_*` / `EMBEDDING_*` 指向客户自有账号；不要把 `deploy/.env` 或 `base-stacks/fastgpt-run/docker-compose.yml`（含随机化的数据库密码与 root 初始密码）提交到公开仓库。

## 6. 附：两底座接入速查（本次实测，2026-12-19）

### FastGPT v4.18.3（独立部署，端口 3000）
- 登录：`GET /api/support/user/account/preLogin?username=root` 取预登录码 → `POST /api/support/user/account/loginByPassword`（body：username、password=SHA256(密码)、code=预登录码）→ 保存响应 cookie。
- 建 API Key：带 cookie `POST /api/support/openapi/create {"name":"thin-layer-demo"}`，返回 `fastgpt-…`（写入 `deploy/.env` 的 `RAG_API_KEY`）。
- 模型：`POST /api/core/ai/model/channel/create`（header `fastgpt-web-request: 1`，`channelType=system`, `type=1`, `base_url`, `key`, `models`）→ `POST /api/core/ai/model/create`（embedding / llm）。
- 知识库：`POST /api/core/dataset/create` → `POST /api/core/dataset/collection/create/localFile`（multipart：file + data JSON `{"datasetId","trainingType":"chunk","chunkSize":1000}`）→ 检索 `POST /api/core/dataset/search`。

### RAGFlow v1.1.0（`base-stacks/RAGFlow/docker`，用时启动）
```bash
cd base-stacks/RAGFlow/docker      # 已克隆 tag v1.1.0；.env 已改 MYSQL_PORT=13306
docker compose up -d               # UI http://localhost:80；API http://localhost:9380
docker compose stop                # 冒烟完成后已停止以释放 5.3 GiB 内存
```
- 令牌：`POST /api/v1/users`（注册）→ `POST /api/v1/auth/login`（返回头 `Authorization`）。
- 模型：`PUT /api/v1/providers {"provider_name":"siliconflow"}` → `POST /api/v1/providers/SILICONFLOW/instances` → `PATCH /api/v1/models/default`（embedding / rerank）。
- 入库与检索：`POST /api/v1/datasets` → `POST /api/v1/datasets/{id}/documents` → `POST /api/v1/datasets/{id}/chunks` → `POST /api/v1/retrieval`。


---

## 7. 最终部署实测（2026-12-19 傍晚，从零验证通过）

### 7.1 一键启动（薄层 Compose，实测）

```bash
# 0) 底座 FastGPT（宿主机 Docker，12 容器，端口 3000）
cd base-stacks/fastgpt-run && docker compose up -d
# 1) 薄层：deploy/.env 已含真实配置（RAG_HYBRID_ENABLED=true, RAG_DATASET_ID, RAG_API_KEY, LLM_*, EMBEDDING_*, RERANK_*）
cd ../../deploy
docker compose build          # 实测成功：backend 1.55GB (python:3.12-slim-bookworm，apt 走清华源，pip 走清华源)；frontend 73.8MB
docker compose up -d          # kb-backend 8001→8000；kb-frontend 8080→80；卷 ./data:/data
curl http://localhost:8080/api/health   # {"status":"ok",...,"rag_base_reachable":true}
# 演示入口：http://localhost:8080
```

- 镜像/容器：`kb-qa-thin-layer-backend:latest`、`kb-qa-thin-layer-frontend:latest`；构建日志 `logs/compose_build_final_20261219.log`，启动日志 `logs/compose_up_20261219.log`、`logs/kb-backend_compose_20261219.log`。
- 构建要点（踩坑记录）：①基础镜像 Python 3.11 与 `requirements.txt` 中 `networkx==3.7`（要求 ≥3.12）冲突 → 改 **python:3.12-slim-bookworm**（仍满足「Python 3.11+」）；②`deb.debian.org/aliyun` 索引在本网络不稳 → apt 源改 **mirrors.tuna.tsinghua.edu.cn** 并加 `Acquire::Retries=5`；③pip 使用清华源。
- **从零验证结果**：清空旧镜像 + 全新空数据卷 `deploy/data` 启动；健康检查 200；演示页 200；上传真实文档 40.6 s 到 ready（76 切片、FastGPT 76 条全部索引 indexAmount=76、探针检索通过）；5 题复测 **5/5 通过**（`evaluation/results/compose_5q_retest.json`）；全流程彩排 97.1 s（`evaluation/results/demo_rehearsal.json`、`docs/DEMO_SCRIPT.md`）。

### 7.2 混合架构配置要求（务必阅读）

- `RAG_HYBRID_ENABLED=true` 时：入库会把薄层切片经 `POST /api/core/dataset/data/pushData` 写入 `RAG_DATASET_ID` 指定的 FastGPT 数据集；问答检索走 `POST /api/core/dataset/search`（mixedRecall，embeddingWeight 0.5，rerank 关）。
- **一文档一独立 FastGPT 集合**（`collection/create/text` 建集合→删占位→pushData）；集合 id 与 dataId 映射存在薄层 SQLite `fastgpt_map`。
- **GC 开关与安全边界**：集合清理由 `RAG_HYBRID_GC=true` 显式开启（默认关闭），且只清理名称以「·6位十六进制」结尾（本程序命名格式）的集合；客户在同一数据集里的其它集合不会被删。单元测试 fixture 强制 `RAG_HYBRID_ENABLED=false / RAG_HYBRID_GC=false`，`pytest` 不会触碰 FastGPT（已验证 21 passed 前后集合数 1→1）。
- **FastGPT OSS 版不支持检索 filter**（`scope.filter.collectionIds` 返回 400），因此：删除文档会删数据 + 删集合；每次灌入自动 GC 清理该数据集里未被当前映射引用的旧集合。**`RAG_DATASET_ID` 必须是本项目专用数据集**，不要混用客户其它知识库！
- 入库状态 `ready` 的门禁：76 条数据全部落库 + `collection/detail.indexAmount == 切片数` + errorCount=0 + 5 条跨切片探针检索命中，才标记 `ready`；否则 `failed` 并写原因（不会「刚 push 就宣称可用」）。
- FastGPT 侧准备（一次性）：OpenAPI Key（`/api/support/openapi/create`），创建指向 Embedding（BAAI/bge-m3）与对话模型（gpt-6-sol）的渠道/模型，建一个专用数据集，把 dataset id 写入 `.env` 的 `RAG_DATASET_ID`、Key 写入 `RAG_API_KEY`。详见 `docs/SELECTION_REPORT.md` 第 3 节。
- **旧版 .doc**：`kb-backend` 容器内没有 docker CLI，无法再调 `kb-lo-convert` 转换器；容器形态下上传 .doc 会明确失败（错误信息含「未找到 docker 命令」）。需要用 .doc 时：①宿主机 venv 运行薄层（`backend/.venv/Scripts/python -m uvicorn ...`，可调用本机 Docker 的 kb-lo-convert）；或②给 backend 挂载 docker socket（`- /var/run/docker.sock:/var/run/docker.sock`，有安全风险，不建议生产）。6/6 .doc 转换+入库验证见 `evaluation/results/doc_convert_results.json`。

### 7.3 两档部署成本（实测口径，详见 docs/COST_ESTIMATE.md）

| 档位 | 实测内存（空载） | 其他实测 | 规格建议 |
|---|---|---|---|
| 轻量版（FastGPT v4.18.3 + 薄层 Compose） | FastGPT 栈 **2561 MiB**（15 次 docker stats 峰值同值；检索 CPU 合计峰值 52.9%）；薄层后端约 0.3–0.5 GiB | 镜像：FastGPT 约 12.6GB + 薄层 1.55GB+0.07GB + 可选 LibreOffice 转换器 0.65GB | **生产建议 4 核 8 GB、≥50GB 系统盘 + 数据盘**（2 核 4 GB 仅够 FastGPT 单栈勉强演示，不含余量；当前测试机 VM 8C/16.8GB 流畅） |
| 深度解析版（RAGFlow v1.1.0 + 薄层） | RAGFlow 栈 **5305 MiB**（ES 单容器 4.26 GiB，上限 7.5 GiB） | 镜像另增约 4.5GB；需改 MYSQL_PORT=13306 避让；12 题冒烟 9/12（不比 FastGPT 混合架构优） | **4 核 16 GB 起、≥80 GB 磁盘**（官方最低 4C16GB/50GB；本机 8C/16.8GB 可跑但余量小） |

**费用责任**：服务器/磁盘/带宽由客户采购承担；**大模型 API 费用由客户承担，且需客户提供自有 LLM / Embedding / Rerank Key**（当前 `.env` 用的是环境临时 Key 与硅基流动免费档，免费档有限流，正式使用须换客户额度并询实时价）；Embedding/Rerank 目前免费档、OCR 本地免费；正式报价仍为待询价项，不编造单价。
