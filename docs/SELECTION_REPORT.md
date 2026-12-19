# 第 0 阶段选型实测报告（SELECTION_REPORT）· v2

> 更新于 2026-12-19 02:00（GMT+8）。所有数字来自本次真实执行产物（`evaluation/results/`、`logs/`），未测项明确标注。测试文档为 1 份真实客户材料 + 36 份 B 档合成变体 + 20 份 C 档拟真抽样。

## 1. 结论摘要：FastGPT 是否够用？

**回答：作为「底座平台」够用（可部署、可配置模型、OpenAPI 混合检索可用、资源占用轻）；作为「文档解析器」不够用（对这份真实材料缺 OCR、表格转换丢单元格）；不需要因此升级到 RAGFlow——RAGFlow 在同一材料上同样没有 OCR，且资源与复杂度显著更高。**

| 判定项 | 证据 | 结论 |
|---|---|---|
| 能否部署 | FastGPT v4.18.3 官方模板 12 容器 healthy，空载约 **2.56 GiB**；RAGFlow v1.1.0 官方模板 6 容器，空载约 **5.3 GiB**（Elasticsearch 单容器 4.26 GiB / 上限 7.5 GiB） | 两者均可部署；FastGPT 更轻（约 1/2 内存） |
| 原生解析够不够 | 同一份真实 DOCX：FastGPT 原生长传 → 图片只保留 markdown 链接（**无 OCR**），且 **5G+ 资费表行丢了一个单元格（师生集团网通话 600 分钟丢失/错位）**，文件名 sourceName 出现 UTF-8 乱码；RAGFlow 原生 general 解析 → 表格转为 HTML 保真（600 分钟保留）、但图片同样未产出 OCR 文本 | **两者原生解析都不满足任务书对图片 OCR 的要求**；FastGPT 还有表格错位的额外问题 |
| 换用底座检索后答案质量 | 统一模型 + 同一套薄层严格校验，只替换检索来源，真实文档 15 题：自研检索与 FastGPT 检索 **9 题结果一致**；FastGPT 检索导致 **3 题原本能答的变成拒答**（2 道依赖 OCR 的图片题、1 道依赖被丢单元格的表格题）；内部矛盾题表现因模型随机性在两轮里正反都有 | FastGPT 原生解析不补强时，**答案质量低于薄层自解析 + 自研混合检索**；差距全部来自解析而非检索 API |
| RAGFlow 能否救场 | RAGFlow 同材料 12 题冒烟 **9/12**：2 道图片 OCR 题同样拒答（无 OCR 文本）；表格题答对（HTML 表保真）；检索均耗时约 204 ms | RAGFlow **未解决** FastGPT 失败案例里最关键的 2 道 OCR 题 → 按决策规则**不满足升级条件** |
| 资源/复杂度税 | FastGPT 12 容器约 2.56 GiB；RAGFlow 6 容器约 5.3 GiB 且 ES 内存上限 7.5 GiB、需改端口避让宿主机 MySQL、镜像额外约 4.5 GB | FastGPT 复杂度税更低 |
| 薄层补强效果 | B 档 36 变体：薄层解析入库 36/36；同批 22 题在修复两处缺陷后 **22/22 通过**（含 OCR 海报 10 题、跨年同校 2 题）；C 档 20 份 23.3 s 完成（旧版 .doc 6 份明确失败） | 薄层解析（含 RapidOCR）补强后覆盖底座短板，**补强成本已在本次实测内消化** |

**最终选型：保留 FastGPT 为底座主线；不升级 RAGFlow（同批失败案例未被其解决，且更重）。文档解析、OCR、问答校验继续由自研薄层承担，把底座当「可配置模型与知识库的页面化平台 + 可选检索源」；若客户要求底座原生接管解析，则需给 FastGPT 外挂 OCR 并修复其 DOCX 表格转换（或导入薄层预处理后的文本/QA 对），这是下一步选项而非本次已完成项。**

## 2. 测试环境（实测）

| 项 | 值 |
|---|---|
| 宿主机 | Intel Ultra 5 225H，14 逻辑核；31.5 GB RAM；C 盘剩 56 GB / D 盘剩 239 GB |
| Docker | Server 29.10.2，Compose v5.8.1，Docker Desktop（Windows），VM 配额 **8 CPU / 16.77 GB RAM** |
| 模型（统一业务条件） | 对话：`gpt-6-sol`（OpenAI 兼容接口，temperature=0）；Embedding：硅基流动 `BAAI/bge-m3`（1024 维）；Rerank：`BAAI/bge-reranker-v2-m3`（自研路径启用；FastGPT 检索 `rerank.enabled=false`，已如实记为差异项） |
| OCR | RapidOCR（onnxruntime，本机 CPU），两底座原生均未产出 OCR |

## 3. 底座部署实测

### 3.1 FastGPT v4.18.3（Apache 2.0 + 附加条款，`base-stacks/FastGPT/LICENSE` 已核）

- 官方 `install.sh` 非交互生成 `base-stacks/fastgpt-run/docker-compose.yml`（pgvector 向量库）；镜像前缀 `ghcr.dockerproxy.net` TLS 超时 → 改为 `ghcr.io`；12 容器 healthy，UI `http://localhost:3000`。
- **控制台/API 接入（本次新完成）**：v4.18.3 登录路径为 `preLogin`(GET) + `loginByPassword`(POST，密码 SHA-256 + 预登录码)；登录后 `POST /api/support/openapi/create` 创建 API Key；再经内部 API：
  - `POST /api/core/ai/model/channel/create`（`channelType=system`）新建渠道：siliconflow（type=1, base_url `https://api.siliconflow.cn/v1`, models `BAAI/bge-m3`、`BAAI/bge-reranker-v2-m3`）、midlight-llm（`https://cc.midlight.top/v1`, `gpt-6-sol`）；
  - `POST /api/core/ai/model/create` 建 embedding 模型与 llm 模型；
  - `POST /api/core/dataset/create` 建知识库（vectorModelId + agentModelId）；`POST /api/core/dataset/collection/create/localFile` 上传真实 DOCX（trainingType=chunk, chunkSize=1000，FastGPT 自行解析切片）；
  - 检索：`POST /api/core/dataset/search`（`mixedRecall`, embeddingWeight=0.5, rerank=false, topk=5）。
- 说明：`/api/core/ai/model/channel/list` 返回「商业版专属」错误，但创建渠道/模型/知识库/检索均可用；全部配置仅存于底座自身 MongoDB/PG，不改底座源码。

### 3.2 RAGFlow v1.1.0 限时冒烟（约 20 分钟完成部署+入库+12 题，未触发 2 小时止损）

- 仓库 `base-stacks/RAGFlow`（tag `v1.1.0`），镜像 `infiniflow/ragflow:v1.1.0`、elasticsearch:8.11.3、mysql:8.0.40、kvrocks:2.16.0、nats:2.14.2、pgsty/silo。
- **部署障碍 1 处**：默认 `MYSQL_PORT=3306` 与宿主机 MySQL 冲突 → 改 `.env` `MYSQL_PORT=13306` 后 6 容器全部 healthy/up；UI `http://localhost:80`，API `http://localhost:9380`（`/api/v1/system/version` = v1.1.0）。
- **模型配置**：`POST /api/v1/users` 注册 → `POST /api/v1/auth/login`（令牌在响应头 Authorization）→ `PUT /api/v1/providers` 添加 `siliconflow` → `POST /api/v1/providers/SILICONFLOW/instances`（api_key）→ `PATCH /api/v1/models/default` 设 embedding=`BAAI/bge-m3`、rerank=`BAAI/bge-reranker-v2-m3`。
- **入库**：`POST /api/v1/datasets`（embedding 走租户默认，parse_type=1, parser_id=general）→ 上传同一真实 DOCX → `POST /api/v1/datasets/{id}/chunks` 触发解析；结果 `COMPLETED`，**16 chunks / 4853 tokens**。
- **检索**：`POST /api/v1/retrieval`（knn_top_k=5, similarity_threshold=0.1, keyword=true）。
- 冒烟完成后已 `docker compose stop` 释放内存（恢复命令：`cd base-stacks/RAGFlow/docker && docker compose up -d`）。

### 3.3 资源实测（`docker stats --no-stream` 全量快照，明细见 JSON）

| 栈 | 空载内存 | 测试期间峰值内存（容器合计） | CPU 合计峰值 | 镜像/磁盘 |
|---|---|---|---|---|
| FastGPT v4.18.3（12 容器） | **2561 MiB** | **2561 MiB**（15 次采样） | **52.9%**（单容器混合检索时） | 镜像约 12.6 GB（含可选 sandbox 镜像） |
| RAGFlow v1.1.0（6 容器） | **5305 MiB**（ES 4.26 GiB） | **5312 MiB** | 9.5% | 新增镜像约 4.5 GB |
| 薄层后端（口径外，裸进程） | 约 0.3–0.5 GiB（C 档入库峰值 RSS 258.7 MiB） | — | — | 数据目录 C 档 24.8 MiB |

> 两栈未同时运行（顺序测试，符合任务书口径）。RAGFlow 稳态已占 5.3 GiB，其 ES 容器内存上限 7.5 GiB，在 16.8 GB 的 Docker VM 里余量明显小于 FastGPT；FastGPT 栈在 15 题检索中 CPU 峰值 52.9%（合计）但无 OOM。

## 4. A 档：真实客户文档（薄层 + 两个底座分别入库）

文档：《示例院校培训材料.docx》（1.50 MB，173 段 / 3 表 / 5 图）。副本：`evaluation/customer_samples/`。

| 路径 | 解析/切片结果 | 备注 |
|---|---|---|
| 薄层自带解析 | **76 切片**：qa 44（编号 34 + 冒号 10）、text 24、table 3、ocr 5 | 三层 QA 模式全部生效；表格保留表头-行；5 张图真实 OCR（2 张高置信、3 张低置信已警告）；2018 级公寓用品表小字规格识别含噪声（经放大原图核对，原文印的即 `200*150GM`、`195*105GM`，并非 OCR 把 CM 读成 GM；OCR 噪声为 `2.5K/条` 漏 g、`1项` 等，见第 17 节） |
| FastGPT 原生解析 | 传 1 篇 collection（chunkSize=1000），查询可见 12+ chunk，图片以 `![宣传图](http://…)` 形式存在、**无 OCR 文本** | 资费表行 `5G+ 88元 … 800分钟/月 … 12个月 快乐包` **丢失「师生集团网通话 700分钟」单元格**；sourceName 为乱码 |
| RAGFlow 原生解析 | **16 chunks / 4853 tokens**（含 table 类型 chunk） | 表格以 HTML `<table>` 保真保留全部单元格；图片未产出 OCR 文本 |

### 4.1 薄层真实文档 15 题实测（同一批题，多轮）

- 首轮 `run_20261219_010816`（`real_doc_run.json`）：自动 14/15，唯一失败为「四选一」vs「1种」的字面匹配（人工复核 pass）。
- 修复检索索引后的复测 `run_20261219_015218`（`real_doc_run_after_fixes.json`）：**自动 13/15**，失败 2 题：①同上「四选一」字面判定；②「公寓一共有几栋楼，男生公寓几栋？」——模型未指出 8 vs 5+4 矛盾而作答（本次应拒答）。
- **不稳定性（重要）**：同一题在同一配置下多轮结果会变——内部矛盾题首轮 2/2 正确拒答；双检索对照那一轮的"自研"路径 2 题都作答；复测轮 1 拒答 1 作答。说明「同一文档内的数字矛盾」目前靠模型推理发现，**不是确定性保证**；服务端 conflict 算法只在跨年份/版本口径生效。对策：为内部算术一致性增加确定性规则校验（列入遗留 TODO）。

### 4.2 自研混合检索 vs FastGPT 底座检索：15 题逐题对照

口径：统一模型 + 同一套严格校验，仅替换检索证据；FastGPT 检索 `mixedRecall(0.5)`、topk=5、无 rerank；自研 = BM25(jieba)+bge-m3+RRF+bge-reranker(TOP5)。原始文件 `evaluation/results/rag_compare.json`。

| # | 类别 | 问题 | 自研混合检索（薄层） | FastGPT 底座检索（同校验） | 差异判定 |
|---|---|---|---|---|---|
| 1 | 精确数字 | 5G+套餐月租多少钱？ | 5G+套餐月租为88元。 | 5G+套餐月租为88元。 | 一致 |
| 2 | 精确数字 | 示例奖学金多少钱？ | 示例奖学金800元。 | 示例奖学金800元。 | 一致 |
| 3 | 精确数字 | 新生报到时间是哪一天？ | 新生报到时间是2025年9月1日（周日）。 | 新生报到时间是2025年9月1日（周日）。 | 一致 |
| 4 | 换问法 | 学校给新生的报到日期是哪天？ | 新生报到日期是2025年9月1日（周日）。 | 新生报到日期是2025年9月1日（周日）。 | 一致 |
| 5 | 换问法 | 新生服务系统什么时候开放？ | 新生服务系统开放时间为2025-07-01 00:00至2025-09-10 23:59。 | 新生服务系统开放时间为2025-07-01 00:00至2025-09-10 23:59。 | 一致 |
| 6 | 跨条目 | 5G+套餐包含多少全国流量、多少省内流量和多少定向流… | 5G+套餐包含30G全国流量、120G省内流量和30G定向流量。 | 5G+套餐包含30G全国流量、120G省内流量和30G定向流量。 | 一致 |
| 7 | 跨条目 | 学校在江苏省的示例代码有哪些？ | 江苏省的示例代码有：1223（公共事业管理与示例院校合作项目联合培养项目）、1114（财务管理与示例院校合作项目… | 学校在江苏省的示例代码有：1223（公共事业管理，与示例院校合作项目联合培养项目）；1114（财务管理，与南京工程… | 均作答（表述差异） |
| 8 | 图片 OCR | 学校有哪些二级学院？ | 学校有数字商务学院、会计与审计学院、金融学院、文化旅游学院、健康学院、数字媒体与艺术设计学院、物联网与智能工程学院、… | 【拒答】证据未列出学校的二级学院名称。 | 结果不同：FastGPT拒答 |
| 9 | 图片 OCR | 入学纪念礼包充值100元可以选择几种礼品？ | 充值100元可以选择四种礼品中的一种。 | 【拒答】证据仅提到“入学纪念礼包”，未明确说明充值100元可选择的礼品种类数量。 | 结果不同：FastGPT拒答 |
| 10 | 表格 | 5G套餐包含多少分钟全国通话？ | 5G套餐包含650分钟/月全国通话。 | 5G套餐包含650分钟/月全国通话。 | 一致 |
| 11 | 表格 | 5G+套餐的师生集团网通话是多少分钟？ | 5G+套餐的师生集团网通话为700分钟。 | 【拒答】证据未明确写出5G+套餐师生集团网通话的分钟数。 | 结果不同：FastGPT拒答 |
| 12 | 相似对象混淆 | 5G套餐和5G+套餐的月租分别是多少？ | 5G套餐月租为68元，5G+套餐月租为88元。 | 5G套餐月租为68元，5G+套餐月租为88元。 | 一致 |
| 13 | 库外拒答 | 学校食堂几点开门？ | 【拒答】证据未提及学校食堂的开门时间。 | 【拒答】证据未提及学校食堂的开门时间。 | 同为拒答 |
| 14 | 内部矛盾 | 5G套餐包含多少流量？ | 5G套餐包含120G/月高速流量，其中20G为全国流量、50G为省内流量。 | 5G套餐包含120G/月高速流量，其中包含20G全国流量和50G省内流量。 | 均作答（表述差异） |
| 15 | 内部矛盾 | 公寓一共有几栋楼，男生公寓几栋？ | 公寓一共有8个楼，男生公寓4个。 | 【拒答】证据称学生公寓共8个，同时称女生公寓5个、男生公寓4个，数量合计与总数不一致，无法确定学生公寓总数。 | 结果不同：FastGPT拒答 |

- 汇总：结果一致 **9/15**；差异 **6 条**，其中 **3 条是 FastGPT 检索使原本可回答的题拒答**（#8 二级学院=OCR 内容、#9 礼包四选一=OCR 内容、#11 5G+ 师生集团网通话=被 FastGPT 解析丢失的表格单元格），另外 3 条为**均为作答但表述不同或一侧拒答**（#7 示例代码列表措辞、#14 5G 流量矛盾并列表述、#15 公寓题 FastGPT 检索侧拒答而自研侧作答）。
- 按期望规则计分（应拒答须拒答 / 应回答须含全部关键事实）：**自研 13/15**，**FastGPT 检索 11/15**（差距来自 #8/#9/#11 三题失分，FastGPT 在 #15 上得分、自研失分）。
- 耗时（15 题均值/中位数）：自研严格问答端到端 **5532 / 4404 ms**（含检索+重排+LLM+校验）；FastGPT `search` 接口 **451 / 399 ms**，FastGPT 证据 + 同一 LLM/校验问答 **4734 / 3832 ms**（加检索后约 5185 ms，与自研差异在 LLM 波动量级内）。
- FastGPT 证据字段：每条含 `embedding/fullText/rrf` 分数（例：Q1 top1 embedding 0.682、fullText 29.63、rrf 0.0164）；**无 page、无 OCR 置信度、无 type=ocr**，引用仅能到 doc/chunkIndex。

## 5. RAGFlow 12 题冒烟（`evaluation/results/ragflow_smoke.json`）

- 结论：**9/12 通过**，检索耗时均值 **204 ms**（174–280 ms），整题墙钟均值 7183 ms（含 LLM，波动大）。
- 通过：5G+ 月租 88 元、示例奖学金 800 元、报到日期、新生服务系统开放时间、示例示例代码、**5G+ 师生集团网通话 600 分钟（表格题）**、5G/5G+ 月租不混淆、库外食堂拒答、公寓矛盾题拒答（该校内数字矛盾被模型识破）。
- 失败 3 题：
  1. 「学校有哪些二级学院？」→ 检索 top5 全是 text，**未含图片 OCR 文本**（RAGFlow 对 DOCX 内嵌图片在该默认配置下未产生 OCR）→ 证据不足拒答；
  2. 「入学礼包充值 100 元可以选几种礼品？」→ 同上，海报文字不在库内 → 拒答；
  3. 「5G 套餐包含多少流量？」→ 模型未识别 120G vs 20G+50G 矛盾而给出并列表述（内部矛盾问题同样不稳定）。
- 冒烟判定：**RAGFlow 未解决 FastGPT 的关键失败案例（OCR 图片题）**，且 #3 属共享的薄层弱点；虽在表格保真上优于 FastGPT，但综合证据不足以触发升级规则。

## 6. B 档：36 份变体（`evaluation/b_variants/`、`b_variants_ground_truth.json`、`b_variants_results.json`）

- 生成：18 所虚构院校 × 2024/2025 两年 = **36 份**；格式分布 docx_table 16、docx_poster 6、pdf_text 6、pdf_scan 4、image_poster 4（每份各行其学校/价格/流量/有效期/合约期，标准字段真值落盘）。
- 入库：**36/36 ready**，总耗时约 41.4 s（第二轮 37.0 s 等待），共 **134 切片**：qa 38、text 66、table 16、ocr 14；上传 0 失败。
- **首轮结果 0/22 通过**（全部拒答），暴露 2 个真实缺陷并已修复：
  1. **索引缺对象标识**：QA 切片文本（"问：校园卡5G套餐月租多少元？答：…38元"）不含学校/文档名，同模板 36 校检索几乎不可区分 → 修复：入库向量化文本与 BM25 索引文本前置 `文档：{文件名}`；
  2. **问题中明确的年份前提被数字校验误杀**（claims 写「2025年…」而证据原文无 2025）→ 修复：`validate_numbers` 接受问题中显式给出的 `20xx年` 前提；同时 `conflict_years` 在问题已写明年份时只在该年份口径内判冲突。
- 修复后复测（`b_variants_results.json`，时间戳 01:51）：**22/22 通过**，其中表格/文本月租 6/6、同校跨年 2025 口径 2/2、扫描 PDF OCR 礼包流量 4/4、独立海报 OCR 月租 4/4、DOCX 内嵌海报 OCR 有效期 2/2、文本 PDF 合约期 4/4；**未出现跨校/跨年张冠李戴**（回答与引用同时命中该校该年文档）。
- 回归单测：`tests/test_regressions_b_variants.py` 3 条；全量 **19 passed**。

## 7. C 档：拟真抽样 20 份（`evaluation/c_samples/`、`c_samples_results.json`）

> 原 SCI 写作文件夹（440 项 / 约 14 GB）本机未找到；按指示自行生成/抽取：12 份合成英文 SCI 写作指导 PDF（各 2 页）+ **6 份本机真实旧版 `.doc` 副本**（测旧格式兼容）+ 2 份海报 PNG = 20 份，manifest 已存。

| 类型 | 成功/总数 | 耗时 | 切片 | 说明 |
|---|---|---|---|---|
| pdf_text（合成 SCI notes） | 12/12 | 15.93 s | 40 | 平均约 1.1 s/份 |
| image_poster（合成） | 2/2 | 6.65 s | 2 | OCR 成功 |
| legacy_doc（真实旧版 .doc） | **0/6** | 0.1 s | 0 | 全部明确失败：「暂不支持旧版 Office 格式 .doc…请另存为 .docx 或 .pdf」，不假解析 |
| 合计 | **14/20（70%）** | **23.3 s**（均 1.17 s/份） | 42 | Python 进程峰值 RSS **258.7 MiB**；数据目录 **24.8 MiB**；Embedding 全程 0 失败 |

> 旧版 .doc 是任务书 C 档的主要构成（108/175）；本 Demo 对 .doc 成功率为 0，若客户语料含大量 .doc，需要补 LibreOffice 无头转换（列入遗留项，未做）。C 档 CPU/内存为薄层进程侧数据；FastGPT/RAGFlow 未对 C 档批量入库（时间盒内未做，如实标注）。

## 8. 未验证项与置信度

| 项 | 状态 | 置信度 |
|---|---|---|
| FastGPT 部署 + API 模型/知识库/检索联调 | 已实测 | 高 |
| RAGFlow v1.1.0 部署 + 真实文档入库 + 12 题冒烟 | 已实测 | 高 |
| 两底座与自研检索的统一 15 题对照（仅 FastGPT 做了；RAGFlow 只做了 12 题、未做同题逐题三方表） | 部分 | 中 |
| 30 题统一选型题库（`evaluation/selection_test_cases.json` 未建立）、双口径（原生 vs 统一）完整记录 | 未做 | — |
| B 档 100 份、1–2 GB 全量压测 | 未做（36 份已做） | — |
| C 档 FastGPT/RAGFlow 批量入库、旧版 .doc 转换 | 未做 | — |
| 薄层 `deploy/docker-compose.yml` 实际 build | 未做 | — |
| 内部数字矛盾的确定性检出 | 未做（模型不稳定） | — |
| 正式服务器询价 | 未做（见 COST_ESTIMATE） | — |

## 9. 遗留 TODO（按优先级）

1. 内部算术/数字一致性确定性校验（同文档多处数字冲突的规则检出），降低对模型自觉的依赖。
2. 决定是否把薄层默认检索切换到 FastGPT API（联调已验证可用）；建议仅当导入的是薄层预解析后的干净文本/QA 对时切换。
3. 旧版 `.doc/.ppt` 批量转换（LibreOffice headless）后再入薄层。
4. 用客户更多 A 档真实材料重跑 15 题与 30 题统一测试；补两口径双平台对照。

## 10. 产物索引（原始数据）

| 文件 | 内容 |
|---|---|
| `evaluation/results/rag_compare.json` | 15 题 × 自研 vs FastGPT 的原始回答、claims、citations、证据 top、耗时、docker stats 15 次采样 |
| `evaluation/results/ragflow_smoke.json` | RAGFlow 12 题原始回答/引用/证据/检索耗时/资源 |
| `evaluation/results/b_variants_results.json` | B 档 36 文档入库状态 + 22 题逐题结果（修复后版本） |
| `evaluation/results/c_samples_results.json` | C 档 20 份逐份状态/耗时/切片/内存磁盘 |
| `evaluation/results/real_doc_run.json` / `real_doc_run_after_fixes.json`（及 CSV） | 真实文档 15 题两轮结果 |
| `evaluation/results/demo_run_1.json`（及 CSV） | 合成样例 17 题首轮结果 |
| `evaluation/real_doc_test_cases.json` / `demo_test_cases.json` / `b_variants_ground_truth.json` / `c_samples_manifest.json` | 测试题与真值 |
| `evaluation/run_rag_compare.py` / `run_ragflow_smoke.py` / `run_b_variants.py` / `run_c_samples.py` / `make_b_variants.py` / `make_c_samples.py` | 可复现脚本 |
| `logs/fastgpt-app.log`、`logs/fastgpt-aiproxy.log`、`logs/ragflow-cpu.log` | 容器日志尾部 |
| `backend/tests/` | 19 条单测（含 B 档回归 3 条） |


---

## 17. OCR 引擎选型定稿（2026-12-19 17:xx 增补）

### 17.1 当前引擎与版本

| 项 | 值 |
|---|---|
| 当前/默认 OCR 引擎 | **RapidOCR (`rapidocr-onnxruntime` 1.2.3)**，ONNX Runtime 1.32.0，CPU 推理；内置模型 `ch_ppocr_mobile_v2.0_cls`(方向) + **PP-OCRv3** 检测/识别 ONNX（`ch_PP-OCRv3_det_infer.onnx`、`ch_PP-OCRv3_rec_infer.onnx`），Apache-2.0 |
| 对照引擎 | **PaddleOCR 3.8.0 + PaddlePaddle 3.3.1（CPU）+ PP-OCRv6_medium 检测/识别模型**，独立虚拟环境 `backend/.venv-paddle`；本机 oneDNN 与 PIR 不兼容（报 `ConvertPirAttribute2RuntimeAttribute not support`），已用 `FLAGS_use_mkldnn=0` / `enable_mkldnn=False` 关闭后正常推理；首次自动下载官方模型到 `C://Users//31954//.paddlex//official_models//PP-OCRv6_medium_{det,rec}` |
| 对照侧预处理 | 短边<800 的图放大到短边≥1000（LANCZOS4，最多 3×）；`fastNlMeansDenoisingColored(3,3,7,21)` 去噪；LAB-L 通道 CLAHE(2.0, 8×8) 对比度增强；unsharp(1.5,-0.5,sigma1.2) 锐化 |
| 测试样本 | 真实文档 5 张内嵌图（入学纪念礼包海报、会员 logo 墙、2018 级公寓用品配置表、教学机构学院名单、示例曲目简谱）+ B 档 10 张海报（6 张 DOCX 内嵌礼包海报 + 4 张独立资费海报，真值来自 `evaluation/b_variants_ground_truth.json`）= **15 张** |
| 原始数据 | `evaluation/results/ocr_compare.json`；脚本 `evaluation/run_ocr_compare.py`、`evaluation/paddle_ocr_worker.py`；worker 日志 `evaluation/results/_paddle_worker.log` |

### 17.2 逐图对照表（完整原始逐行文本见 ocr_compare.json 的 rapid_results / paddle_results）

| # | 图片 | 说明 | 关键项（数字/信息） | RapidOCR 1.2.3 (PP-OCRv3，无预处理) | PaddleOCR 3.8.0 (PP-OCRv6 medium，CPU+预处理) |
|---|---|---|---|---|---|
| 1 | real_img1_入学纪念礼包 | 真实文档内嵌海报（高置信 0.783） | 4 项：手绘公交地铁卡、时之韵、100元、350元 | 4/4 命中 · 36392.3 ms · avg 0.7831 · 32 行 | 4/4 命中 · 57082.2 ms（预测 33604.9+预处理 23477.3）· avg 0.8884 · 29 行 |
| 2 | real_img2_会员权益logo墙 | 真实文档内嵌 logo 墙（低置信 0.662） | 4 项：bilibili、知乎、美团、京东 | 4/4 命中 · 6594.3 ms · avg 0.6624 · 11 行 | 4/4 命中 · 10951.7 ms（预测 7393.8+预处理 3557.9）· avg 0.9264 · 17 行 |
| 3 | real_img3_2018公寓用品配置表 | 真实文档内嵌表格图（小字规格重点；原图本身印的就是 200*150GM） | 5 项：200*150GM、195*85CM、200*150CM、2.0公斤、2.5Kg/条 | 5/5 命中 · 5946.7 ms · avg 0.7102 · 40 行 | 5/5 命中 · 43193.7 ms（预测 41525.6+预处理 1668.1）· avg 0.982 · 52 行 |
| 4 | real_img4_教学机构学院名单 | 真实文档内嵌院系名单（0.808） | 4 项：数字商务学院、会计与审计学院、体育学院、物联网与智能工程学院 | 4/4 命中 · 3181.3 ms · avg 0.8078 · 9 行 | 4/4 命中 · 12546.1 ms（预测 10303.1+预处理 2243.0）· avg 0.9999 · 9 行 |
| 5 | real_img5_示例曲目简谱 | 真实文档内嵌示例曲目简谱（低置信 0.644） | 2 项：示例示例曲目、李孝侯 | 2/2 命中 · 8353.3 ms · avg 0.6438 · 96 行 | 2/2 命中 · 83472.3 ms（预测 78575.4+预处理 4896.9）· avg 0.9381 · 273 行 |
| 6 | B内嵌海报_濠河纺织职业学院_2024 | B 档 DOCX 内嵌海报（濠河纺织职业学院 2024，合成图） | 3 项：15GB、45天、2025年9月1日 | 3/3 命中 · 2681.5 ms · avg 0.8894 · 4 行 | 3/3 命中 · 14950.7 ms（预测 11378.1+预处理 3572.6）· avg 0.9721 · 4 行 |
| 7 | B内嵌海报_濠河纺织职业学院_2025 | B 档 DOCX 内嵌海报（濠河纺织职业学院 2025，合成图） | 3 项：20GB、45天、2025年9月15日 | 3/3 命中 · 1579.0 ms · avg 0.8725 · 4 行 | 3/3 命中 · 13125.0 ms（预测 10856.0+预处理 2269.0）· avg 0.9758 · 4 行 |
| 8 | B内嵌海报_苍梧医药职业学院_2024 | B 档 DOCX 内嵌海报（苍梧医药职业学院 2024，合成图） | 3 项：20GB、15天、2024年9月16日 | 3/3 命中 · 1684.0 ms · avg 0.8798 · 4 行 | 3/3 命中 · 17024.9 ms（预测 13547.7+预处理 3477.2）· avg 0.9737 · 4 行 |
| 9 | B内嵌海报_苍梧医药职业学院_2025 | B 档 DOCX 内嵌海报（苍梧医药职业学院 2025，合成图） | 3 项：25GB、15天、2025年9月16日 | 3/3 命中 · 1760.9 ms · avg 0.8803 · 4 行 | 3/3 命中 · 15593.6 ms（预测 12588.3+预处理 3005.3）· avg 0.9746 · 4 行 |
| 10 | B内嵌海报_淮上财经职业学院_2024 | B 档 DOCX 内嵌海报（淮上财经职业学院 2024，合成图） | 3 项：25GB、30天、2024年9月17日 | 3/3 命中 · 1676.2 ms · avg 0.877 · 4 行 | 3/3 命中 · 16150.9 ms（预测 13413.8+预处理 2737.1）· avg 0.9735 · 4 行 |
| 11 | B内嵌海报_淮上财经职业学院_2025 | B 档 DOCX 内嵌海报（淮上财经职业学院 2025，合成图） | 3 项：30GB、30天、2025年9月17日 | 3/3 命中 · 1547.7 ms · avg 0.8786 · 4 行 | 3/3 命中 · 15945.5 ms（预测 13366.1+预处理 2579.4）· avg 0.9747 · 4 行 |
| 12 | B资费海报_西楚电商职业学院_2024 | B 档独立资费海报（西楚电商职业学院 2024，合成图） | 6 项：44元、64元、10GB、15天、300分钟、2024年9月17日 | 6/6 命中 · 2431.9 ms · avg 0.8543 · 7 行 | 6/6 命中 · 17886.4 ms（预测 15314.9+预处理 2571.5）· avg 0.9791 · 6 行 |
| 13 | B资费海报_西楚电商职业学院_2025 | B 档独立资费海报（西楚电商职业学院 2025，合成图） | 6 项：46元、66元、15GB、15天、300分钟、2025年9月17日 | 6/6 命中 · 1998.0 ms · avg 0.8602 · 7 行 | 6/6 命中 · 18697.8 ms（预测 14902.5+预处理 3795.3）· avg 0.9741 · 6 行 |
| 14 | B资费海报_钟山软件职业学院_2024 | B 档独立资费海报（钟山软件职业学院 2024，合成图） | 6 项：47元、67元、15GB、30天、400分钟、2024年9月18日 | 6/6 命中 · 2133.6 ms · avg 0.8583 · 7 行 | 6/6 命中 · 17512.7 ms（预测 14896.1+预处理 2616.6）· avg 0.9782 · 6 行 |
| 15 | B资费海报_钟山软件职业学院_2025 | B 档独立资费海报（钟山软件职业学院 2025，合成图） | 6 项：49元、69元、20GB、30天、400分钟、2025年9月18日 | 6/6 命中 · 1882.0 ms · avg 0.8732 · 7 行 | 6/6 命中 · 18631.0 ms（预测 15058.0+预处理 3573.0）· avg 0.9791 · 6 行 |

**汇总**：关键数字/信息命中 **RapidOCR 61/61 = PaddleOCR 61/61（完全持平）**；平均耗时 **RapidOCR 5322.8 ms/图**（含首图冷启动 36.4 s，稳态 1.5–8.4 s） vs **PaddleOCR 24851.0 ms/图**（稳态 11–19 s；初始化 5066.9 ms，整批 15 张 worker 墙钟 385.5 s）；平均行置信度 **RapidOCR 0.8221** vs **PaddleOCR 0.966**。

**质量细节**：两者都读对「200*150GM」等关键小字；需更正此前报告一处错误结论——放大原图核对，2018 级公寓用品配置表**原文印的就是 `200*150GM` 与 `195*105GM`**（云丝被行为 `200*150CM`），并非 OCR 把 CM 误读为 GM；但 PaddleOCR 的逐行文本更干净（如 `2.5kg/条` 完整、`200*85*165CM` 蚊帐后为「1顶」而非「1项」、`2条` 枕套数量正确、表格序号列 1–9 成行），RapidOCR 存在 `2.5K/条`（漏 g）、`1项`、`≤. 205*155CM+` 等噪声；RapidOCR 的 avg_conf 明显偏低（0.822 vs 0.966），低置信度告警更频繁。

### 17.3 选型结论

**默认 OCR 引擎维持 RapidOCR（1.2.3 / PP-OCRv3）**：
1. **效果层关键指标持平**：15 张图 61/61 关键数字/信息全部命中，含被列为重点的小字规格表；没有出现「RapidOCR 错而 PaddleOCR 对」的关键项，不满足升级条件（按轻量优先原则，不追求已达标能力的额外先进性）。
2. **耗时差约 4–5 倍**：5.3 s/图 vs 24.9 s/图（稳态同样 2–3 倍以上）；RapidOCR 在薄层入库同步链路（单文档 5 图）可接受，PaddleOCR 会使一份 5 图文档 OCR 增加约 100 s，明显拖慢入库与演示。
3. **部署更轻**：RapidOCR 仅 onnxruntime + 73MB 级模型，已在后端 venv 与镜像内；PaddleOCR 需要 paddlepaddle 框架（本机装出独立 ~1.5GB+ 环境、oneDNN 兼容开关、首跑下载 2 个模型、内存占用更大），与 2C4G 轻量主线相悖。
4. **可接受代价**：RapidOCR 置信度偏低与少量噪声（`K`/`g`、`项`/`顶`）已由低置信度阈值（0.75/0.5）与「低置信度 OCR 证据必须拒答并提示核对原图」规则兜底；关键数字/规格类问题不会在未核验下直接采信。

**PaddleOCR（PP-OCRv6 medium + 预处理）保留为可选增强引擎**：适用于批量高质量数字化/历史小字表格离线重识别（可人工复核后回填），脚本已入库；未接入在线默认链路，也不参与本次交付默认部署。启用方式（按需）：`backend/.venv-paddle/Scripts/python.exe evaluation/paddle_ocr_worker.py <manifest.json> <out.json>`（需 `FLAGS_use_mkldnn=0`，已内置于 worker）。

### 17.4 百度智能云 OCR：仅方案评估（未注册、未开通、不默认启用）

> 信息来自百度智能云官网文档（查询日期 2026-12-19，文档更新时间 2026-11-05/2026-09，价格以官网实时页为准）：`cloud.baidu.com/doc/OCR/s/fk3h7xu7h`（免费测试资源）、`cloud.baidu.com/doc/OCR/s/9k3h7xuv6`（通用场景文字识别计费）。

| 维度 | 内容 | 对本地 Demo 的含义 |
|---|---|---|
| 免费额度（需实名认证+开通服务，自动发放） | 通用文字识别(标准版)：个人 1,000 次/月、企业 2,000 次/月；通用文字识别(高精度版)：个人 1,000 次/月、企业 2,000 次/月；高精度含位置版：个人 500 次/月、企业 1,000 次/月；表格文字识别 V2：个人 500 次/月、企业 1,000 次/月；文档解析(PaddleOCR-VL)：个人 200 页、企业 1,000 页；文档解析(Unlimited-OCR)：2,000 页/月。按月发放，当月未用完不结转；成功/失败调用均计入免费额度。 | Demo 规模（百张图/月级）在免费额度内，但**未注册未开通**，不默认启用 |
| 付费单价（按量后付费，阶梯） | 通用文字识别(标准版)：月调用量 0–5 万次 0.0050 元/次，5–10 万 0.0045，10–20 万 0.0040，20–50 万 0.0035，50–100 万 0.0030，>100 万 0.0025 元/次；预付费次数包 1 万次 50 元（约 0.005 元/次）、5 万次 248 元、10 万次 470 元、100 万次 3,250 元（一年有效）。iOCR 通用版等高级能力单价更高（例 0.020–0.050 元/次）。高精度版/表格/文档解析有各自价目，本次未逐项摘录，**以官网为准**。 | 按 1000 次/月约 0–5 元/月量级；相对服务器/模型费用可忽略，但产生持续第三方依赖 |
| 并发/QPS | 默认 QPS 较低（社区文档多提到未付费约 2 QPS，付费可提至 ~10 QPS，需叠加包），大批量需排队/重试 | 入库批量 OCR 需限速队列；本地 RapidOCR 无此限制 |
| 质量预期 | 百度高精度版/文档解析对复杂背景、小字、表格有优势（官方宣称），但**本 Demo 未实测**，无对照数据 | 只能作为「可选增强」列项，不得写成已验证优势 |
| **数据外传与合规（关键）** | 调用百度云端 OCR 意味着**图片内容（含客户资料、海报、可能含个人信息/内部业务规则）上传至第三方百度智能云**；需：①客户书面同意具体外传目的/范围（哪些文档可上云）；②按《个人信息保护法》《数据安全法》与客户内部合规做数据分类、脱敏（去掉姓名/手机号/证件等）和必要的隐私影响评估；③与百度签署/审阅在线服务协议与隐私政策（数据使用、留存、跨境等条款由法务确认）；④保留外传清单与日志可审计。对客户「资料不出内网」的要求直接冲突。 | **默认不启用**；仅当客户明确同意外传且本地 OCR 在特定材料上实测不达标时，提交客户决策 |

**结论**：本地 RapidOCR 为默认；PaddleOCR 为本地可选增强；百度智能云 OCR 以「需客户书面同意数据外传 + 官网实时询价 + 实测对照」为前提列为可选云端增强，本 Demo 不注册、不启用。

---

## 18. 混合架构落地、Compose 从零验证与最终演示彩排（2026-12-19 晚补）

### 18.1 架构锁定与实现

- **混合式**：自研薄层解析/OCR 切片 → FastGPT OpenAPI `POST /api/core/dataset/data/pushData` 灌入知识库（每篇文档自动新建独立 FastGPT 集合，`collection/create/text` 建集合→删占位→push）→ 问答检索走 `POST /api/core/dataset/search`（mixedRecall, embeddingWeight 0.5, rerank off）→ `fastgpt_map`（dataId→chunk 元数据）还原文档/页码/类型/年份/OCR 置信度 → 薄层严格校验（引用/数字单位/词面支撑/冲突/矛盾/拒答分类）出答案。
- **FastGPT OSS 限制与对策**：`scope.filter.collectionIds` 返回 400「Dataset search filters are not supported in this edition」→ 改为检索整个混合专用数据集 + 删文档时删数据与集合 + 每次灌入 `gc_unmapped_collections()` 清理未被当前映射引用的旧集合（`RAG_DATASET_ID` 必须为专用数据集，已写入部署文档）。
- **入库门禁**：`ready` 前必须满足 ① 分页确认全部 dataId 落库（每页上限 30）② `collection/detail.indexAmount == 切片数` 且 `errorCount==0` ③ 5 条跨切片探针检索均命中本批 dataId，再静置 2s；任一失败→`failed` 并写原因，不假装入库成功。此前「刚 push 完就标 ready 导致部分问题检索不到」和「多个部署共用共享集合导致旧 dataId 未映射」两类问题已修复并验证。

### 18.2 Compose 从零构建与启动（实测通过）

- 镜像：`kb-qa-thin-layer-backend:latest` 1.55GB（`python:3.12-slim-bookworm` + apt 清华源 + pip 清华源 + libgl1/libglib2.0-0 + RapidOCR）、`kb-qa-thin-layer-frontend:latest` 73.8MB；构建日志 `logs/compose_build_final_20261219.log`。
- 清空旧镜像 + 全新空数据卷启动：`kb-backend`（8001→8000 Up）、`kb-frontend`（8080→80 Up）；`GET http://127.0.0.1:8080/api/health` → `status ok · llm/embedding/rerank configured · rag_base_reachable true`；`GET :8080/` → 200 演示页。
- **真实文档 5 题复测**：`evaluation/results/compose_5q_retest.json` **5/5 通过**（全部 `fastgpt_hybrid(mixedRecall)`）：5G+月租 88 元、示例奖学金 800 元、5G+ 集团网通话 600 分钟、二级学院名单（OCR）、2024 新生服务系统开放时间；耗时 2.8–7.2 s。
- 构建踩坑如实记录：`networkx==3.7` 要求 Python ≥3.12 → 基础镜像改用 3.12（仍满足 3.11+）；`deb.debian.org`/阿里云索引在本网络超时 → apt 源换 `mirrors.tuna.tsinghua.edu.cn`。

### 18.3 30 题统一选型题库与真实文档 15 题（混合架构）

- 题库：`evaluation/selection_test_cases.json`（30 题，分类配额与任务书一致：精确数字 6 / 换问法 5 / 跨条目 4 / 图片 OCR 5 / 表格 3 / 库外拒答 3 / 相关无答案 2 / 版本冲突 1 / 相似对象张冠李戴 1；每个拒答题带 `expected_category`）。真实执行结果 `evaluation/results/selection_run.json/.csv`（run_20261219_021243）：**30/30 自动通过**，含四类拒答分类校验：`no_relevant_content`×3、`key_fact_missing`×3、`internal_conflict`×3（版本冲突 + 公寓 8 vs 5+4 + 5G 流量 80 vs 70）、`ocr_low_confidence`×3。
- 真实文档 15 题（混合架构，run_20261219_020239，`hybrid_run.json/.csv`）：**自动 14/15**，唯一失败为「四选一」vs 回答「1种」的字面匹配误报（语义正确，人工复核通过，等效 15/15）；公寓矛盾与 5G 流量矛盾均为确定性 `internal_contradiction` 拒答（约 0.3–0.5 s，未调模型）。

### 18.4 四类拒答（最终 Compose 栈实测原文，`evaluation/results/refusal_four_classes_compose.json`）

| 分类标签 | 问题 | 实际原因原文 |
|---|---|---|
| 库中无相关内容 | 量子纠缠通信套餐多少钱？ | `库中无相关内容：未提及量子纠缠通信套餐及其价格` |
| 有相关内容但关键事实缺失 | 新生服务系统登录密码忘了怎么办？ | `关键事实缺失：缺少新生服务系统登录密码忘记后的找回或重置方法` |
| 资料内部矛盾 | 公寓一共有几栋楼，男生公寓几栋？ | `资料内部数字自相矛盾：称共 8 个学生公寓，但分项 女生公寓 5 个 + 男生公寓 4 个 合计 9，与总数 8 不一致`（冲突卡片列出双方出处与原文） |
| OCR 低置信度需核对原图 | 2022级学生公寓床上用品配置表中棉絮盖胎的规格是多少？ | `回答所依据的证据来自低置信度 OCR 识别（E1（OCR 置信度 0.7102））…请核对原图`（带原图路径） |

### 18.5 演示彩排（`evaluation/results/demo_rehearsal.json`，脚本 `docs/DEMO_SCRIPT.md`，总 97.1 s）

| 步骤 | 实测 | 结果原文/数据 |
|---|---|---|
| 健康检查/初始 | 0.3 s | `status ok`、documents=0 |
| 上传真实文档并入库 | upload 0.19 s；ready **40.6 s** | 76 切片（qa 44/text 24/table 3/ocr 5），FastGPT pushed 76、全量索引后 ready |
| 提问 `5G+套餐月租多少钱？` | 3.98 s（hybrid） | 「5G+套餐月租为88元。」；引用 `[E1]` 表格，均通过数字/引用校验 |
| 库外 `量子纠缠通信套餐多少钱？` | 2.59 s | 拒答 · no_relevant_content，原因「库中无相关内容：量子纠缠通信套餐的资费信息」 |
| 内部矛盾 `公寓一共有几栋楼，男生公寓几栋？` | 0.43 s | 拒答 · internal_conflict（确定性规则），原文见 18.4，列双方出处 |
| 低置信 OCR 题 | 4.92 s | 拒答 · ocr_low_confidence，原图路径 + 置信度 0.7102 |
| 删除文档 | 3.29 s（含删除后同题提问） | 删薄层 76 切片 + FastGPT 76 条 + 集合删除 ok；`verified_not_retrievable: true`；同题再问 → 拒答（无相关片段） |
| 恢复演示数据 | 40.8 s | 重新入库 ready（76 切片、FastGPT 76 条），复问 88 元有引用；**当前线上状态** |

### 18.6 部署与成本

见 `deploy/README_DEPLOY.md` 第 7 节与 `docs/COST_ESTIMATE.md` 第 5 节：轻量版按实测 FastGPT **2.56 GiB** + 薄层 ≈0.5 GiB 建议 **4C 8GB**；深度版 RAGFlow **5.3 GiB** 空载建议 **4C 16GB 起**；**大模型 API 费用由客户承担、需客户提供自有 Key**，Embedding/Rerank 当前免费档、OCR 本地免费；正式服务器/API 单价待客户询价，不编造。最终状态与交付前缺口见 `docs/FINAL_STATUS.md`。
