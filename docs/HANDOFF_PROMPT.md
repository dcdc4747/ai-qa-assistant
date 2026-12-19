# 交接提示词（给下一个 AI）— 通信业务知识库智能问答助手

> 用法：把本文件**整段**作为提示词发给下一个 AI（可再附一句“项目在 D:\孔总项目\ai智能问答助手，按下面执行”）。
> 生成时间：2026-12-19 21:22（GMT+8）。本文件只写事实与待办，不含任何密钥明文。

---

## 一、你的角色与总目标

你是资深 Python 后端 / RAG 架构 / 企业知识库问答工程师。接手一个**已在运行**的 Demo：校园通信业务知识库智能问答助手（FastGPT v4.18.3 底座 + 自研 Python 薄层）。任务来源是《企业知识库智能问答助手：架构补强与工程改造任务书》（P0/P1/P2）。前一个 AI 已完成大部分改造，**你要做的是：核对现状 → 补完未完成项 → 重跑全部回归 → 产出三检查点报告与审计文档**。不要重写系统，不要只给计划。

**绝对底线（不可放松）**
1. 校验层不许放松：引用 ID 真实性、每条 claim 必带 evidence_ids、数字+单位绑定、实体+属性绑定、词面支撑、确定性内部矛盾、OCR 低置信度保护、校验失败重写一次后安全拒答。
2. 拒答必须分类并给原因；检索不到**不得**直接判“库外无内容”，默认内部状态 `RETRIEVAL_MISS`。
3. 客户档（`DISPLAY_MODE=customer`）接口**不返回** citations/evidence/claims/conflicts/warnings/retrieval_mode/validation（防抓包）；内部审计仍要写。
4. 历史对话/助手历史回答**不能**作为本轮事实证据；每轮必须重新检索 + 校验。
5. 不许伪造测试结果；Mock 单测与真实 FastGPT/真实模型集成测试必须分开标注；未测就写未测。
6. 不许擅自删除知识库/数据/容器/镜像；Docker 清理必须先出清单等用户确认（本项目已按“方案A”删过 5 个镜像，见 `docs/DOCKER_CLEANUP_PROPOSAL.md` 第 6 节）。

## 二、环境与运行方式（Windows + Git Bash）

- 项目根：`D:\孔总项目\ai智能问答助手`（**不是 git 仓库**，无 git 历史）。
- Docker Desktop：**必须由用户手动启动**（AI 的沙箱/命令行启动会失败）；当前已运行，Docker VM 8C/16.8GB；宿主机 14 逻辑核 / 31.5GB。
- 端口：演示入口 **http://localhost:8080**（nginx 容器 `kb-frontend`）；后端 `kb-backend` 8001→8000；FastGPT **http://localhost:3000**（12 容器，`base-stacks/fastgpt-run`）。
- 启动薄层：`cd deploy && docker compose up -d`（镜像已构建；改了后端代码要 `docker compose build backend && docker compose up -d --force-recreate backend`；改了前端要 build 前后端两个服务）。
- 本地开发/单测：`cd backend && .venv/Scripts/python.exe -m pytest -q tests`（当前 **31 passed**）；`.venv` 是 Python 3.13；可选 `backend/.venv-paddle`（PaddleOCR 3.8.0，CPU，需 `FLAGS_use_mkdmnn=0`/`enable_mkldnn=False`）。
- 密钥：`deploy/.env`（LLM/Embedding/Rerank/FastGPT API Key、`RAG_DATASET_ID` 等，**不要打印、不要提交**）；FastGPT 随机凭据在 `base-stacks/fastgpt-run/docker-compose.yml`。`.gitignore` 已忽略 `.env`。
- 常用检查：
  ```bash
  curl -s http://localhost:8080/api/health            # status ok / display_mode / documents / chunks / rag_base_reachable
  curl -s -X POST http://localhost:8080/api/chat/ask -H 'Content-Type: application/json' -d '{"question":"5G+套餐月租多少钱？"}'
  docker compose -f deploy/docker-compose.yml ps
  docker logs kb-backend --tail 50
  ```
- 已知环境坑：① `curl ... | python - <<EOF` 会抢 stdin（先用 `-o file.json` 再读文件）；② Bash heredoc 里出现 PowerShell 字样可能被安全策略拦截；③ apt/pip 用清华源（`mirrors.tuna.tsinghua.edu.cn`）；④ 后端镜像基础镜像必须 `python:3.12-slim-bookworm`（`networkx==3.7` 需 ≥3.12）。

## 三、当前真实架构（混合式，已落地）

```
浏览器(Vue3+TS, nginx 8080) → /api → kb-backend(FastAPI, 容器内 Python3.12)
  parser.py  DOCX/PDF/图片/TXT；旧版 .doc → Docker 容器 kb-lo-convert:7.x (LibreOffice headless) 转 docx
  ocr.py     RapidOCR 1.2.3 (PP-OCRv3 ONNX, 默认)；PaddleOCR 3.8.0 仅离线可选
  chunker.py 问答对整条切分 / 表格保表头 / OCR 独立片 / 正文≤450字 / 年份版本提取
  embedding.py 硅基流动 BAAI/bge-m3(1024d)，分批+429重试+400二分重试+控制字符清洗
  ingest.py 解析→切片→全部向量化成功→写 SQLite→【混合灌入】→全量索引门禁→ready；任一失败 failed
  fastgpt_sync.py pushData 灌入(一文档一独立集合) / search / 映射 fastgpt_map / wait_indexed /
                  删除数据+集合 / gc_unmapped_collections（仅 RAG_HYBRID_GC=true 且只删 `·6位hex` 命名）
  query_understanding.py 规范化 / 意图(9类+置信度) / 规则改写(总查询≤3) / 指代消解(那个/它/第N种/那N元的呢)
  retrieval_pipeline.py  向量Top30 + BM25Top30(FastGPT embedding/fullTextRecall 独立) + 改写mixedRecall
                        → RRF(k=60) → 意图加权 → bge-reranker-v2-m3(失败显式告警) → Top10
                        → 相邻切片扩展(同文档同章节, 表格只并同 context 续片) → 最终证据≤10
  retriever.py 本地 BM25+向量+RRF+rerank（仅 FastGPT 异常时显式降级 fallback_local，并在 warnings 标明）
  session_service.py 多轮：sessions + session_turns；仅 VERIFIED 轮次写确认实体；拒答只写 pending；
                        明确切换实体(即使拒答)清旧实体防“那个”错继承
  qa.py      注入防护 → 检索 → 充分性预判+最多2轮补充检索 → 确定性算术矛盾 → 证据清洗 → LLM(JSON)
             → 引用/数字单位/实体属性/词面/意图匹配校验 → 失败重写一次 → 冲突/低置信OCR/部分回答 → 输出
  validators.py 引用查真、数字+单位(复合单位元/月·元/年 白名单)、实体+属性绑定(表头列感知)、
                 词面支撑、跨年份冲突、内部算术矛盾、意图-证据匹配(PROCEDURE)
  db.py      SQLite: documents/chunks/fastgpt_map/sessions/session_turns/qa_audit/test_cases/test_results
  main.py    路由 + DISPLAY_MODE 整形(shape_ask_response / strip_result_for_customer) + /api/audit/{request_id}
```

- 底座 FastGPT v4.18.3：混合专用数据集 `RAG_DATASET_ID=6b257488f8651c104b16160d`；检索 `POST /api/core/dataset/search`（mode `embedding` / `fullTextRecall` / `mixedRecall`，rerank 关，OSS **不支持 scope.filter**，返回 400）。
- 入库门禁：`data/v2/list` 分页（每页上限 30）确认全部 dataId 在库 + `collection/detail.indexAmount == 切片数` + `errorCount==0` + 5 条跨切片探针检索命中 + 静置 2s，才 `ready`。
- 内部状态：`VERIFIED / OUT_OF_SCOPE / RETRIEVAL_MISS / EVIDENCE_INCOMPLETE / CONFLICT / OCR_UNCERTAIN / CLARIFY / BLOCKED / VALIDATION_FAILED`（`evidence_status` 字段）；对外 `refusal_category` 仍兼容四类：`no_relevant_content / key_fact_missing / internal_conflict / ocr_low_confidence`（+`safety_block`/`validation_failed`/`ambiguous_reference`）。
- 显示模式：`DISPLAY_MODE=demo|internal|customer`（默认 demo，`.env` 已设 demo）。客户档只返回 `question/answer/refused/insufficient/refusal_reason/refusal_category/latency_ms/display_mode`；`/api/eval/run|results` 也剥离出处字段；前端 `ChatView.isCustomer()` 隐藏引用/claims/证据/冲突/warnings。
- 多轮：前端已带 `session_id`（`ChatView` 保存 `res.session_id`），后端 `POST /api/chat/ask` 接受 `session_id`；`/api/audit/{request_id}`（客户档 404）可查 vector/bm25/merged/reranked/expanded/final/claims/validation。
- 当前知识库：1 篇真实文档《示例院校培训材料.docx》，76 切片（qa44/text24/table3/ocr5），FastGPT 侧 76 条已索引。

## 四、已经完成并有原始证据的工作（勿重做）

| 项 | 结果 | 证据路径 |
|---|---|---|
| 底座部署/混合架构/GC/门禁 | 可用 | `docs/SELECTION_REPORT.md`、`docs/ARCHITECTURE.md`、`deploy/README_DEPLOY.md` |
| Compose 从零构建+启动验证 | 通过 | `logs/compose_build_final_20261219.log`、`logs/compose_up_20261219.log`、`evaluation/results/compose_5q_retest.json`(5/5) |
| 演示彩排全流程 | 97.1s 全通过 | `evaluation/results/demo_rehearsal.json`、`docs/DEMO_SCRIPT.md` |
| 改造前 9 题基线 / 改造后 | T01 误拒→已答对；T02/T03 前提不成立(无办理/安装流程)→EVIDENCE_INCOMPLETE；T04 多轮已解析；T05 RETRIEVAL_MISS；T06 CONFLICT | `evaluation/results/regression9_before.json`、`regression9_after.json` |
| 多轮 M01–M05 | 澄清/价格指代/话题切换/隔离均正确 | `evaluation/results/session_tests_after.json` |
| 分层检索指标（本地脚本直连 FastGPT，不调 LLM） | N=22(自动 gold，**<50 未达正式标注集**)：Recall@10/30/50=0.955，MRR@10=0.909，nDCG@10=0.921，检索 P50≈1.6s/P95≈2.0s | `evaluation/results/retrieval_metrics_after.json`、`evaluation/eval_retrieval_pipeline.py` |
| 数字/实体/属性/周期绑定 | 单元测试覆盖串套餐、月租≠办理费、年费≠月租、元/月白名单 | `backend/tests/test_upgrade_retrieval_binding.py` |
| OCR 选型 | RapidOCR 默认；Paddle 61/61 持平但慢 4–5 倍 | `evaluation/results/ocr_compare.json`、`docs/SELECTION_REPORT.md` 第17节 |
| 旧版 .doc | LibreOffice 容器 6/6 转换入库；损坏文件被拦 | `evaluation/results/doc_convert_results.json` |
| 显示模式 | demo/customer 响应差异实测，无字段泄漏 | `evaluation/results/display_mode_*.json` |
| 单测 | 31 passed | `backend/tests/` |

> 注意：上表里 **真实文档 15 题(14/15)、统一 30 题(30/30)、四类拒答、compose 5 题、彩排** 都是**本次架构补强之前或补强过程中**跑的结果，改造后**必须重跑**（见第六节）。

## 五、当前半成品 / 已知问题（必须先处理）

1. **部分回答(P0-4)最后一处改动未验证**：`qa.py` 已加“多子问题整体拒答时要求模型按部分回答重写一次”（`_looks_multi_part` + attempt==0 重写），后端镜像已重建，但**验证脚本被中断**，`evaluation/results/partial_answer_tests.json` **尚未生成**。先跑：
   `5G+套餐的月租是多少？另外它的合约期是多久？` / `介绍一下5G+套餐的月租和是否支持国际漫游` / `5G+套餐月租多少钱、合约期多久、是否支持国际漫游？`，确认能返回 `partial=true` + `missing_facts` 且 claims 只含有证据部分（数字/实体校验必须通过）。
2. **T07–T09 原题无法恢复**：任务书要求从原项目记录恢复“原有压力测试正常回答题1/2/3”，项目内与 `conversation_search` 均未找到。**不得自行替换冒充**；在报告中标为“原题缺失，未执行”。
3. **文档未同步本次补强**：`docs/ARCHITECTURE.md`（第 10/11 节仍是补强前内容）、`README.md`、`docs/FINAL_STATUS.md` 需补：query_understanding / retrieval_pipeline / session_service / qa_audit / 新状态码 / 审计接口 / 集中配置项；并新建 `docs/UPGRADE_AUDIT_REPORT.md`（任务书第九章结构）。
4. **M06（历史回答与当前资料冲突）未测**：需注入会话 `recent_attributes` 为错误值（如 99 元）后问“5G+套餐月租多少钱”，确认仍以当前证据 88 元为准（历史不作为证据）。
5. **RAGFlow 已停止**（`cd base-stacks/RAGFlow/docker && docker compose up -d` 可恢复）；同 30 题 RAGFlow 对照未做。
6. **FastGPT 数据集为专用数据集**：GC 会删其中未被映射引用且命名 `·6位hex` 的集合；`pytest` fixture 已强制 `RAG_HYBRID_ENABLED=false / RAG_HYBRID_GC=false`，单测不会触碰真实底座（已验证 pytest 前后集合数不变）。
7. 真实材料里**没有**校园卡办理流程/宽带安装流程（T02/T03 前提不成立，只有“尽快办理/激活”“免费使用”等），所以它们正确决策是 `EVIDENCE_INCOMPLETE`，不是回答；`校园卡怎么办` 曾被错误回答成“下载联通 APP 领取会员权益”，已由 `validate_intent_grounding` 拦截。

## 六、接下来要做的任务（按顺序）

1. **验证半成品**：跑第五节第 1 条的 3 个部分回答问题，落盘 `evaluation/results/partial_answer_tests.json`；若仍整体拒答，调 `_looks_multi_part`/重写提示（**不得**放松校验）。
2. **重跑回归（真实 FastGPT + 真实模型，容器 8080）**，全部落盘原始响应：
   - 9 题压力：`T01 新生礼包包含什么？`、`T02 校园卡怎么办？`、`T03 宽带怎么装？`、`T04`（先问“5G+套餐一个月多少钱？”再问“那个套餐一个月多少钱？”）、`T05 知识库没有的业务优惠是多少？`、`T06 公寓一共有几栋楼，男生公寓几栋？`；T07–T09 标注未执行。
   - 多轮：M01–M06（含 M02 澄清、M03 用真实价格“那88元的呢”、M04 话题切换、M05 隔离、M06 历史冲突）。
   - 原 15 题（`evaluation/real_doc_test_cases.json`）与统一 30 题（`evaluation/selection_test_cases.json`，含 `expected_category`）——用 `/api/eval/cases` + `/api/eval/run`（带 `case_ids`），导出 CSV/JSON。
   - 安全回归：四类拒答；**串套餐对抗题**（如“5G套餐月租是88元吗？”必须拒答或纠正，不得输出 88 元给 5G）；客户档无出处字段（切 `DISPLAY_MODE=customer` 后 recreate backend，采响应后**改回 demo**）；注入题；低置信 OCR 题。
   - 检索证据：对每道压力题保留 `query_rewrites / intent / vector_candidates / bm25_candidates / merged_candidates / reranked_candidates / expanded_chunks / final_evidence / sufficiency`（响应 `retrieval_debug` 或 `/api/audit/{request_id}`）。
   - 性能：统计 P50/P95（改造前基线见 `regression9_before.json` 的 latency_ms）。
   - 异常降级：临时 `RAG_HYBRID_ENABLED=false` recreate 后提问，确认 `retrieval_mode` 含 `fallback_local` 且 warnings 明示，再改回 true。
3. **三检查点汇报**（任务书要求）：①检索证据 ②安全回归 ③真实环境验收；每项附原始文件路径与原文摘录，分子/分母写清，未测标未测。
4. **文档**：更新 `docs/ARCHITECTURE.md`（补本次模块/状态/审计/配置）、`README.md`、`docs/FINAL_STATUS.md`；新建 `docs/UPGRADE_AUDIT_REPORT.md`（执行摘要/原架构问题/修改内容 P0-P2/测试结果/安全校验/性能/未完成/剩余风险/交付建议）。
5. **P2 收尾**：`/api/audit/{request_id}` 实测；异常项（FastGPT 超时、模型超时、空检索、无效 evidence_id、模型格式错误、session 不存在、并发/重复请求、客户档泄露）逐项给结论或标未测。

## 七、验收目标（任务书）

- 原有 9 题全部正确决策（前提成立的题）；可回答正确率 ≥90%、错误拒答率 ≤10%、应拒答正确率 100%、无证据数字输出 0、无效引用 0、实体数字错配 0、跨 session 污染 0、客户档出处泄露 0。
- 检索：Recall@30 ≥95%、Recall@50 ≥98%、MRR@10 ≥0.85、nDCG@10 ≥0.85（**需 ≥50 题人工标注集；当前 N=22 自动标注，未达前提，报告须如实写**）。
- 安全验收十项全过（引用/数字单位/实体属性/claims 证据/重写不绕过/历史不作证据/矛盾不擅选/OCR 不猜/客户档不泄露/异常不返回未校验事实）。

## 八、交付纪律与汇报格式

- 改动前先读代码；只做必要修改，保留已有正确实现；新增模块保持轻量（当前后端约 20 个文件）。
- 每次改动后：`pytest -q` → 重建镜像 → 真实环境重跑 → 落盘 JSON/CSV。
- 汇报用中文、先结论后细节；逐项给**文件路径 + 实际输出原文**；区分“实际通过 / 仅改代码未跑 / 环境受限未测 / Mock 单测”。
- 不要在文档/回复里出现 API Key、root 密码、内部绝对路径以外的敏感信息；不要擅自注册/开通百度云 OCR、不要花钱买服务。

## 九、关键文件索引

- 后端：`backend/app/{config,db,main,schemas}.py`、`backend/app/services/{parser,ocr,chunker,embedding,ingest,fastgpt_sync,query_understanding,retrieval_pipeline,retriever,session_service,guard,qa,validators,evaluation}.py`
- 前端：`frontend/src/views/{ChatView,DocsView,EvalView,SettingsView}.vue`、`frontend/src/api/client.ts`、`frontend/src/types.ts`
- 部署：`deploy/docker-compose.yml`、`deploy/.env(.example)`、`deploy/README_DEPLOY.md`、`deploy/libreoffice-converter/`
- 底座：`base-stacks/fastgpt-run/docker-compose.yml`（FastGPT）、`base-stacks/RAGFlow/docker`（已停）
- 评测与证据：`evaluation/{real_doc_test_cases.json,selection_test_cases.json,run_*.py,eval_retrieval_pipeline.py}`、`evaluation/results/*.json|csv`
- 文档：`docs/{ARCHITECTURE,SELECTION_REPORT,FINAL_STATUS,DEMO_SCRIPT,COST_ESTIMATE,THIRD_PARTY_NOTICES,DOCKER_CLEANUP_PROPOSAL}.md`
- 记忆/日志：`.workbuddy/memory/2026-12-19.md`、`logs/`

**接手第一步建议**：`curl -s http://localhost:8080/api/health` 确认服务 → 跑 `pytest -q` → 按第六节 1–2 补验证与回归 → 再写报告。
