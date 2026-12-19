# 架构说明（ARCHITECTURE）

> 更新时间：2026-12-19 22:20（架构补强 P0–P2 落地后同步：分层检索/查询理解/多轮会话/审计/证据状态/集中配置；混合架构底座描述沿用 20:25 版）。上一版「FastGPT 检索 API 尚未接入」的描述已作废。

## 1. 总览（当前真实架构：混合式）

```
┌──────────── 浏览器（Vue 3 + TS 浅色卡片，nginx 8080 → 静态 dist）────────────┐
│  智能问答  |  文档管理  |  测试评估  |  系统设置                               │
└───────────────┬────────────────────────────────────────────────────────────┘
                │ /api（nginx 反代 → kb-backend 8001→8000）
┌───────────────▼──────────── 自研薄层 backend（FastAPI，Docker 内 Python 3.12）──────────────┐
│ main.py（路由 / 显示模式整形 / 审计接口 / 失败语义）                                        │
│ services:                                                                                   │
│   parser.py    DOCX(段落/表格/内嵌图) · PDF(文本/表格/扫描页渲染) · 图片 · TXT               │
│                · 旧版 .doc → LibreOffice headless（容器 kb-lo-convert:7.x）转 docx 再解析   │
│   ocr.py       RapidOCR 1.2.3（PP-OCRv3 ONNX，本机 CPU）；PaddleOCR 为离线可选增强（未启用）  │
│   chunker.py   问答对整条切分 · 表格保表头 · OCR 独立片 · 正文 450 字聚合 · 年份/版本提取    │
│   embedding.py 硅基流动 /embeddings（BAAI/bge-m3，1024 维；分批 + 429 重试 + 400 二分重试）  │
│   ingest.py    解析→切片→全部向量化成功→写库→【混合灌入】→全量索引门禁→ready；任一失败 failed│
│   fastgpt_sync.py  ★混合架构对接：一文档一集合 pushData 灌入 / search / 映射还原 /         │
│                    全量索引等待(wait_indexed) / 删除数据+集合 / GC 未映射旧集合              │
│   query_understanding.py  规范化 / 意图(9类+置信度) / 规则改写(总查询≤3) / 指代消解         │
│   retrieval_pipeline.py  分层检索：向量Top30+BM25Top30+改写mixedRecall → RRF(k=60) →      │
│                    意图加权 → bge-reranker-v2-m3 → Top10 → 相邻切片扩展 → 最终证据≤10       │
│   retriever.py  本地混合检索（BM25+向量+RRF+rerank）：仅作 FastGPT 异常/关闭时显式降级兜底    │
│   session_service.py 多轮会话状态（sessions/session_turns；仅 VERIFIED 写确认实体）          │
│   guard.py      注入规则检测 / 证据行清洗 / 数据围栏                                         │
│   qa.py         注入防护→检索→充分性预判+最多2轮补充检索→算术矛盾→证据清洗→LLM(JSON)        │
│                 →引用/数字单位/实体属性/词面/意图校验→失败重写1次→冲突/低置信OCR/部分回答   │
│   validators.py 引用查真、数字+单位绑定、实体+属性绑定(表头列感知)、词面支撑、跨年份冲突、    │
│                 确定性内部矛盾、意图-证据匹配(PROCEDURE)、OCR 低置信保护                       │
│   evaluation.py 真实执行自测题、期望拒答分类校验、人工判定、CSV 导出                          │
│ SQLite(data/app.db)：documents / chunks / fastgpt_map / sessions / session_turns /          │
│                     qa_audit / test_cases / test_results                                    │
│ 文件：data/uploads(原件) · data/images(抽取图/原图路径) · data/converted(.doc 转换产物)      │
└───────────────┬────────────────────────────────────────────────────────────────────────────┘
                │ 已接入（非预留）: Authorization: Bearer RAG_API_KEY
                │  写入: POST /api/core/dataset/data/pushData（薄层切片原文逐条灌入）
                │  检索: POST /api/core/dataset/search（向量 embedding / 全文 fullTextRecall / 改写 mixedRecall；rerank 关闭，由薄层统一 rerank）
                │  管理: collection/create/text、collection/delete、collection/detail、data/v2/list
┌───────────────▼──────────── 开源底座 FastGPT v4.18.3（独立 Compose，12 容器）──────────────┐
│ 混合专用知识库 dataset：RAG_DATASET_ID（「示例院校-混合架构-薄层切片灌入」）                 │
│ 每篇文档 = 一个独立 FastGPT 集合（名称 <文件名前24字>·<docId后6位hex>）；切片以 q 全文入库   │
│ 12 容器：fastgpt-app / plugin / code-sandbox / opensandbox-server / volume-manager /        │
│          agent-sandbox-proxy / aiproxy(+pg) / mongo / redis / rustfs / fastgpt-pg(pgvector)  │
│ 入口 http://localhost:3000 · 部署目录 base-stacks/fastgpt-run · 模型：bge-m3 + gpt-6-sol      │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

**分工现状（与任务书「混合式」锁定一致）**

| 环节 | 负责方 | 说明 |
|---|---|---|
| 解析 / 切片 / OCR / 表格 / .doc 转换 | **自研薄层** | FastGPT 原生解析无 OCR、资费表会丢单元格，故不走其原生解析 |
| 向量化（入库切片） | 自研薄层（bge-m3）+ FastGPT 灌入后用同一 bge-m3 建索引 | 两侧同模型 1024 维；灌入后等 `indexAmount==切片数` 才 ready |
| 知识库存储与检索 | **FastGPT 底座** | `dataset/search`：向量 `embedding` Top30 + 全文 `fullTextRecall` Top30 + 改写 `mixedRecall`；证据片段经 `fastgpt_map` 还原元数据；RRF/重排/扩展/充分性预判在薄层 `retrieval_pipeline.py` 完成 |
| 严格校验 / 拒答 / 冲突 / 矛盾 / 分类 | **自研薄层** | 引用查真、数字单位绑定、实体属性绑定、词面支撑、意图-证据匹配、算术一致性、低置信 OCR 拒答、部分回答，全部服务端程序化 |
| 查询理解 / 多轮 / 审计 / 显示模式 | 自研薄层 | `query_understanding.py`、`session_service.py`、`qa_audit`、`DISPLAY_MODE`；前端 Vue 3 + TS；Compose 里 nginx 容器 8080 |

> 降级策略：FastGPT 检索调用**抛异常/不可达**，或 `RAG_HYBRID_ENABLED=false` 时，才降级到薄层本地混合检索（BM25+bge-m3+RRF+rerank），并在 `retrieval_mode="fallback_local(...)"` 与 `warnings` 中明示，界面也会显示；属于显式降级，不冒充 FastGPT。

## 2. 数据模型（SQLite：`data/app.db`）

- `documents`：id、filename、file_type、size_bytes、status（uploaded/parsing/chunking/embedding/ready/failed）、progress、error、year、version、source_status、access_level、upload_time、chunk_count、meta。
  - meta 里记录：`warnings`、`chunk_types`、`vector_model`、`vector_dim`、`fastgpt_pushed`、`fastgpt_collection_id`、`fastgpt_indexed_verified`、`fastgpt_index_info`（present/indexAmount/probes_ok/waited_ms）、`fastgpt_gc_removed`、`fastgpt_synced`、`fastgpt_data_count`、`stored_path`。
- `chunks`：id、doc_id、seq、type（qa/table/ocr/text）、question、answer、text、page、section、ocr_conf、embed(float32 1024d BLOB)、dim、meta（image_path / low_confidence / pattern / source / heading 等）。
- `fastgpt_map`：**data_id（PK）**、doc_id、chunk_id、meta（collection_id、doc_id、doc_name、page、section、type、year、version、access_level、ocr_conf、old_confidence、image_path、question）。
  - FastGPT 检索返回的 data id → 这里还原出带文档/页码/类型/年份/OCR 置信度的证据；未命中的旧集合残留 dataId 会被忽略并计入 warnings，且由 GC 清理。
- `test_cases`：category、question、standard_answer、key_facts、expect_refusal、**expected_category**（期望拒答分类）、allow_evidence、grading_rule。
- `test_results`：run_group、question、answer、refused、insufficient、refusal_reason、**refusal_category**、claims、citations、evidence、conflicts、latency_ms、auto_verdict/auto_note、manual_verdict。
- `sessions`（P1-4）：session_id(PK)、state(JSON：`active_topic / entities / active_entities / last_entity_confidence / recent_attributes / pending_entities / last_updated_turn`)、created_at、updated_at。**仅 VERIFIED 轮次写确认实体**；拒答只写 `pending_entities`；明确切换实体（即使拒答）清旧实体。
- `session_turns`（P1-4）：id、session_id、turn_id、question、normalized_question、resolved_question、answer、evidence_status、refused、verified、resolution(JSON)、state_before(JSON)、state_after(JSON)、created_at。用于复盘每轮状态变化（M06 历史冲突验证即查 `turn2.state_before`）。
- `qa_audit`（P2）：request_id(PK)、session_id、turn_id、question、normalized_question、resolved_question、intent、intent_confidence、query_rewrites、vector_candidates、bm25_candidates、merged_candidates、reranked_candidates、expanded_chunks、final_evidence_ids、claims、validation_result、evidence_status、refusal_type、answer、latency_ms、stages_ms、created_at。客户档下仍写入，但 `/api/audit/{request_id}` 返回 404。

## 3. 解析与切片规则

| 输入 | 处理 |
|---|---|
| DOCX | python-docx 按文档流遍历段落/表格；内嵌图片经 `a:blip r:embed` 抽出保存 → OCR |
| PDF | PyMuPDF 抽文本；`page.find_tables()` 抽表；页面文字 <40 字判为扫描页 → 200dpi 渲染 → 整页 OCR |
| 图片 | PNG/JPG/BMP/WEBP/TIFF 直接 OCR |
| 旧版 `.doc` | 文件头预检（OLE/RTF/HTML/docx）→ Docker 调 `kb-lo-convert:7.x`（debian + libreoffice-writer-nogui）`--headless --convert-to docx` → 产物可读性校验（乱码/损坏占比 ≥0.6 拦截）→ 按 DOCX 继续解析。失败如实报「旧版 .doc 转换失败：…」。`.ppt/.xls` 仍明确不支持 |
| 问答对 | ① `问：/答：`；② 编号问题（疑问词/问号）后直接跟答案（不要求「答：」）；③ 冒号结尾的客户异议陈述 + 后续话术。整条一片 |
| 表格 | markdown 保留表头；>1200 字按行拆分且每片重复表头；前导短句作为 context 一起向量化 |
| OCR | 独立 ocr 片；记录 image_path、avg/min 置信度；avg<0.75 或 min<0.5 标 `low_confidence` 并写 warnings |
| 正文 | 同节内容聚合 ≤450 字/片，节标题作 section |

年份/版本：文件名与正文前 3000 字正则提取，仅作元数据，**不因年份新自动认定有效**。

**OCR 引擎**：默认 **RapidOCR 1.2.3（`rapidocr-onnxruntime`，PP-OCRv3 ONNX，CPU）**；**PaddleOCR 3.8.0（PP-OCRv6 medium，CPU，关闭 oneDNN）+ 放大/去噪/CLAHE/锐化**保留为离线可选增强（`backend/.venv-paddle` + `evaluation/paddle_ocr_worker.py`，未接入默认在线链路）。选型依据见 `docs/SELECTION_REPORT.md` 第 17 节（15 图关键项 61/61 持平；5.3s vs 24.9s/图）。

## 4. 入库流水线（含 FastGPT 灌入与索引门禁）

`POST /api/documents/upload` → 落盘 `data/uploads/{doc_id}.{ext}` + 建 documents 行 → 后台 `ingest.process_document`（全局串行锁）：

1. `parsing`(10%)：`parse_file`（含 .doc 转换、OCR；OCR/转换失败抛错）→ 提取 year/version。
2. `chunking`(30%)：`chunk_blocks` → 问答对整条 / 表格 / OCR / 正文切片；无任何切片 → 失败。
3. `embedding`(45→90%)：对每个切片文本（前置 `文档：{文件名}`）分批调用 bge-m3；失败重试/400 二分重试，仍失败→`failed`，**不落库、不灌入**。
4. 写 `chunks`（含 1024 维向量 BLOB）；`fastgpt_map` 为空时进入混合灌入：
   - `fastgpt_sync.push_document`：`collection/create/text` 建独立集合（占位）→ 删占位 → `pushData` 逐条灌入（q=切片全文）→ 写 `fastgpt_map`（dataId→元数据，含 collection_id/image_path）→ 若 `RAG_HYBRID_GC=true` 清理该专用数据集中「未被当前映射引用且名称以 `·6位hex` 结尾」的旧集合。
   - `wait_indexed`：① `data/v2/list` 分页（每页上限 30）确认全部 dataId 在库；② `collection/detail` 的 `indexAmount == 切片数` 且 `errorCount==0`；③ 跨切片抽样 5 条探针文本调用 `dataset/search` 均命中本批 dataId；再静置 2s → 通过才写 `status=ready, progress=100`。
5. 任一环节异常：`status=failed` + `error`（如「FastGPT 同步失败: …」「FastGPT 切片索引未全部完成…」），可点「重试」。
6. 「重试」`POST /api/documents/{id}/retry`：先删旧 FastGPT 数据/集合/映射，清空本地 chunks 后按上面流程重跑。

## 5. 严格问答流水线（`qa.py`）

> 对外入口 `POST /api/chat/ask`（`QAEngine.chat`）：会话加载 → 指代消解（可能直接 `CLARIFY`）→ `_answer_core` → 会话状态更新 → 审计落库 → 显示模式整形（`main.shape_ask_response`）。`QAEngine.ask` 为单轮底层入口（评测脚本/对照实验用，不读写会话）。

0. 若显式传入 `evidence_override`（对照实验/单测用）：跳过检索，直接进入校验流程。
1. **输入防护**：空/超长→422/拒答；命中注入规则（忽略指令、系统提示词、泄露密钥、角色覆盖/越狱、要求跳过证据等）→ 直接拒答，不调模型；`refusal_category=safety_block`、`evidence_status=BLOCKED`。
2. **查询理解（P1-1）**：规范化（全角转半角/去尾标点）→ 意图识别 9 类（PRICE/PROCEDURE/MATERIALS/PURPOSE/DEFINITION/CONDITION/COMPARISON/TROUBLESHOOTING/UNKNOWN，置信度阈值 0.65）→ 规则改写（`build_rewrite_plan`，总查询数 ≤ `QUERY_REWRITE_MAX=3`，含原始问题，不擅自加业务条件）。
3. **分层检索（P0-1/P0-2/P1-2/P1-3，`retrieval_pipeline.py`）**：
   - 向量 Top30（`fastgpt_sync.search_raw mode=embedding`）+ BM25 Top30（`mode=fullTextRecall`）独立召回；
   - 每条改写做 `mixedRecall`（≤2 条改写）；
   - RRF(k=60) 融合去重 → 候选池 ≤ `MERGED_CANDIDATE_MAX=50`；意图偏好词仅给极小加权（≤0.003，不改原始分）；
   - `bge-reranker-v2-m3` 重排（失败显式 warning 并按 RRF 排序）→ `RERANK_TOP_K=10`；
   - 相邻切片扩展（同文档同章节；表格只并同表头 context 续片）→ 最终证据 ≤ `FINAL_EVIDENCE_MAX=10`。
   - FastGPT 抛异常/不可达，或 `RAG_HYBRID_ENABLED=false`：显式降级本地 `retriever.search`，`retrieval_mode=fallback_local(...)` 且 warnings 明示。
4. **充分性预判 + 补充检索**：`_assess_sufficiency` 用关键术语覆盖 + rerank 分判断；不足则最多 `RESCUE_RETRIEVAL_ROUNDS=2` 轮补充检索（同义扩展词 + 扩大相邻侧），`_merge_evidence` 合并去重（可能超过 10 条，受提示词 10000 字预算截断）。
5. **证据清洗**：逐行注入检测，命中行替换占位；外部文本以 `<data_not_instructions>` 围栏写入提示词。
6. **确定性算术一致性校验**（不依赖模型，命中即拒答并列双方出处）：
   - 规则 A 分项和 vs 总数：如「共 8 个学生公寓，女生 5 个 + 男生 4 个=9」→ `internal_contradiction / internal_conflict`。
   - 规则 B 分项和 vs 表内总数：如「5G套餐表 120G/月」vs「20G全国+50G省内=70G」。
7. **结构化生成（部分回答 P0-4）**：system prompt 要求只依据证据、只输出 JSON `{answerable, answer, claims:[{text, evidence_ids}], insufficient, refusal_reason, missing_facts}`；多子问题且证据只覆盖一部分时必须 `answerable=true、insufficient=false`，只陈述有证据部分并把缺失子问题写入 `missing_facts`；refusal_reason 用「库中无相关内容：」或「关键事实缺失：」前缀。
   - 兼容处理：模型常把部分可答同时标 `answerable=true` 与 `insufficient=true`，服务端只要看到 `answerable=true` 且有 `answer+claims` 就进入下面同一套严格校验；**单子问题（非多子问题）却声称部分回答**时视为所问事实缺失，按拒答处理（重写一次仍如此 → `EVIDENCE_INCOMPLETE`）。
   - `debug.llm_attempts` 记录每次尝试的 answerable/insufficient/answer/claims/missing_facts/validation_errors，便于审计复盘。
8. **服务端校验（不依赖模型自觉）**：
   - 引用：claims 非空；每条有 evidence_ids 且必须在本次证据集合中（拦截编造 ID）；answer 非空。
   - 数字+单位绑定：数字+单位须在「被引用的证据」原文中找到且单位一致（全角/空格/千分位/同义单位归一）；允许问题中显式给出的 `20xx年` 前提。
   - 实体+属性绑定：表头列感知，拦截串套餐/串对象（如把 5G+ 的 88 元写给 5G、把年费当月租）。
   - 意图-证据匹配（PROCEDURE）：所引证据必须有一行同时包含目标对象与办理/申请/开通动作，且不是在讲会员权益/礼包领取。
   - 词面支撑：claim 与引用证据字符二元组重合率 <0.18 → 判缺乏原文支撑。
   - 失败把错误清单反馈给模型重试**一次**；仍失败 → `validation_failed / VALIDATION_FAILED` 拒答。
9. **年份/版本冲突**：问题写明年份时只在该年口径内判；否则看高相关证据跨年且其它年份不支持关键数字 → `version_conflict / internal_conflict`，`conflicts[].sources` 给双方出处。模型判 insufficient 且证据跨年份 → 归 `internal_conflict` 并列出各年来源。
10. **低置信度 OCR 拒答**：回答若引用了 `low_confidence`（avg<0.75 或 min<0.5）OCR 证据 → `ocr_low_confidence / OCR_UNCERTAIN`，原文拒答并附 `conflicts[]`（置信度、片段、原图路径）。
11. **部分回答输出**：校验通过且 `missing_facts` 非空 → `partial=true`，answer 追加人话说明（“知识库中未找到以下信息的可靠依据，暂时无法确认：…”），不回填缺失事实。
12. **输出字段**：`answer / refused / insufficient / refusal_code / refusal_category / evidence_status / claims / citations / conflicts / evidence / missing_facts / partial / retrieval_mode / warnings / validation / attempts / latency_ms / model / doc_injection / retrieval_debug / request_id / session_id / …`。
    - **内部证据状态 `evidence_status`**：`VERIFIED / OUT_OF_SCOPE / RETRIEVAL_MISS / EVIDENCE_INCOMPLETE / CONFLICT / OCR_UNCERTAIN / CLARIFY / BLOCKED / VALIDATION_FAILED`。
    - **对外拒答分类 `refusal_category`**：`no_relevant_content`（库中无相关）/ `key_fact_missing`（有关内容但缺关键事实）/ `internal_conflict`（资料内部矛盾）/ `ocr_low_confidence`（OCR 低置信度需核对原图）/ `safety_block` / `validation_failed` / `ambiguous_reference` / `invalid_question`。分类由 `_classify_insufficient` 确定性判断：以“问题对象是否被证据覆盖、缺失的是否只是所问事实”为主判据（`_ASPECT_TERMS` 词表），不再只信模型自选前缀；与证据零字面重叠判 `no_relevant_content`。
    - 默认拒答文案逐字保留「抱歉，目前知识库中没有找到足够可靠的资料…」；冲突拒答用单独文案并提示人工核验出处；指代不明直接返回澄清问句。

## 6. 删除与一致性

`DELETE /api/documents/{id}`：
1. `fastgpt_sync.delete_document`：按 `fastgpt_map` 逐条 `data/delete` 删 FastGPT 数据 → `collection/delete {collectionIds:[cid]}` 删该文档集合 → 删映射；
2. 删本地 `chunks`（含向量）、`documents` 行，清理 uploads 原件、抽取图片与转换产物；
3. 返回 `chunks_removed / remaining_chunks_in_store / fastgpt{data_total, removed, failed, collections_deleted} / verified_not_retrievable`（本地与 FastGPT 均清干净才为 true）。
4. 检索时 `fastgpt_map` 无记录直接返回「知识库为空/无切片」，不会命中已删数据；本地检索只加载 `status='ready'` 文档切片。

## 7. 失败语义（不静默）

| 场景 | 行为 |
|---|---|
| Embedding 失败/重试后仍失败/返回条数不符 | 文档 `failed` + 原因；不写 chunks、不灌 FastGPT；可重试 |
| FastGPT push / 建集合失败 / 索引门禁超时（150s） | 文档 `failed` + 原因（不把「已 push 部分」当 ready） |
| 文档无可解析文本 / OCR 全部失败 / .doc 转换失败（含乱码校验） | `failed` + 具体原因 |
| 对话模型未配置 | `/api/chat/ask` 返回 503 `{code:"llm_not_configured", message}`，前端明确提示，不返回假答案 |
| FastGPT 检索调用异常/离线 | 自动降级本地混合检索，`retrieval_mode=fallback_local(...)` + `warnings` 明示（界面可见） |
| 重排/查询向量失败（仅本地降级路径） | 降级排序并在 warnings 明示 |
| FastGPT 旧集合残留 | 映射缺失的命中忽略并计入 warnings；`RAG_HYBRID_GC=true` 时 GC 清理（仅清本项目命名格式 `·6位hex` 的未映射集合） |

## 8. 前端（`frontend/src/views`）

- **ChatView**：提问；回答卡片（绿标「已通过证据与数字校验」、claims+证据编号、引用卡片、检索证据调试）；拒答卡片按 `refusal_category` 显示四类标签（库中无相关内容 / 有相关内容但关键事实缺失 / 资料内部矛盾 / OCR 低置信度需核对原图）或安全/校验拦截；冲突/低置信卡片列出双方出处（含文档/页码/片段/OCR 置信度/原图路径/总数与分项合计）；warnings 区展示降级或 OCR 提示。
- **DocsView**：上传（多选，年份/版本/access_level 元数据）、状态进度（uploaded/parsing/chunking/embedding/ready/failed）、警告、失败原因、重试、删除（显示同步清 FastGPT 的验证结果）、切片抽屉（类型/页码/OCR 置信度/低置信标记/向量维度/图片路径）。
- **EvalView**：测试题 CRUD（含期望拒答分类 `expected_category`）、运行全部/单题、结果明细、自动判定（拒答分类须匹配期望）与人工判定、统计、CSV 导出。
- **SettingsView**：底座 FastGPT 状态与地址、LLM/Embedding/Rerank（Key 脱敏）、OCR 引擎、检索参数、数据目录与文档/切片数、健康状态。
- 浅色主题 `frontend/src/styles/main.css`；nginx（`frontend/nginx.conf`）8080 静态托管并反代 `/api` → `backend:8000`，`client_max_body_size 220m`，读/写超时 600s（30 题同步评测约 190s，原 180s 会 504，已放宽并实测）。

## 9. FastGPT 接入（已接入，不再是预留）

- **环境变量**（`deploy/.env.example`）：`RAG_PLATFORM=fastgpt`、`RAG_URL`、`RAG_API_KEY`、`RAG_HYBRID_ENABLED=true`、`RAG_DATASET_ID=<混合专用数据集 id>`、`RAG_HYBRID_GC=true|false`（默认 false；仅本项目专用数据集可开）；`RAG_COLLECTION_ID` 为兼容保留字段，实际按文档自动建集合。
- **底座侧一次性准备**（已实测步骤，详见 `docs/SELECTION_REPORT.md` 第 3 节）：
  1. 账号登录（v4.18.3：`GET /api/support/user/account/preLogin?username=root` 取预登录码 → `POST /api/support/user/account/loginByPassword`，body: username、password=SHA256(密码)、code=预登录码，保存 cookie）；
  2. `POST /api/support/openapi/create` 创建 API Key（写入 `RAG_API_KEY`）；
  3. `POST /api/core/ai/model/channel/create` 建渠道（siliconflow 硅基流动：`base_url=https://api.siliconflow.cn/v1`、models `BAAI/bge-m3` 等；midlight-llm：`https://cc.midlight.top/v1`、`gpt-6-sol`），`POST /api/core/ai/model/create` 建 embedding 模型与 llm 模型；
  4. `POST /api/core/dataset/create` 建**专用混合数据集**（vectorModelId=embedding、agentModelId=llm），id 写入 `RAG_DATASET_ID`。
- **薄层调用清单**（OpenAPI 兼容，`Authorization: Bearer <RAG_API_KEY>`）：`data/pushData`（灌入）、`dataset/search`（检索）、`collection/create/text`、`collection/delete`、`collection/detail`、`collection/listV2`、`collection/listV2`+`data/v2/list`（索引门禁）、`data/delete`。
- **OSS 版限制与已实现对策**：
  - `scope.filter.collectionIds` 返回 400（Dataset search filters are not supported in this edition）→ 检索整个专用数据集；靠「一文档一集合 + 删文档删集合 + GC 未映射旧集合」保证不命中旧数据。
  - `data/v2/list` 每页最多 30 条、不返回 indexStatus → 分页读取 + `collection/detail.indexAmount` + 探针检索三重门禁判断索引完成。
  - `/api/core/ai/model/channel/list` 返回商业版专属错误（读写渠道/模型/数据集/检索接口本身可用，不受影响）。
  - `RAG_DATASET_ID` 必须是本项目专用数据集；不要与客户其它知识库混用（GC 会清理其中符合本项目命名 `·6位hex` 的未映射集合）。
- **回归保障**：`backend/app/services/fastgpt_sync.py` 为唯一对接模块；`pytest` 通过 fixture 强制 `RAG_HYBRID_ENABLED=false`、`RAG_HYBRID_GC=false`，单测不会触碰真实 FastGPT（已验证 pytest 前后集合数不变）。

## 10. 展示层显示模式（`DISPLAY_MODE`，只改展示不改校验）

- 环境变量 `DISPLAY_MODE=demo|internal|customer`（默认 `demo`；写入 `deploy/.env`，改后 `docker compose up -d --force-recreate backend` 生效）。
  - `demo`（默认演示档）/ `internal`：`/api/chat/ask` 返回完整字段；界面显示 claims 证据编号、引用出处卡片、检索证据调试、warnings、冲突双方出处。
  - `customer`（客户档）：**内部校验一分不减**（claims/引用查真/数字单位绑定/词面支撑/算术矛盾/冲突/低置信 OCR 拒答全部照常执行）；仅在响应出口做字段剥离——`/api/chat/ask` 只返回 `question / answer / refused / insufficient / refusal_reason / refusal_category / latency_ms / display_mode`，**不返回 `citations / evidence / claims / conflicts / warnings / retrieval_mode / validation`**（防抓包看出处）；`/api/eval/run` 与 `/api/eval/results` 同样剥离这些字段。前端 ChatView 按响应 `display_mode=customer` 隐藏引用卡片、claims 证据编号、检索证据折叠、冲突详情与 warnings，只保留回答、绿标「内容已核验」与人话拒答原因（含四类中文标签）。
- 实现位置：`backend/app/config.py`（`display_mode`）、`backend/app/main.py`（`shape_ask_response`、`strip_result_for_customer`、`/api/settings/status.display_mode`、`/api/health.display_mode`）、`frontend/src/views/ChatView.vue`（`isCustomer()` 守卫）、`SettingsView.vue`（显示当前模式与切换说明）。
- 实测证据：`evaluation/results/display_mode_demo_ask.json`（demo 响应含 citations/evidence/claims/conflicts/validation）、`display_mode_customer_ask.json`（仅 8 个字段）、`display_mode_customer_refusal.json`（库外拒答：refused=true / refusal_category=no_relevant_content / 无 citations/evidence）、`display_mode_summary.json`（字段差异与断言）。

## 11. 部署形态

- **Compose（当前演示）**：`deploy/docker-compose.yml`：`kb-backend`（8001→8000，镜像 `kb-qa-thin-layer-backend`，`DATA_DIR=/data` 卷 `./data:/data`，`RAG_URL=http://host.docker.internal:3000`）、`kb-frontend`（8080→80 nginx）。FastGPT 独立在 `base-stacks/fastgpt-run`（12 容器）。`.doc` 转换需 Docker CLI，容器内不可用（明确报「未找到 docker 命令」）；宿主机 venv 方式可用。详见 `deploy/README_DEPLOY.md`。
- **宿主机 venv 方式（用于 .doc 转换/开发）**：`cd backend && .venv/Scripts/python -m uvicorn app.main:app --port 8000`（前端由 FastAPI 托管 `frontend/dist`）；此方式可调用本机 Docker 的 `kb-lo-convert:7.x`。

## 12. 查询理解与多轮会话（P1-1/P1-4）

- `query_understanding.py`
  - `normalize_question`：全角→半角、空白归一、去尾标点。
  - `classify_intent`：规则加权 + 置信度，输出 `intent / confidence / matched / threshold_met`；低于 `INTENT_CONFIDENCE_THRESHOLD=0.65` 退回 UNKNOWN。
  - `build_rewrite_plan`：原始问题 + 意图模板同义扩展，总数受 `QUERY_REWRITE_MAX=3` 限制（含原始问题）。
  - `extract_entities`：识别 `5G+套餐 / 5G套餐 / 校园卡(→校园通信卡) / 宽带` 等业务实体。
  - `resolve_reference`：显式指代（`那个套餐/它/第N种/那N元的呢`）解析；候选 >1 或置信度不足 → `clarify=true`，返回澄清问句与候选列表。
- `session_service.py`：`load_or_create_session` / `update_state_after_turn`。仅 `VERIFIED` 轮次写 `entities / active_entities / recent_attributes`；拒答只把本轮提到的实体写入 `pending_entities`（不参与指代自动消解）；用户明确切换到另一实体（即使本轮拒答）会清空旧实体，防“那个”错继承。每轮写入 `session_turns`（含 `state_before/state_after`）。
- **历史回答不作为事实证据**：`_answer_core` 不接收历史回答/会话属性作为证据，每轮必须重新检索 + 校验（M06 实测：注入 `recent_attributes=99元` 后仍以当前证据 88 元回答）。

## 13. 证据状态与审计（P2-1）

- 内部 `evidence_status`：`VERIFIED`（校验通过）/ `OUT_OF_SCOPE` / `RETRIEVAL_MISS`（无证据或库外）/ `EVIDENCE_INCOMPLETE`（有相关内容但缺关键事实）/ `CONFLICT`（跨年版本或算术矛盾）/ `OCR_UNCERTAIN`（低置信 OCR）/ `CLARIFY`（指代不明）/ `BLOCKED`（注入拦截）/ `VALIDATION_FAILED`（校验重写后仍失败）。
- 对外 `refusal_category` 兼容四类：`no_relevant_content / key_fact_missing / internal_conflict / ocr_low_confidence`，另加 `safety_block / validation_failed / ambiguous_reference / invalid_question`。
- 审计：`qa._write_audit` 每次 `/api/chat/ask`（含澄清）写 `qa_audit`；`GET /api/audit/{request_id}`（demo/internal 档）返回 intent、rewrites、vector/bm25/merged/reranked/expanded、final_evidence_ids、claims、validation_result、evidence_status、refusal_type、answer、latency_ms、stages_ms 等 23 字段；不存在返回 404；客户档统一 404（内部记录仍写）。
- 实测：`evaluation/results/upgrade_audit_api.json`（7/7 200 + 404 检查）。

## 14. 集中配置项（`backend/app/config.py`，均可用环境变量/`deploy/.env` 覆盖）

| 分组 | 变量（默认值） | 说明 |
|---|---|---|
| 检索候选池 | `VECTOR_TOP_K=30`、`BM25_TOP_K=30`、`MERGED_CANDIDATE_MAX=50`、`RERANK_TOP_K=10`、`FINAL_EVIDENCE_MAX=10`、`RERANK_MAX_CANDIDATES=30` | 分层检索各阶段上限 |
| 开关 | `LAYERED_RETRIEVAL_ENABLED=true`、`NEIGHBOR_EXPAND_ENABLED=true`、`NEIGHBOR_EXPAND_SIDE=1` | 分层检索/相邻扩展 |
| 查询理解 | `QUERY_REWRITE_ENABLED=true`、`QUERY_REWRITE_MAX=3`、`RESCUE_RETRIEVAL_ROUNDS=2`、`INTENT_CONFIDENCE_THRESHOLD=0.65` | 改写/补充检索/意图阈值 |
| 多轮 | `COREFERENCE_AUTO_THRESHOLD=0.85`、`COREFERENCE_CLARIFY_THRESHOLD=0.65`、`SESSION_HISTORY_TURNS=5` | 指代消解阈值/历史保留 |
| 审计/显示 | `AUDIT_LOG_ENABLED=true`、`DISPLAY_MODE=demo` | 审计开关/显示模式 |
| 混合底座 | `RAG_HYBRID_ENABLED`、`RAG_DATASET_ID`、`RAG_HYBRID_GC=false`（`.env` 设 true） | 见第 9 节 |
| 模型 | `LLM_*`、`EMBEDDING_*`、`RERANK_ENABLED=true` 等 | 见 `.env.example` |

## 15. 本轮（架构补强）关键行为说明

- **部分回答（P0-4）**：`_looks_multi_part` 按“多个属性词/分隔词/分别·各是”判断多子问题；仅多子问题时允许 `missing_facts` 部分回答；单子问题缺所问事实一律拒答。校验与完整回答完全一致。
- **拒答分类确定性**：`_classify_insufficient` 以 `_key_terms` 覆盖为准：无任何覆盖或未被覆盖词含“对象类词”（不在 `_ASPECT_TERMS`）→ `no_relevant_content`；否则 `key_fact_missing`。避免模型把“校园卡怎么办”写成库外、把“学生公寓几点关门”写成库外。
- **显式降级**：`RAG_HYBRID_ENABLED=false` 或 FastGPT 异常 → `retrieval_mode=fallback_local(...)` + warnings。
- **测试**：`backend/tests/` 共 42 passed（含 `test_partial_answer.py` 6 条、`test_p2_exceptions.py` 5 条 Mock 异常项）。回归证据与三检查点见 `docs/UPGRADE_AUDIT_REPORT.md`。

## 16. 已知限制（架构层）

- 检索指标 N=22 自动 gold（<50 人工标注集），不宣称正式达标；RAGFlow 同 30 题对照未做。
- 补充检索合并后证据数可能超过 `FINAL_EVIDENCE_MAX`（T03 15 / T05 13），受提示词 10000 字预算截断。
- LLM 非确定性（temperature=0 仍偶发拒答/措辞差异）；自动判定只做关键事实子串匹配。
- `/api/audit` 无鉴权（仅客户档 404 防护），上线前需加鉴权/内网限制。
- 同步评测耗时约 190s/30 题，nginx 已放宽 600s；更长题库建议异步化。

