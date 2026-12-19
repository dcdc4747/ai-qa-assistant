# 通信业务知识库智能问答助手（三天 Demo）

> 严格依据知识库回答、每条事实可追溯到原文片段、证据不足/版本冲突明确拒答的商业问答 Demo。


> **最新状态（2026-12-19 22:20）**：架构补强 P0–P2 已完成并重跑全部回归。演示入口 **http://localhost:8080**（Compose 栈 + FastGPT 12 容器），最终知识库 1 篇真实文档 76 切片。核心结果：单测 **42 passed**；9 题压力 T01–T06 全部正确决策（T07–T09 原题缺失未执行）；多轮 M01–M06 6/6（M06 注入错误历史后仍以当前证据 88 元为准）；原 15 题自动 14/15 + 1 题字面误报人工复核通过（复核 15/15）；统一 30 题自动 29/30 + 1 题字面误报人工复核通过（复核 30/30，四类拒答各 3 题全对）；安全回归 11/11；客户档 0 字段泄露；显式降级 `fallback_local` 实测通过。**请优先阅读：`docs/UPGRADE_AUDIT_REPORT.md`（三检查点/原始证据/未测项/剩余风险）**、`docs/FINAL_STATUS.md`、`docs/ARCHITECTURE.md`、`docs/DEMO_SCRIPT.md`。

## 当前状态（阶段汇报）

**阶段状态：部分完成** — 第 0 阶段「FastGPT 部署」已完成、「RAGFlow 对比」未开始；第 1–3 阶段的薄层主链路（解析/入库/混合检索/严格问答/自测/前端/文档）已真实跑通并实测。已有 **1 份真实客户文档**（示例院校培训材料.docx）完成 A 档实测：76 个切片（问答对 44 / 表格 3 / OCR 5 / 正文 24），15 道真实自测题自动判定 14/15 通过、1 题人工复核通过。仍在等待更多 A 档真实资料与是否做双底座对比的确认。

### 底座与自研分工（如实声明，不冒充自研）

| 组件 | 归属 | 版本 / 许可证 | 状态 |
|---|---|---|---|
| FastGPT（知识库/工作流平台） | 开源第三方 | **v4.18.3**，Apache 2.0 + 附加条款（禁止未授权多租户 SaaS、不得移除 LOGO/版权） | 已用官方 `install.sh` 生成配置并 `docker compose up -d` 启动，12 容器全部 Up/healthy，UI `http://localhost:3000`，初始账号 root / 初始密码见部署时脚本输出（首次登录需激活改密） |
| 自研薄层后端 | 本项目自研 | Python 3.11+/FastAPI | `backend/`，已实测 |
| 自研薄层前端 | 本项目自研 | Vue 3 + TypeScript + Vite | `frontend/`，已构建，由后端同源托管 |
| OCR | 开源第三方 | RapidOCR（PP-OCR onnxruntime 本地推理） | 已实测：DOCX 内嵌图、扫描版 PDF、独立图片 |
| Embedding | 第三方 API（免费） | 硅基流动 `BAAI/bge-m3`（1024 维） | 已实测 |
| Rerank | 第三方 API（免费） | 硅基流动 `BAAI/bge-reranker-v2-m3` | 已实测（失败自动降级 RRF 并提示） |
| 对话模型 | 第三方 API（OpenAI 兼容） | `gpt-6-sol`（来自当前环境变量接口） | 已实测 |

**当前架构（混合式，已落地）**：自研薄层负责解析/切片/OCR 与严格校验；薄层切片经 FastGPT OpenAPI `pushData` 灌入知识库（一文档一独立集合、全量索引门禁后才 ready）；**问答检索走 FastGPT `dataset/search`（向量 + 全文 + 改写 mixedRecall）**，由薄层 `retrieval_pipeline.py` 做 RRF 融合、意图加权、bge-reranker 重排与相邻切片扩展，命中片段经 `fastgpt_map` 还原文档/页码/类型/年份/OCR 置信度后再进薄层严格校验出答案；仅当 FastGPT 检索异常或 `RAG_HYBRID_ENABLED=false` 时显式降级到薄层本地混合检索并在 `retrieval_mode=fallback_local(...)` 与 warnings 明示。详见 `docs/ARCHITECTURE.md`。

### 架构补强（P0–P2，2026-12-19 晚）

- **分层检索**：向量 Top30 + BM25 Top30 + 改写 `mixedRecall` → RRF(k=60) → 意图加权 → `bge-reranker-v2-m3` → Top10 → 相邻切片扩展（同文档同章节，表格只并同表头续片）。
- **查询理解与多轮**：9 类意图 + 置信度、规则改写（总查询 ≤3）、指代消解（那个/它/第N种/那N元的呢）；`sessions/session_turns` 仅 VERIFIED 轮写确认实体，拒答只写 pending，明确切换实体清旧实体；历史回答不作为本轮证据。
- **严格校验增强**：引用查真、数字+单位绑定、实体+属性绑定（表头列感知）、词面支撑、意图-证据匹配（PROCEDURE）、跨年份冲突、确定性算术矛盾、低置信 OCR 拒答、失败重写一次后安全拒答；新增**部分回答**（多子问题只答有证据部分并列出 `missing_facts`）。
- **证据状态与审计**：内部 `evidence_status`（VERIFIED / OUT_OF_SCOPE / RETRIEVAL_MISS / EVIDENCE_INCOMPLETE / CONFLICT / OCR_UNCERTAIN / CLARIFY / BLOCKED / VALIDATION_FAILED）；`GET /api/audit/{request_id}` 可查 vector/bm25/merged/reranked/expanded/final/claims/validation（客户档 404）。
- **显示模式**：`DISPLAY_MODE=demo|internal|customer`；客户档仅返回 8 个字段（无 citations/evidence/claims/conflicts/warnings/retrieval_mode/validation），`/api/eval/*` 同步剥离，内部校验照常执行。
- **集中配置**：`backend/app/config.py`（检索候选池、改写、补充检索、指代阈值、审计开关、显示模式等，见 `docs/ARCHITECTURE.md` 第 14 节）。
- **回归证据**：`docs/UPGRADE_AUDIT_REPORT.md`、`evaluation/results/upgrade_*.json`、`partial_answer_tests.json`、`retrieval_metrics_after.json`。

## 快速开始（本机已运行）

```bash
# 1. 后端（已在本机 8000 端口运行）
cd backend
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 浏览器打开 http://127.0.0.1:8000/  （前端已构建并由后端托管）

# 2. 测试
.venv/Scripts/python.exe -m pytest -q tests     # 42 passed

# 3. 底座 FastGPT（已在本机 3000 端口运行）
cd base-stacks/fastgpt-run && docker compose ps
```

Docker Compose 部署薄层见 `deploy/README_DEPLOY.md`；环境变量模板见 `deploy/.env.example`（真实密钥只在 `deploy/.env`，已被 `.gitignore` 忽略，未进入任何源码/前端/日志）。

## 目录结构

```
backend/            FastAPI 后端（app/api、app/services、tests、Dockerfile）
frontend/           Vue3 + TS 前端（src/views 四个页面）
base-stacks/        FastGPT 官方仓库（仅用于核验版本/许可证）与 fastgpt-run（官方脚本生成的部署目录）
evaluation/         合成测试样例生成脚本、demo_test_cases.json（17 题）、results/（真实执行结果）
deploy/             docker-compose.yml、.env.example、README_DEPLOY.md
docs/               ARCHITECTURE.md、SELECTION_REPORT.md、COST_ESTIMATE.md、THIRD_PARTY_NOTICES.md
```

## 已实测通过的能力（真实材料真实模型，非模拟）

- **入库全链路**：上传 → 解析 → 切片 → 向量化 → 入库 → 状态/进度/失败原因/重试/删除；Embedding 失败会把文档标 `failed` 且不留切片（有单测）。
- **问答对整条切分**：编号问题后直接跟答案、`问：/答：`、冒号结尾的客户异议+话术，三种模式均识别，问答不拆开。
- **表格**：DOCX 表格与 PDF `find_tables` 抽取，保留表头-行对应；大表按行拆分时每片重复表头。
- **图片 OCR**：DOCX 内嵌图、扫描版 PDF（整页渲染 OCR）、独立图片；保留置信度，低置信度标黄提示人工核验。
- **混合检索**：BM25（jieba）+ 向量余弦 + RRF + rerank，界面可看检索证据与各阶段分数。
- **严格问答**：结构化输出 `answer / claims[evidence_ids] / insufficient / refusal_reason`，服务端校验引用真实性、数字+单位绑定、词面支撑，失败重试 1 次仍失败即拒答；默认拒答文案与任务书一致。
- **版本冲突**：高相关证据跨年份且数字不一致时拒答并展示冲突来源（已用 2018 旧版 vs 2024 新版实测）。
- **提示注入**：用户输入注入直接拒答；文档/OCR 片段中的指令行被清洗为纯数据并在 warnings 中提示；不泄露系统提示与 Key。
- **删除即失效**：删除返回 `verified_not_retrievable: true`，切片与向量同步清除。
- **自测评估**：真实客户文档 15 题自动判定 14/15 通过 + 1 题人工复核通过（`evaluation/results/real_doc_run.json/.csv`）；合成样例 17 题 17/17 通过（`evaluation/results/demo_run_1.json`）；支持人工判定与 CSV 导出。
- **新文档泛化**：喂入从未见过的「蓝鲸通信 2025 宽带手册」（合成样例）后可直接答对（688 元/移机费 50 元）。

## 演示步骤（建议 5 分钟）

1. 打开 `http://127.0.0.1:8000/` →「文档管理」当前已有一份真实文档《示例院校培训材料.docx》（76 个切片，已 ready）；可继续上传 `evaluation/customer_samples/`（真实样本）或 `evaluation/samples/`（合成样例：DOCX / 扫描 PDF / 图片），观察状态从 解析→切片→向量化→完成，点「查看切片」抽查问答对/表格/OCR 结果。真实文件演示建议改问真实资料相关问题（如「5G+套餐月租多少钱？」「学校有哪些二级学院？」「5G套餐包含多少流量？」看内部矛盾拒答）。
2. 「智能问答」依次问：青春卡月租多少钱（精确数字+引用）→ 办一张青春卡每月花多少（换问法）→ 青春卡和星耀卡分别含多少通话（跨条目）→ 暑期礼包首月加赠多少流量（OCR）→ 星耀卡合约期多久（表格）→ 量子纠缠套餐多少钱（库外拒答）。
3. 上传 `星海通信2018年校园套餐旧版资费.docx`，再问「暑期校园礼包首月加赠多少流量？」→ 系统显示版本冲突并拒答，列出 2018 来源。
4. 删除某文档后再问相关问题 → 不再命中（回答拒答）。
5. 上传未见过的新文档（蓝鲸通信）再提问 → 正常答对，验证泛化。
6. 「测试评估」运行全部自测题 → 查看自动判定/人工判定/统计。

## 已知限制与未完成项（必须如实告知）

1. **A 档仅 1 份真实文档**：已用客户提供的 `示例院校培训材料.docx` 完成薄层解析、入库与 15 题真实自测（见 `docs/SELECTION_REPORT.md` 第 9 节与 `evaluation/results/real_doc_run.json`）；此前的 17 题测试用的是 `evaluation/make_samples.py` 生成的**合成样例**（已明确标注）。任务书要求的「30 题双底座统一实测」未完成（RAGFlow 未部署）。真实文档中 OCR 出现误识别（如 `200*150CM` 被识为 `200*150GM`、校名识别为「江霖经留」），低置信度已提示人工核验，但字符级数字校验无法纠正 OCR 的单位误识别。
2. **RAGFlow 未部署未测试**：本机 Docker 虚拟机 8 核 / 16.8 GB，接近 RAGFlow 官方最低配置（4C/16GB）；本次时间盒内未启动其测试，因此**没有做两平台对比，也没有宣布 RAGFlow 落败**。按任务书默认主线先用 FastGPT。
3. **FastGPT 混合架构已接入（已解决）**：当前问答检索走 FastGPT `/api/core/dataset/search`（mixedRecall），薄层切片经 `pushData` 灌入；FastGPT 原生解析短板（无 OCR、表格丢单元格）由薄层解析规避。遗留约束：FastGPT OSS 不支持检索 filter → `RAG_DATASET_ID` 必须专用数据集、一文档一集合 + 删除/GC 清理（`RAG_HYBRID_GC=true` 且仅清本项目命名集合）；`pytest` 已隔离不会触碰真实 FastGPT。
4. **旧版 .doc/.ppt**：不做假解析，明确报「不支持，请另存为 .docx/.pdf」；C 档 108 个 .doc 的解析率因此在本 Demo 中未统计。
5. **OCR 依赖 RapidOCR**：手写体、低清海报、复杂版式可能识别不佳，低置信度会提示人工核验；独立图片与 DOCX 内嵌图已实测，扫描 PDF 仅测了单页样例。
6. **Docker 侧**：FastGPT 镜像源 `ghcr.dockerproxy.net` 在本网络 TLS 超时，部署目录中已把镜像地址替换为 `ghcr.io` 直连（仅改镜像地址，未改源码）；薄层的 `deploy/docker-compose.yml` 尚未实际 `build` 验证。
7. **access_level** 仅作元数据预留，未实现过滤；单用户模式，无权限认证（按 P2 后置）。
8. **模型密钥**：当前 `.env` 使用环境里现成的对话模型 Key 与用户提供的硅基流动 Key，仅限本机 Demo；正式环境须换为客户自有 Key。

详细技术方案见 `docs/ARCHITECTURE.md`；选型证据与资源数据见 `docs/SELECTION_REPORT.md`；费用见 `docs/COST_ESTIMATE.md`；第三方许可证见 `docs/THIRD_PARTY_NOTICES.md`。

---

## 更新（2026-12-19 02:00）：路线纠偏执行结果

1. **FastGPT API 已联调成功**：通过 v4.18.3 登录 + OpenAPI 创建 Key，经内部 API 配置渠道/模型（bge-m3、gpt-6-sol）、建知识库并原生长传同一份真实 DOCX，调用 `/api/core/dataset/search` 混合检索；与自研混合检索做了 15 题逐题对照（结果 `evaluation/results/rag_compare.json`，速览见 `docs/SELECTION_REPORT.md` 第 4.2 节）。核心发现：FastGPT 原生解析**无 OCR** 且 **5G+ 资费表丢单元格**，导致 3 道原本能答的题变成拒答；两者其余答案基本一致；FastGPT 检索均耗约 451 ms，栈峰值内存 2561 MiB、CPU 合计峰值 52.9%。
2. **RAGFlow v1.1.0 冒烟已完成（约 20 分钟，未触发 2 小时止损）**：改 `MYSQL_PORT=13306` 避开端口冲突后 6 容器启动；真实 DOCX 原生解析 16 chunks；12 题冒烟 **9/12**（2 道图片 OCR 题因无 OCR 文本拒答；表格题答对）。空载内存 **5.3 GiB**（ES 4.26 GiB）。冒烟后已停止，恢复：`cd base-stacks/RAGFlow/docker && docker compose up -d`。
3. **B 档 36 份变体**（18 校 × 2 年，docx/含海报 docx/文本 PDF/扫描 PDF/独立海报）：首次 0/22 暴露两处缺陷（索引缺学校名、问题年份前提被数字校验误杀）→ 修复后 **22/22 通过**，无张冠李戴；入库 36/36、134 切片、约 37–41 s。结果：`evaluation/results/b_variants_results.json`。
4. **C 档拟真 20 份**（12 合成 SCI PDF + 6 本机真实旧版 .doc 副本 + 2 海报）：14/20 成功（.doc 6 份明确失败，不假解析），总耗时 23.3 s，Python 峰值 RSS 258.7 MiB，数据目录 24.8 MiB。结果：`evaluation/results/c_samples_results.json`。
5. **选型判定**（详见 `docs/SELECTION_REPORT.md` 第 1 节）：FastGPT 作为底座平台够用；作为文档解析器不够用（需薄层解析 + OCR 补强）；RAGFlow 未解决同批 OCR 失败案例且更重，**不升级**；薄层默认检索仍为自研混合检索（FastGPT 检索已作为可选证据源联调可用）。单测 **19 passed**。

未完成项（如实标注）：30 题统一选型题库与双口径完整记录、RAGFlow 同题 15 题三方对照、B 档 100 份压测、C 档在两底座的批量入库、旧版 .doc 转换、薄层 Compose 实际 build、内部数字矛盾的确定性检出、正式询价。

---

## 更新（2026-12-19 22:20）：架构补强回归完成

- 代码：`backend/app/services/qa.py`（部分回答/拒答分类/`llm_attempts`）、`retrieval_pipeline.py`（关闭混合时也显式 `fallback_local`）、`frontend/nginx.conf`（读超时 180s→600s，避免 30 题同步评测 504）；新增单测 `backend/tests/test_partial_answer.py`、`test_p2_exceptions.py`（合计 **42 passed**）。
- 实测（真实 FastGPT + 真实模型，8080）：
  - 部分回答 P1–P3：3/3 `partial=true` + `VERIFIED` + `missing_facts` 正确（`evaluation/results/partial_answer_tests.json`）。
  - 9 题压力：T01 答对；T02/T03 `EVIDENCE_INCOMPLETE`；T04 两轮指代正确；T05 `RETRIEVAL_MISS`；T06 `CONFLICT`；**T07–T09 原题缺失，未执行**（`upgrade_stress9.json`）。
  - 多轮 M01–M06：6/6；M06 停容器注入 99 元错误历史后仍答 88 元（`upgrade_sessions.json`、`upgrade_m06_history_conflict.json`）。
  - 原 15 题：自动 14/15（`real_09`「四选一」字面误报，人工复核通过 → 15/15）；统一 30 题：自动 29/30（`sel_16` 同类误报，人工复核通过 → 30/30），应拒答 12/12、错误拒答 0（`upgrade_real15.json/.csv`、`upgrade_selection30.json/.csv`）。`sel_28` 版本冲突用例按前提临时上传 2023 合成样例，跑完已删除，知识库恢复 1 篇 76 切片。
  - 安全回归 11/11；客户档 4 题仅 8 字段、0 泄露、audit 404；降级 `fallback_local(bm25+dense+rerank)` 明示；审计接口 7/7 200（`upgrade_security.json`、`upgrade_customer_mode.json`、`upgrade_fallback.json`、`upgrade_audit_api.json`）。
  - 检索离线指标：N=22 自动 gold（**<50 未达正式人工标注集**）：Recall@10/30/50=0.955、MRR@10=0.909、nDCG@10=0.921（`retrieval_metrics_after.json`）。
- 未测/风险：T07–T09 原题缺失；检索指标样本不足；RAGFlow 同 30 题对照未做；FastGPT/模型超时等异常项为 Mock 单测（真实环境仅实测关闭混合降级）；LLM 偶发非确定性（`real_11` 曾一次误拒，重跑通过）；延迟较改造前上升（单题约 5–15s）。详见 `docs/UPGRADE_AUDIT_REPORT.md`。
