# 演示脚本（DEMO_SCRIPT）— 全流程彩排实录

> 演示入口：**http://localhost:8080**（Compose 的 nginx 前端，`/api` 反代到后端容器 8001→8000）
> 彩排实测：2026-12-19 20:07（GMT+8），从空知识库开始全程 **97.1 秒**；原始记录 `evaluation/results/demo_rehearsal.json`，复现脚本 `evaluation/run_demo_rehearsal.py http://127.0.0.1:8080`。
> 前置检查：`docker compose -f deploy/docker-compose.yml ps` 两容器 Up；FastGPT 12 容器在 `localhost:3000`；`curl http://localhost:8080/api/health` 返回 `status ok, rag_base_reachable true`。

## 0. 演示前准备（30 秒）

1. 浏览器打开 `http://localhost:8080`，左上角确认侧栏底部三个绿点：对话模型、向量模型、FastGPT 底座在线；顶栏显示「N 篇文档 · N 个切片」。
2. 进入「文档管理」：若知识库已有旧文档，逐条点「删除」（演示从新文档开始；删除会同步清 FastGPT 索引并返回验证）。
3. 备一张「新增资料」：现场上传用 `evaluation/customer_samples/示例院校培训材料.docx`（或任何新拿到的 DOCX/PDF/图片，流程相同）。

## 1. 上传新文档 → 看入库状态（约 40 秒）

- 操作：文档管理 → 拖入 .docx（可填年份 2024）→「上传并入库」。卡片状态依次 `解析中 → 切片中/向量化中（同步 FastGPT 灌入）→ 已完成`。
- 彩排实测：上传请求 193 ms，状态到 `ready` **40.6 秒**（其中薄层解析/OCR/向量化约 15–20 s；FastGPT 76 条切片全部 Embedding 完成（`indexAmount=76`）并跨切片探针检索验证后，才标 ready）；**76 个切片** = 问答对 44 / 正文 24 / 表格 3 / OCR 5；自动识别年份 2024。
- 可点「查看切片」展示：`1、…吗？` 编号问答被识别为「问答对」；3 张表为「表格」（表头+行对应）；5 张内嵌图是「OCR 文字」并带置信度（3 条低置信度标黄）。
- 旁白要点：入库不是「返回 200 就算完」——Embedding/FastGPT 索引任一失败会标红 `failed` 并写原因，不写入可检索切片。

## 2. 提问 → 看回答与真实出处（约 4 秒）

- 操作：进入「智能问答」，输入：**`5G+套餐月租多少钱？`**
- 彩排实测（3.98 s，检索模式 `fastgpt_hybrid(mixedRecall)`）：
  - 回答：**「5G+套餐月租为88元。」**
  - 事实点：`5G+套餐月租为88元。` → 证据 `E1`
  - 引用卡片：`[E1] 示例院校培训材料.docx`，类型**表格**，片段为资费表整表（含 `| 5G+ 88元 | 200G/月 | …`）
  - 绿色徽标「已通过证据与数字校验」；展开「检索证据」可见 FastGPT 返回的每条片段（dense/bm25/rrf 分数、类型、年份口径）。
- 可追加一问展示换问法/跨条目（可选，约 3–5 秒）：`5G+套餐的师生集团网通话是多少分钟？` → 「700分钟」，引用同为表格。

## 3. 库外拒答（带分类原因，约 3–4 秒）

- 操作：输入：**`量子纠缠通信套餐多少钱？`**
- 彩排实测（2.59 s）：
  - 琥珀色拒答卡片标签：**「拒答 · 库中无相关内容」**
  - 原因：`库中无相关内容：量子纠缠通信套餐的资费信息`
  - 正文：标准拒答文案「抱歉，目前知识库中没有找到足够可靠的资料来确认这个问题。……」
- 旁白：库里没依据就不编，拒答会给出「哪一类、缺什么」。

## 4. 内部矛盾题（确定性校验 + 列出两个出处，约 0.4 秒）

- 操作：输入：**`公寓一共有几栋楼，男生公寓几栋？`**
- 彩排实测（0.43 s，未调用大模型，规则命中）：
  - 标签：**「拒答 · 资料内部矛盾」**
  - 原因：`资料内部数字自相矛盾：称共 8 个学生公寓，但分项 女生公寓 5 个 + 男生公寓 4 个 合计 9，与总数 8 不一致`
  - 冲突卡片（双方出处）：
    - 出处 A（E1，`示例院校培训材料.docx`）：「共有8个学生公寓」— 原文：「某职业学院一共有8个学生公寓，其中女生公寓5个、男生公寓4个。」
    - 出处 B（E1）：「女生公寓 5 个 + 男生公寓 4 个」— 同一句原文片段。
  - 标签显示：总数口径 8 ｜ 分项合计 9。
- 可追加（可选）：**`5G套餐包含多少流量？`** → 「资料内部矛盾」（表内 120G/月 vs 注释 20G+50G=70G，同样列出表与注释两处出处）。
- 旁白：这是服务端确定性规则（分项和 vs 总数、分项和 vs 表内总数），不靠模型自觉，所以每次结果一致。

## 5. 低置信度 OCR 拒答（需核对原图，约 5 秒，可选加演）

- 操作：输入：**`2022级学生公寓床上用品配置表中棉絮盖胎的规格是多少？`**
- 彩排实测（4.92 s）：
  - 标签：**「拒答 · OCR 低置信度 · 需核对原图」**
  - 原因：`回答所依据的证据来自低置信度 OCR 识别（E1（OCR 置信度 0.7102）），…请核对原图`
  - 来源卡片：`[E1] 示例院校培训材料.docx`，OCR 置信度 0.7102，原图路径 `backend/data/images/doc_…_3.png`；提示「数字/规格可能识别有误，需核对原图后人工确认」。
- 注：该原图里表格本身印的就是 `200*150GM`（我们放大原图核对过），但低置信度仍强制拒答并提示人工核对，这是设计内的保守策略。

## 6. 删除文档 → 同题不再命中（约 3.3 秒）

- 操作：回「文档管理」→ 该文档「删除」→ 确认。返回：
  - `chunks_removed: 76`，`remaining_chunks_in_store: 0`
  - `fastgpt: {fastgpt_data_total: 76, removed: 76, failed: [], collections_deleted: [{ok: true}]}`
  - `verified_not_retrievable: true`（同时删薄层切片/向量、FastGPT 数据与集合、原文件与图片）
- 再回「智能问答」问同一题 **`5G+套餐月租多少钱？`**：
  - 彩排实测（含删除共 3.29 s）：标签 **「拒答 · 库中无相关内容」**；原因：`知识库中未检索到任何相关片段`；证据 0 条。
- 旁白：删文档不是只删列表——索引同步清，删后同一问题立即不再命中。

## 7. 收尾／恢复演示数据

- 彩排末尾脚本自动重新上传真实文档，约 40 s 后 `ready`、`fastgpt_pushed=76`；复问 `5G+套餐月租多少钱？` → 「88元」，引用 1 条。当前线上状态即此（知识库有 1 篇真实文档、76 切片）。
- 如现场要换别的文档，重复第 1–6 步即可（未见过的新文档同样流程，已在合成样例「蓝鲸通信 2025 宽带手册」上验证泛化）。

## 8. 备用动作与故障兜底

| 现象 | 处理 |
|---|---|
| 上传后 60 s 仍停在向量化中 | 看文档卡片是否已转 `failed` 并显示原因（Embedding 限流/网络）；点「重试」 |
| 对话模型报未配置 | 页面会明确提示（503 `llm_not_configured`），不返回假回答；检查 `deploy/.env` 的 `LLM_*` 后 `docker compose up -d --force-recreate backend` |
| FastGPT 底座离线 | 侧栏「FastGPT 底座」变灰；薄层会降级本地混合检索并在回答 `warnings` 里明示「FastGPT 检索失败已降级本地检索」，不会悄悄换路径 |
| 想现场演示 .doc 转换 | 仅宿主机运行方式支持（容器内无 docker CLI，会明确报「未找到 docker 命令」）；见 `deploy/README_DEPLOY.md` |

---

## 演示前 10 分钟自检（2026-12-19 增补，逐项打勾）

> 只做检查与必要补救，不改功能。全部命令在项目根目录 `D:/孔总项目/ai智能问答助手` 下、任意终端（Git Bash 即可）执行。

### ① 容器状态（约 1 分钟）
```bash
docker compose -f deploy/docker-compose.yml ps --format '{{.Name}} {{.Status}} {{.Ports}}'
# 期望：kb-backend Up ... 8001->8000；kb-frontend Up ... 8080->80
docker ps --format '{{.Names}} {{.Status}}' | grep -E '^fastgpt' | wc -l
# 期望：12（fastgpt-app/plugin/mongo/rustfs/pg/redis/aiproxy/code-sandbox/opensandbox-server/volume-manager/agent-sandbox-proxy/aiproxy-pg）
docker ps --format '{{.Names}} {{.Status}}' | grep -E 'fastgpt-(app|pg|plugin|mongo|rustfs|redis|aiproxy)'
# 期望均有 Up，除 app/sandbox-proxy 外带 (healthy)
```
- 若 `kb-*` 没起来：`cd deploy && docker compose up -d`（镜像已构建，无需 rebuild）。
- 若 FastGPT 缺容器：`cd base-stacks/fastgpt-run && docker compose up -d`。
- Docker Desktop 必须由本机桌面启动（命令行/沙箱里启动会失败）；若 `docker info` 连不上，先手动打开 Docker Desktop 等鲸鱼变绿。

### ② 健康检查（约 30 秒）
```bash
curl -s http://localhost:8080/api/health
# 期望 JSON：{"status":"ok",... "services":{"llm_configured":true,"embedding_configured":true,"rerank_configured":true,"rag_base_reachable":true,...},"documents":1,"chunks":76,... "display_mode":"demo"}
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8080/        # 期望 200
curl -s http://localhost:8080/api/settings/status | head -c 400         # 可看 display_mode 当前档位
```
- 三项 `*_configured` 任一为 false → 检查 `deploy/.env` 的对应 Key/URL（LLM_* / EMBEDDING_* / RERANK_*）后 `docker compose up -d --force-recreate backend`。
- `rag_base_reachable` 为 false → FastGPT 没起或 3000 不通（见 ①补救）。

### ③ 知识库文档数 / 切片数（约 30 秒）
```bash
curl -s http://localhost:8080/api/documents | python -c "import sys,json; [print(d['filename'],d['status'],d['chunk_count'],d['meta'].get('fastgpt_pushed'),d['meta'].get('fastgpt_indexed_verified')) for d in json.load(sys.stdin)['documents']]"
# 期望演示前状态（单人演示）：示例院校培训材料.docx ready 76 76 True
```
- 期望 `ready` 且 `chunk_count=76`、`fastgpt_pushed=76`、`fastgpt_indexed_verified=True`。
- 如果为空/想重来：文档管理页删除旧文档 → 现场按演示第 1 步上传；或直接跑 `python evaluation/run_demo_rehearsal.py http://127.0.0.1:8080` 会自动走全流程并恢复数据（约 100 秒）。
- 若显示 `failed`：点「重试」并看红色失败原因；常见是 Embedding 429/网络，重试即可。

### ④ `.doc` 现场演示的宿主机备选方式（约 2 分钟）
- 现状：**Compose 的后端容器内没有 Docker CLI，不能调用 LibreOffice 转换器**；在 8080 页面上传 `.doc` 会得到明确失败（错误含「未找到 docker 命令」）。现场如要演示旧版 `.doc` 转换，用宿主机方式（端口 8000，与 Compose 的 8001/8080 不冲突）：
```bash
# 确认转换器镜像还在（方案A未删它）
docker images kb-lo-convert:7.x        # 期望 kb-lo-convert 7.x 648MB
cd backend
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 浏览器开 http://127.0.0.1:8000/ （FastAPI 托管 frontend/dist；使用 backend/data 旧库，RAG_URL 走 localhost:3000）
# 上传 evaluation/c_samples/legacy_01.doc 演示：状态 ready 即转换+入库成功；可在「查看切片」看到旧 .doc 正文
```
- 宿主机方式用单独的 `backend/data` 库（与 Compose 的 `deploy/data` 不同）；演示完 `.doc` 后回到 8080 即可，互不影响。
- 若不想现场开两个环境：只口头说明并展示已保存证据 `evaluation/results/doc_convert_results.json`（6/6 转换成功、42 切片）。

### ⑤ FastGPT 离线降级提示（约 1 分钟）
- 现象：若 FastGPT 挂了（3000 不通），侧栏「FastGPT 底座」红/灰、`/api/health` 的 `rag_base_reachable=false`；此时问答仍然可用，但走**本地降级检索**：回答下方出现蓝色信息条 `FastGPT 检索失败已降级本地检索：…`，检索徽标显示 `fallback_local(bm25+dense+rerank)`，页面会明示，不是悄悄换路径。
- 现场话术：先说明这是设计好的显式降级；需要恢复完整混合链路时执行 `cd base-stacks/fastgpt-run && docker compose up -d` 等 12 容器 Up，再问一题确认 `retrieval_mode` 回到 `fastgpt_hybrid(mixedRecall)`。
- 检查当前是否处于降级：提问后看 `warnings` 是否为空 / 检索徽标是否含 `fallback_local`。

### ⑥ 显示模式确认（约 10 秒）
- `grep ^DISPLAY_MODE deploy/.env` 期望 `DISPLAY_MODE=demo`（演示/内部档：显示引用卡片与检索证据；客户档 `customer` 时接口不返回 citations/evidence、界面不出处，拒答只显示人话原因）。现场客户演示若要求隐藏出处，改成 `DISPLAY_MODE=customer` 后 `cd deploy && docker compose up -d --force-recreate backend`，等 `/api/health` 的 `display_mode` 变 `customer`；演示完改回 `demo`。

### ⑦ 备用问题清单（按演示环节备份；括号为期望结果）

| 用途 | 备用问题 | 期望 |
|---|---|---|
| 精确数字 | 5G+套餐月租多少钱？ / 示例奖学金多少钱？ | 88元 / 800元，带表格或正文引用 |
| 换问法 | 学校给新生的报到日期是哪天？ / 新生服务系统什么时候开放？ | 2025年9月1日 / 2025-07-01 00:00 至 2025-09-10 23:59 |
| 跨条目 | 5G+套餐包含多少全国流量、多少省内流量和多少定向流量？ | 30G / 120G / 30G（引用表格） |
| 表格 | 5G+套餐的师生集团网通话是多少分钟？ | 700分钟（5G+ 行，不能串到 5G 套餐） |
| 图片 OCR | 学校有哪些二级学院？ / 入学纪念礼包充值100元可以选择几种礼品？ | 8 个学院名单 / 1种礼品（四选一），引用类型 ocr |
| 相似对象 | 5G套餐和5G+套餐的月租分别是多少？ | 68元 / 88元，不混淆 |
| 库外拒答（①库中无相关内容） | 量子纠缠通信套餐多少钱？ / 学校食堂几点开门？ / 学校游泳馆的开放时间是？ | 拒答·库中无相关内容，附原因 |
| 相关无答案（②关键事实缺失） | 新生服务系统登录密码忘了怎么办？ / 学生公寓几点关门？ | 拒答·关键事实缺失，写明缺什么 |
| 内部矛盾（③资料内部矛盾） | 公寓一共有几栋楼，男生公寓几栋？ / 5G套餐包含多少流量？ | 拒答·资料内部矛盾，列双方出处（8 vs 5+4=9；120G vs 20G+50G=70G），约 0.4–0.6 s |
| OCR 低置信度（④需核对原图） | 2022级学生公寓床上用品配置表中棉絮盖胎的规格是多少？ / 示例示例曲目的曲作者是谁？ | 拒答·OCR 低置信度·需核对原图（conf 0.7102 / 0.6438），附原图路径 |
| 版本冲突（如上传 2023 旧版通知后） | 某职业学院新生服务系统什么时候开放？（不带年份） | 拒答·资料内部矛盾（年份口径 2023 vs 2024），列双方出处 |
| 删除验证 | 删除文档后重问「5G+套餐月租多少钱？」 | 拒答·库中无相关内容（无片段命中） |

### ⑧ 开场前最后 30 秒
- 浏览器打开 `http://localhost:8080`，确认侧栏三个绿点；`文档管理` 可见 1 篇 ready、76 切片；`系统设置` 显示显示模式=演示档、FastGPT 在线。
- 提前打开 `docs/DEMO_SCRIPT.md` 第 1–7 步，照稿演示；总时长约 1.5–2 分钟（不含上传等待 40 s，可边等边讲切片/校验机制）。
