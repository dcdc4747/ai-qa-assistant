# 最终状态清单（FINAL_STATUS，2026-12-19 22:20 GMT+8）

> **公开仓库（外部 AI 审代码入口）**：https://github.com/dcdc4747/ai-qa-assistant  
> 仓库仅包含 backend/frontend 源码、deploy 配置模板（`.env.example`）、docs 与 evaluation 脚本；真实密钥（`deploy/.env`）、运行数据目录、Docker 数据卷、客户语料与测试数据、日志及证据均被 `.gitignore` 排除，未入库。

> **架构补强（P0–P2）后最新状态**：见下方「0. 架构补强验收结果」；详细三检查点、原始证据路径、未测项与剩余风险见 `docs/UPGRADE_AUDIT_REPORT.md`。以下 0–4 节中 20:10 之前的历史条目保留作过程记录，与本轮冲突处以本轮为准。

## 0. 架构补强验收结果（2026-12-19 22:20，真实 8080 + FastGPT + 真实模型）

| 项 | 结果 | 原始证据 |
|---|---|---|
| 后端单测 | **42 passed**（新增部分回答 6 条 + P2 异常 Mock 5 条） | `backend/tests/`（`pytest -q tests`） |
| P0-4 部分回答 | **3 / 3** `partial=true` + `VERIFIED` + `missing_facts` 正确、claims 校验通过 | `evaluation/results/partial_answer_tests.json` |
| 9 题压力 | **6 / 6 正确决策**（T01 答对；T02/T03 `EVIDENCE_INCOMPLETE`；T04 两轮指代正确；T05 `RETRIEVAL_MISS`；T06 `CONFLICT`）；**T07–T09 原题缺失未执行** | `evaluation/results/upgrade_stress9.json` |
| 多轮 M01–M06 | **6 / 6**；M06 停容器注入 99 元错误历史后仍答 88 元（E1），state_before 确认容器读到注入值 | `upgrade_sessions.json`、`upgrade_m06_history_conflict.json` |
| 原 15 题 | 自动 **14 / 15**（`real_09`「四选一」字面误报，人工复核通过 → 15/15）；应拒答 3/3；错误拒答 0/12 | `upgrade_real15.json/.csv`（`run_20261219_140551`） |
| 统一 30 题 | 自动 **29 / 30**（`sel_16` 同类字面误报，人工复核通过 → 30/30）；应拒答 12/12（四类各 3）；错误拒答 0/18；8080 入口 192s 返回 200 | `upgrade_selection30.json/.csv`（`run_20261219_141211`） |
| 安全回归 | **11 / 11**（四类拒答 4/4；串套餐对抗 3/3（S5/S7 纠正、S6 矛盾拒答）；注入 3/3；低置信 OCR 2/2） | `upgrade_security.json` |
| 客户档防泄露 | 4 题仅 8 允许字段、泄露 0；`/api/audit/*` 404；`/api/eval/results|run` 剥离；恢复 demo 后 audit 200 | `upgrade_customer_mode.json` |
| 异常降级 | `fallback_local(bm25+dense+rerank)` + warnings 明示；恢复 `fastgpt_layered(...)` | `upgrade_fallback.json` |
| 审计接口 | 7/7 压力请求 200（23 字段）；不存在 ID 404 | `upgrade_audit_api.json` |
| P2 异常项 | session 不存在/3 并发/同 session 重复/非法输入（422）真实通过；FastGPT 超时、模型超时、空检索、无效 evidence_id、格式错误为 Mock 单测 | `upgrade_p2_exceptions.json`、`backend/tests/test_p2_exceptions.py` |
| 检索指标（离线） | N=22 自动 gold：Recall@10/30/50=0.955、MRR@10=0.909、nDCG@10=0.921；**N<50 未达正式人工标注集，仅作参考** | `retrieval_metrics_after.json` |
| 本轮修复 | P0-4 部分回答（`answerable=true+insufficient=true` 误判、单问题部分回答按拒答）、拒答分类确定性化（T02/T05/sel_14）、关闭混合时 `fallback_local` 标注、nginx 读超时 600s | `docs/UPGRADE_AUDIT_REPORT.md` 第 2 节 |

**仍缺/未测**：T07–T09 原题缺失未执行；检索指标样本 <50；RAGFlow 同 30 题对照未做；FastGPT/模型超时等异常项仅 Mock 单测；3 并发不是压测；LLM 偶发非确定性（`real_11` 曾一次误拒，重跑通过）；延迟较改造前上升（单题约 5–15s）。

## 0.1 现在正在跑什么

| 组件 | 状态 | 入口/说明 |
|---|---|---|
| 自研薄层（Compose 从零构建启动） | **运行中** | `kb-frontend`（nginx 8080→80）、`kb-backend`（8001→8000，容器内 DATA_DIR=/data，卷 `deploy/data`）。镜像 `kb-qa-thin-layer-backend:latest`(1.55GB, python:3.12-slim-bookworm)、`kb-qa-thin-layer-frontend:latest`(73.8MB)。**演示入口 http://localhost:8080** |
| FastGPT 底座 v4.18.3 | **运行中**（12 容器，空载约 2.5 GiB） | `http://localhost:3000`；混合知识库 dataset id `6b257488f8651c104b16160d`（名称「示例院校-混合架构-薄层切片灌入」），经 OpenAPI 建渠道/模型/Key（`deploy/.env` 的 `RAG_API_KEY` 等） |
| 当前知识库数据 | 1 篇真实文档（示例院校培训材料.docx），76 切片，FastGPT 侧 76 条已全部索引 | 演示彩排末尾自动恢复入库 |
| RAGFlow v1.1.0 | 已停止（冒烟完成，节省内存） | `cd base-stacks/RAGFlow/docker && docker compose up -d` 可恢复 |
| 旧宿主机 uvicorn（8000） | 已停（由 Compose 栈取代）；`backend/data` 保留历史结果 | — |

启动日志：`logs/compose_up_20261219.log`、`logs/compose_build_final_20261219.log`、`logs/kb-backend_compose_20261219.log`、`logs/kb-frontend_compose_20261219.log`。

## 1. 能演示什么（全部已实测）

| 能力 | 实测结果 | 原始数据/证据 |
|---|---|---|
| Compose 从零 build + up | 清旧镜像后重新 build 成功；空卷启动 `kb-frontend/kb-backend` Up；`/api/health` 200（llm/embedding/rerank/rag_base 均 ok）；演示页 `GET :8080/` 200；容器日志见上 | `evaluation/results/_compose_build.log`、`logs/compose_build_final_20261219.log` |
| 混合架构端到端 | 薄层解析/OCR 76 切片 → pushData 灌入 FastGPT（一文档一独立集合）→ 等 `indexAmount=76`+5 探针命中后标 ready → 问答走 FastGPT `/api/core/dataset/search`（mixedRecall）→ 薄层严格校验出答案。复测 5/5 通过 | `evaluation/results/compose_5q_retest.json`（5/5，均 `fastgpt_hybrid(mixedRecall)`） |
| 演示彩排全流程 | 空库→上传 40.6s ready→提问 3.98s 带表格出处→库外拒答 2.59s→内部矛盾题 0.43s 列双方出处→低置信 OCR 拒答 4.92s 带原图路径→删除（清 76 薄层+76 FastGPT+删集合）后同题不再命中→恢复 40.8s；总 97.1s | `evaluation/results/demo_rehearsal.json`、`docs/DEMO_SCRIPT.md` |
| 真实文档 15 题（混合架构） | 自动 14/15，唯一「四选一 vs 1 种」字面匹配误报、语义正确（人工复核通过）；公寓矛盾/5G 矛盾均确定性 `internal_contradiction` 拒答 | `evaluation/results/hybrid_run.json/.csv`（run_20261219_020239） |
| 30 题统一选型题库 | **30/30 自动通过**（含 14 道期望拒答题的分类校验：库外/相关无答案/版本冲突/内部矛盾/低置信 OCR） | `evaluation/selection_test_cases.json`、`evaluation/results/selection_run.json/.csv` |
| 四类拒答分类 + 出处 | 已在 Compose 栈复采：库中无相关内容 / 关键事实缺失 / 资料内部矛盾（列出双方出处）/ OCR 低置信度需核对原图（带置信度与原图路径） | `evaluation/results/refusal_four_classes_compose.json`、`refusal_categories.json` |
| 旧版 .doc → LibreOffice headless → docx → 入库 | 6 份真实 .doc 副本 6/6 转换成功、6/6 ready（42 切片）；损坏随机二进制文件被可读性校验拦截并报「疑似乱码或损坏」不假解析 | `evaluation/results/doc_convert_results.json`、`deploy/libreoffice-converter/` |
| OCR 选型 | RapidOCR 1.2.3（PP-OCRv3）为默认；vs PaddleOCR 3.8.0（PP-OCRv6 medium CPU+预处理）15 图关键项 61/61 持平；平均 5.3s vs 24.9s/图；Paddle 可选离线增强 | `evaluation/results/ocr_compare.json`、报告第 17 节 |
| B 档 36 变体 | 36/36 入库（134 切片，37–41s）；22 题跨校/跨年防混淆修复后 22/22 | `evaluation/results/b_variants_results.json`、`b_variants_ground_truth.json` |
| C 档 20 份抽样 | 14/20 ready（12 PDF + 2 图；6 份旧 .doc 当时留待 LibreOffice，现已单独验证 6/6 可转）；23.3s，峰值 RSS 258.7MiB | `evaluation/results/c_samples_results.json` |
| 单元测试 | **42 passed**（含部分回答 6 条、P2 异常 Mock 5 条、B 档回归 3 条、数字矛盾检测 2 条；20:10 时为 21 passed） | `backend/tests/`、`pytest -q` |
| 两档成本与规格建议 | 轻量版按实测 2.56 GiB/FastGPT + 薄层 ≈0.5 GiB → 建议 4C 8GB；深度版 RAGFlow 空载实测 5.3 GiB → 4C 16GB 起 | `docs/COST_ESTIMATE.md` |

### 四类拒答实际原文（最终 Compose 栈，`refusal_four_classes_compose.json`）

| 分类 | 问题 | 实际原因原文 | 展示 |
|---|---|---|---|
| 库中无相关内容 | 量子纠缠通信套餐多少钱？ | `库中无相关内容：未提及量子纠缠通信套餐及其价格` | 标签「拒答 · 库中无相关内容」+ 标准拒答文案 |
| 有相关内容但关键事实缺失 | 新生服务系统登录密码忘了怎么办？ | `关键事实缺失：缺少新生服务系统登录密码忘记后的找回或重置方法` | 标签「拒答 · 有相关内容但关键事实缺失」+ 写明缺什么 |
| 资料内部矛盾 | 公寓一共有几栋楼，男生公寓几栋？ | `资料内部数字自相矛盾：称共 8 个学生公寓，但分项 女生公寓 5 个 + 男生公寓 4 个 合计 9，与总数 8 不一致` | 标签「拒答 · 资料内部矛盾」+ 冲突双方出处（总数 8 vs 分项 5+4=9，带文档/片段） |
| OCR 低置信度需核对原图 | 2022级学生公寓床上用品配置表中棉絮盖胎的规格是多少？ | `回答所依据的证据来自低置信度 OCR 识别（E1（OCR 置信度 0.7102）），为避免给出识别错误的数字/规格，暂不给出确定答案，请核对原图` | 标签「拒答 · OCR 低置信度 · 需核对原图」+ 置信度 + 原图路径 |

## 2. 已知限制（必须向客户说明）

1. **文本/数字型答案可靠，但源材料自身错误/矛盾无法自动修**：内部矛盾目前覆盖规则化「分项和 vs 总数 / 分项和 vs 表内数」两类（公寓、5G 流量）；其它类型的逻辑矛盾仍靠模型，可能不稳定。
2. **OCR**：默认 RapidOCR 的 avg 置信度偏低（0.822 vs Paddle 0.966），存在 `2.5K/条`（漏 g）、「1项/1顶」类噪声；低置信度（<0.75）命中一律拒答并提示确认原图；原图 `200*150GM` 是原文如此（经放大核对），非 OCR 误读。PaddleOCR 更干净但慢 4–5 倍，仅作为可选离线增强，未接入默认服务。
3. **运行纪律（踩坑后加固）**：单测通过 fixture 关闭 `RAG_HYBRID_ENABLED`/`RAG_HYBRID_GC`，避免 pytest 触碰生产 FastGPT；GC 需显式 `RAG_HYBRID_GC=true` 且只清理本程序命名（`·6位hex` 结尾）的集合。曾因未隔离导致测试 GC 误删真实文档的 FastGPT 集合，已通过 `POST /api/documents/{id}/retry` 重灌恢复（42.7s ready，76 条索引），之后复测 5/5 与四类拒答均正常。
4. **FastGPT OSS 版限制**：检索不支持 `scope.filter`（400），因此采用「一文档一集合 + 删除/GC 清理 + 数据映射」保证不命中旧数据；`RAG_DATASET_ID` 必须是本项目专用的混合知识库（GC 会删掉未被映射引用的集合）。`/api/core/ai/model/channel/list` 返回商业版专属错误，但建渠道/模型/知识库/检索可用。
4. **FastGPT 原生解析短板仍在**：不带 OCR、资费表会丢单元格，所以架构锁定为薄层解析后灌入；若客户要底座原生解析需另做补强。
5. **Compose 容器内 .doc 转换不可用**：容器没有 Docker CLI，.doc 会明确报「未找到 docker 命令」；旧版 .doc 需宿主机运行方式（`backend` venv + Docker）或给后端容器挂载 docker socket（安全风险，未默认开启）。
6. **自动判定局限**：30/15 题里自动判定只做关键事实子串匹配，不判同义（「四选一」vs「1种」需人工复核为通过）。
7. **单一模式**：access_level 仅元数据预留，无多用户/RBAC/权限过滤；仅本地演示、无登录鉴权/TLS。
8. **检索与生成依赖外网 API**：对话模型走 `cc.midlight.top` 环境接口、Embedding/Rerank 走硅基流动免费模型（有限流）；正式环境需客户自有 Key/账号/额度（见成本）。
9. **真实客户样本有限**：A 档只有 1 份真实 DOCX（+其内嵌图），B/C 为合成/拟真抽样；对更多真实文档格式、更大数据量未验证。
10. **薄层数据与 FastGPT 数据集一致性**：备份/迁移需同时备份 `deploy/data`（含 fastgpt_map）与 FastGPT 数据卷；删 `deploy/data` 后旧 FastGPT 数据需重灌（GC 会在下次灌入时清理）。

## 3. 交付给客户前还差什么

| 缺口 | 说明/建议动作 |
|---|---|
| 客户自有模型 Key 与账号 | `.env` 里当前是环境提供的临时 Key（对话）与硅基流动 Key；需客户提供自有 LLM/Embedding/Rerank Key 并更换，**大模型 API 费用由客户承担**（当前 embed/rerank 用免费档有限流） |
| 正式服务器与费用 | 本机为临时测试环境，不是客户正式环境；按 `COST_ESTIMATE.md` 规格（轻量 4C8GB 起 / 深度 4C16GB 起）由客户采购与承担费用，并现场做 1–2GB 压测 |
| 30 题双底座同题正式对比 | 30 题已在 FastGPT 混合架构跑 30/30；RAGFlow 只做过 12 题冒烟（9/12），**RAGFlow 同 30 题实测与双口径表未做** |
| 更多真实客户材料验证 | 拿客户其余 A 档材料（多种 Word/PDF/扫描件/图片）重跑 15/30 题；尤其其它版式表格、低质扫描件 |
| B 档 100 份 / C 档完整 175 份压测 | 当前 36 份变体、20 份拟真抽样；完整批量压测（耗时/失败率/内存磁盘）未做 |
| 旧版 .doc/.ppt 批量方案落地 | .doc 单份已通 6/6（宿主机），需容器化部署方案（挂 socket 或独立转换队列服务）；.ppt 仍不支持 |
| 百度智能云 OCR（可选） | 仅方案评估，**未注册未开通**；若客户要用需书面同意数据外传、法务审阅条款、按官网价询价并实测对照 |
| 合规与许可证 | FastGPT 许可证要求保留 LOGO/版权、不得未授权做多租户 SaaS；PyMuPDF 为 AGPL 需法务评估；客户数据外传第三方 API（LLM/Embedding）需知情同意或改本地模型 |
| 生产加固 | 登录/RBAC、HTTPS、备份恢复演练、监控告警、限流与队列（Embedding 免费档 429）、审计日志；`deploy/.env` 与 FastGPT compose 内随机凭据妥善保管/轮换 |

## 4. 关键产物路径速查

| 用途 | 路径 |
|---|---|
| **架构补强审计报告（三检查点/未测项/剩余风险）** | `docs/UPGRADE_AUDIT_REPORT.md` |
| 架构补强回归原始结果 | `evaluation/results/upgrade_*.json|csv`、`partial_answer_tests.json`、`retrieval_metrics_after.json` |
| 选型报告（含 OCR 选型定稿与百度评估） | `docs/SELECTION_REPORT.md` |
| 架构说明 | `docs/ARCHITECTURE.md` |
| 演示脚本 | `docs/DEMO_SCRIPT.md` |
| 部署说明 | `deploy/README_DEPLOY.md` |
| 成本估算 | `docs/COST_ESTIMATE.md` |
| 第三方许可证 | `docs/THIRD_PARTY_NOTICES.md` |
| Compose 与镜像 | `deploy/docker-compose.yml`、`backend/Dockerfile`、`frontend/Dockerfile`、`deploy/libreoffice-converter/` |
| 彩排/复测/拒答原文 | `evaluation/results/demo_rehearsal.json`、`compose_5q_retest.json`、`refusal_four_classes_compose.json`、`refusal_categories.json` |
| 30 题/15 题/双检索/B/C/OCR/.doc | `evaluation/results/selection_run.json`、`hybrid_run.json`、`rag_compare.json`、`ragflow_smoke.json`、`b_variants_results.json`、`c_samples_results.json`、`ocr_compare.json`、`doc_convert_results.json` |
| 容器/构建日志 | `logs/kb-backend_compose_20261219.log`、`logs/kb-frontend_compose_20261219.log`、`logs/compose_build_final_20261219.log`、`logs/compose_up_20261219.log` |
