# Docker 镜像与资源盘点 / 清理建议（只读盘点，未执行任何删除）

> 盘点时间：2026-12-19 20:20（GMT+8）。命令均为只读：`docker system df`、`docker images -a`、`docker ps -a`、`docker volume ls`、`docker system df -v`、`docker buildx du`。
> **本文件仅为清单与建议；未执行 docker rmi / prune / volume rm，也未停止任何容器。等待确认后再动手。**

## 0. 总量概览（docker system df）

| 类型 | 总数 | 有容器/被引用 | 占用 | Docker 标称可回收 |
|---|---|---|---|---|
| 镜像 Images | 26 | 20（12 FastGPT 运行 + 2 薄层运行 + 6 RAGFlow 已停容器） | **19.25 GB** | **4.106 GB** |
| 容器 Containers | 20（14 Up：FastGPT 12 + kb 2；6 Exited：RAGFlow 栈） | 14 在跑 | 1.09 MB（可写层） | 315 kB |
| 数据卷 Volumes | 17 | 12 | **1.63 GB** | 71.71 MB（未挂载的 n8n/streamer 卷） |
| 构建缓存 Build Cache | 67 条记录 | 0 active | **3.248 GB** | **1.059 GB**（`docker builder prune` 默认口径） |

## 1. 全部镜像（26 个）与分类

### ① 正在用 / 知识库 Demo 依赖（15 个，**全部保留，不要删**）

| 镜像:标签 | 大小 | 创建 | 用途/证据 |
|---|---|---|---|
| ghcr.io/labring/fastgpt:v4.18.3 | 2.08GB | 2026-12-16 | fastgpt-app 运行中 |
| ghcr.io/labring/fastgpt-code-sandbox:v5.0.2 | 2.32GB | 2026-12-04 | fastgpt-code-sandbox 运行中 |
| docker.m.daocloud.io/library/mongo:8.3.17 | 1.17GB | 2026-12-02 | fastgpt-mongo 运行中 |
| ghcr.io/labring/fastgpt-pg:0.8.7-pg18 | 657MB | 2026-11-13 | fastgpt-pg 运行中 |
| ghcr.io/labring/fastgpt-plugin:v1.3.1 | 521MB | 2026-12-10 | fastgpt-plugin 运行中 |
| ghcr.io/rustfs/rustfs:1.0.4 | 419MB | 2026-10-26 | fastgpt-rustfs 运行中 |
| registry.cn-hangzhou.aliyuncs.com/labring/aiproxy:v0.8.1 | 351MB | 2026-12-04 | fastgpt-aiproxy 运行中 |
| sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/server:release-1.3.0 | 313MB | 2026-11-30 | fastgpt-opensandbox-server 运行中 |
| ghcr.io/labring/fastgpt-agent-volume-manager:v0.5.0 | 245MB | 2026-12-04 | fastgpt-volume-manager 运行中 |
| registry.cn-hangzhou.aliyuncs.com/fastgpt/redis:7.2-alpine | 59.8MB | 2025-10-03 | fastgpt-redis 运行中 |
| ghcr.io/labring/fastgpt-agent-sandbox-proxy:v0.5.0 | 15.1MB | 2026-12-04 | fastgpt-agent-sandbox-proxy 运行中 |
| docker.m.daocloud.io/library/postgres:18.7 | 710MB | 2026-12-16 | fastgpt-aiproxy-pg 运行中 |
| kb-qa-thin-layer-backend:latest | 1.55GB | 2026-12-19 20:13 | kb-backend 运行中（今晚重建的最新版） |
| kb-qa-thin-layer-frontend:latest | 73.8MB | 2026-12-19 02:22 | kb-frontend 运行中 |
| kb-lo-convert:7.x | 648MB | 2026-12-19 02:09 | 旧版 .doc→docx 转换器（无容器但 Demo 依赖：6/6 验证过，宿主机转换要用）；保留 |

### ② 备用可能再用（6 个，建议先留，**不删**）

RAGFlow 栈（6 容器均 Exited 19 小时，镜像仍关联容器故 docker 计为 active；留着一键恢复冒烟/后续对标）：

| 镜像:标签 | 大小 | 说明 |
|---|---|---|
| elasticsearch:8.11.3 | 2.1GB | RAGFlow 检索后端（停用中） |
| infiniflow/ragflow:v1.1.0 | 1.26GB | RAGFlow 主程序 |
| mysql:8.0.40 | 826MB | RAGFlow 元数据库 |
| apache/kvrocks:2.16.0 | 228MB | RAGFlow KV |
| pgsty/silo:RELEASE.2026-08-06T00-00-00Z | 216MB | RAGFlow 对象存储（minio 替代） |
| nats:2.14.2 | 24.8MB | RAGFlow 消息队列 |

> 若最终确定「不再做 RAGFlow 对照」，这 6 个镜像（约 **4.5GB 实际占用**）连同 Exited 容器可一起清掉；恢复只需重新 `docker compose up -d`（镜像可重新拉取，约几分钟）。当前建议保留。

### ③ 明显没用 / 可清理候选（5 个，待你确认）

| 镜像:标签 | 大小 | 创建 | 判定没用的理由 | 删了的影响 / 能否恢复 | 重建耗时 |
|---|---|---|---|---|---|
| agentmemory/memory-hub:latest | 2.01GB | 2026-08-03 | 4 个月前其它/早先 AgentMemory 插件镜像，当前 0 容器（-a 列表也没有容器用它），与知识库 Demo 无关 | 若以后不再用该插件无影响；需要时可从原 registry 重新 pull；若该镜像含本地构建层则重建需原构建脚本（注意：可能属于旧项目数据，删前请确认没有其它项目依赖） | 重新 pull 取决于网络，约 1–3 分钟 |
| ghcr.io/labring/fastgpt-agent-sandbox:v0.5.0 | 1.03GB | 2026-12-04 | FastGPT 官方 compose `prepull` profile 预拉的 Agent 沙箱运行时；当前 0 容器，问答/知识库流程不使用沙箱 | 不影响现在运行的对话问答与代码沙箱容器（code-sandbox 是另一镜像，仍在跑）；只有以后启用 FastGPT Agent/OpenSandbox 任务才需要，可重新拉回 | `docker pull ghcr.io/...` 约 1–2 分钟 |
| sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/egress:release-1.3.0 | 554MB | 2026-11-30 | 同上（OpenSandbox 出网代理镜像），0 容器 | 同上，不影响现有 Demo；可重 pull | 约 1 分钟 |
| sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/execd:release-1.3.0 | 204MB | 2026-11-30 | 同上（OpenSandbox execd），0 容器 | 同上；可重 pull | <1 分钟 |
| hello-world:latest | 25.9kB | 2026-03-24 | 之前测 Docker 的测试镜像，无用 | 无影响；`docker pull hello-world` 秒回 | 秒级 |

**删完 ③ 组 5 个镜像预计释放：Docker 官方口径 `reclaimable Images = 4.106 GB`**（与逐个 unique size 合计 2.012+0.915+0.440+0.204+0.000 ≈3.57GB 的差异来自共享层计算方式；实际以删完 `docker system df` 为准，预计 **3.5–4.1 GB**）。

## 2. 全部容器（20 个）

**运行中 14 个（不要动）**：`fastgpt-app`、`fastgpt-plugin`、`fastgpt-mongo`、`fastgpt-rustfs`、`fastgpt-pg`、`fastgpt-redis`、`fastgpt-aiproxy`、`fastgpt-code-sandbox`、`fastgpt-opensandbox-server`、`fastgpt-volume-manager`、`fastgpt-agent-sandbox-proxy`、`fastgpt-aiproxy-pg`（均 ghcr 镜像，Up 3h）；`kb-backend`（Up 2 min，kb-qa-thin-layer-backend）、`kb-frontend`（Up 31 min，kb-qa-thin-layer-frontend）。

**已停止 6 个（RAGFlow 栈，Exited 19 小时）**：`docker-ragflow-cpu-1`（infiniflow/ragflow:v1.1.0）、`docker-mysql-1`（mysql:8.0.40，Exit 0）、`docker-kvrocks-1`（apache/kvrocks:2.16.0）、`docker-nats-1`（nats:2.14.2）、`docker-es01-1`（elasticsearch:8.11.3，Exited 143 SIGTERM）、`docker-minio-1`（pgsty/silo）。可写层合计 < 0.5MB；**默认保留**（重建容易但 RAGFlow 的 MySQL/ES 数据在卷里）。若放弃 RAGFlow：`cd base-stacks/RAGFlow/docker && docker compose down -v` 会删容器+卷（见下）。

## 3. 数据卷（17 个，1.63GB）— 卷含数据，**默认都不建议删**

| 卷名 | 大小 | 链接 | 判断 |
|---|---|---|---|
| fastgpt-run_fastgpt-mongo / _pg / _aiproxy_pg / _rustfs / _redis | 226.2MB / 59.8MB / 70.7MB / 3.7MB / 2.4MB | 1 each | **正在用（FastGPT 底座数据/知识库），禁止删** |
| docker_mysql_data | **1.189 GB** | 1（RAGFlow stopped） | RAGFlow MySQL 数据（含 RAGFlow 账号/知识库配置）；**默认保留**；若确定放弃 RAGFlow 可随 `compose down -v` 清理，数据丢失需重跑配置流程 |
| docker_minio_data / docker_kvrocks_data / docker_esdata01 / docker_nats_data | 3.2MB / 2.3MB / 0.54MB / 2KB | 1 | RAGFlow 栈数据，同上 |
| streamer-investigator_pgdata | 66.02 MB | 0 | 旧项目（streamer-investigator）PG 数据，未挂载；可能含旧项目数据，默认不建议删；如确认废弃可省 66MB |
| n8n_data | 5.69 MB | 0 | 旧 n8n 数据（可能含凭证/工作流），默认不建议删 |
| 4 个匿名卷（33b8…、6c6b…、d372…、fb908…） | 0B–1.7kB | 0–1 | 体积极小，不清理不划算；`docker volume prune` 只会清掉未见容器的，Docker 标称可回收 71.71MB（主要来自 n8n/streamer） |

**卷的可清理建议（默认均不建议执行）**：若彻底放弃 RAGFlow → 可回收约 **1.20 GB**（`compose down -v`）；若确认 n8n / streamer-investigator 旧项目废弃 → 约 **71.7 MB**；二者都属「有数据」，请先备份/确认。正在用的 FastGPT 5 个卷 + 匿名卷（即使 0B）不要动。

## 4. 构建缓存（Build Cache，3.248 GB，67 条）

- 来源：18 小时前镜像构建的 pip/npm/apt 层缓存（约 2GB+，多为旧 Python 3.11 构建残留）+ 今晚重建后端产生的层（220MB、118MB、68.5MB、63MB 等）。
- **建议清理项**：`docker builder prune`（默认只清可回收部分）→ Docker 标称释放 **1.059 GB**；不影响任何运行中容器。代价：下次改 Dockerfile/requirements 构建时部分层重下（我们已完成构建，当前不需要再 build）。
- 想更彻底：`docker builder prune -a` → 最多释放 **3.25 GB**，代价是下次完整重建后端（pip/apt 缓存失效，约 1–2 分钟，镜像仍可用现有镜像不受影响）；不作为首选。

## 5. 汇总：确认后预计可释放

| 方案 | 操作 | 预计释放 | 风险/影响 | 建议 |
|---|---|---|---|---|
| **方案 A（推荐）** | 删 ③ 组 5 镜像 + `docker builder prune`（非 -a） | **≈ 4.1 GB + 1.06 GB = 5.2 GB** | 零运行影响；删的都是无容器镜像/可重建缓存；下次构建后端稍慢 | ✅ 推荐先做 |
| 方案 B | A + `docker builder prune -a`（全清缓存） | ≈ 7.3 GB | 下次重建后端需重下依赖（1–2 min） | 可选，若很缺磁盘 |
| 方案 C | B + 放弃 RAGFlow（down -v 删 6 镜像/6 容器/其 5 卷） | ≈ 7.3 + 4.5 + 1.2 ≈ **13 GB** | 失去 RAGFlow 现成环境与数据（账号/数据集），需重部署才能再对比 | ❌ 不建议现在；等确认不再做 RAGFlow 对标后再考虑 |
| 方案 D | C + 删 n8n/streamer 旧项目卷 | 再 +72 MB | 旧项目数据丢失 | ❌ 收益小不建议 |

**等你确认后我再执行**（你只需回「按方案 A 删」/指定要删的项；本文件不代表已删任何东西）。磁盘背景：C 盘此前剩约 56GB、D 盘约 239GB，当前 Docker 总占用约 24.1GB（镜像 19.25 + 卷 1.63 + 缓存 3.25）。

---

## 6. 执行记录（2026-12-19 20:22，用户确认「按方案 A」后执行）

- 已删除 5 个镜像（全部 Untagged + Deleted 成功）：`agentmemory/memory-hub:latest`、`ghcr.io/labring/fastgpt-agent-sandbox:v0.5.0`、`...opensandbox/egress:release-1.3.0`、`...opensandbox/execd:release-1.3.0`、`hello-world:latest`。
- 已执行 `docker builder prune -f`（未用 `-a`）：回收 **1.059 GB**（67 条 → 24 条缓存记录，剩余 2.189GB 为不可回收/共享层）。
- 未删除任何卷（仍 17 个 / 1.63GB）、未停止任何容器（仍 20 个：14 Up / 6 RAGFlow Exited）、RAGFlow 6 镜像全部保留。
- `docker system df` 对比：Images 26→21、19.25GB→**15.68GB（-3.57GB）**；Build Cache 3.248GB→**2.189GB（-1.059GB）**；**共释放 4.629 GB**（与 Docker 先前标称 4.106+1.059=5.165GB 的差为镜像共享层；实际 df 差值为准）。剩余镜像可回收 648.1MB = 保留的 `kb-lo-convert:7.x`（.doc 依赖）。
- 验证：`/api/health` ok（docs 1 / chunks 76 / rag_base_reachable true）；`5G+套餐月租多少钱？` → 「5G+套餐月租为88元。」hybrid 检索、引用 E1；演示入口 8080 正常。
