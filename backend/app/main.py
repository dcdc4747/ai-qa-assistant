"""FastAPI 入口：文档管理、严格问答、自测评估、系统状态。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .config import get_settings
from .schemas import AskRequest, CaseIn, CaseUpdate, RunRequest, VerdictIn
from .services import evaluation, ingest
from .services.qa import LLMNotConfiguredError, QAEngine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    log.info("数据目录: %s | LLM=%s | Embedding=%s | Rerank=%s | 底座=%s",
             s.data_path, s.llm_model or "未配置", s.embedding_model or "未配置",
             s.rerank_model or "未配置", s.rag_platform)
    if s.ingest_pipeline_enabled:
        try:
            from .services.pipeline import get_pipeline

            get_pipeline().start()
            log.info("入库流水线已启动: workers=%s(min=%s,max=%s) ocr=%s embed=%s push=%s index_workers=%s",
                     s.ingest_workers_start, s.ingest_workers_min, s.ingest_workers_max,
                     s.ingest_ocr_processes, s.ingest_embed_concurrency, s.ingest_push_concurrency,
                     s.ingest_index_workers)
        except Exception as exc:  # noqa: BLE001
            log.exception("启动入库流水线失败: %s", exc)
    try:
        yield
    finally:
        if s.ingest_pipeline_enabled:
            try:
                from .services.pipeline import reset_pipeline

                reset_pipeline()
            except Exception:  # noqa: BLE001
                pass


app = FastAPI(title="知识库智能问答助手（自研薄层）", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=False,
    allow_methods=["*"], allow_headers=["*"],
)


def _display_mode() -> str:
    m = (get_settings().display_mode or "demo").strip().lower()
    if m in ("customer", "client", "客户档", "客户"):
        return "customer"
    if m in ("internal", "内部档", "内部"):
        return "internal"
    return "demo"


_CUSTOMER_ASK_KEYS = ("question", "answer", "refused", "insufficient", "refusal_reason", "refusal_category", "latency_ms")


def shape_ask_response(res: dict) -> dict:
    """展示层整形：内部校验已在 QAEngine 完成，这里只决定返回给前端的字段（客户档防抓包看出处）。"""
    mode = _display_mode()
    if mode != "customer":
        out = dict(res)
        out["display_mode"] = mode
        return out
    out = {k: res[k] for k in _CUSTOMER_ASK_KEYS if k in res}
    out["display_mode"] = "customer"
    return out


_CUSTOMER_STRIP_KEYS = ("citations", "evidence", "claims", "conflicts", "warnings", "doc_injection", "retrieval_mode", "validation")


def strip_result_for_customer(row: dict) -> dict:
    if _display_mode() != "customer":
        return row
    out = {k: v for k, v in row.items() if k not in _CUSTOMER_STRIP_KEYS}
    out["display_mode"] = "customer"
    return out


def _mask_key(k: str) -> str:
    if not k:
        return ""
    return (k[:3] + "***" + k[-2:]) if len(k) > 8 else "***"


# ------------------------------- 系统 -------------------------------
@app.get("/api/health")
def health():
    s = get_settings()
    rag_reachable = None
    rag_detail = ""
    try:
        import httpx

        r = httpx.get(s.rag_url.rstrip("/") + "/api/health", timeout=3.0)
        rag_reachable = r.status_code < 500
    except Exception as exc:
        rag_reachable = False
        rag_detail = str(exc)[:120]
    return {
        "status": "ok",
        "time": db.now_iso(),
        "services": {
            "llm_configured": s.llm_configured,
            "embedding_configured": s.embedding_configured,
            "rerank_configured": s.rerank_configured,
            "rag_base_reachable": rag_reachable,
            "rag_detail": rag_detail,
        },
        "documents": len(db.list_documents()),
        "chunks": db.count_chunks(),
        "embedding_fallback_engine": "local-hybrid",
        "display_mode": _display_mode(),
    }


@app.get("/api/settings/status")
def settings_status():
    s = get_settings()
    docs = db.list_documents()
    return {
        "rag_platform": s.rag_platform,
        "rag_url": s.rag_url,
        "rag_api_key_set": bool(s.rag_api_key),
        "rag_hybrid": {"enabled": s.rag_hybrid_enabled, "dataset_id": s.rag_dataset_id,
                       "collection_id": s.rag_collection_id,
                       "mode": "混合架构：薄层解析/OCR 切片经 pushData 灌入 FastGPT，检索走 FastGPT 混合检索"},
        "rag_note": "自研薄层负责解析/OCR/切片/严格校验；FastGPT 底座承载知识库与检索（见 docs/ARCHITECTURE.md）",
        "display_mode": {
            "mode": _display_mode(),
            "label": {"demo": "演示档（展示引用出处与检索证据）", "internal": "内部档（展示引用出处与检索证据）",
                      "customer": "客户档（不显示出处；接口不返回 citations/evidence）"}[_display_mode()],
            "customer_mode": _display_mode() == "customer",
            "switch": "环境变量 DISPLAY_MODE=demo|internal|customer（默认 demo；改后重启生效）",
        },
        "llm": {"base_url": s.llm_base_url, "model": s.llm_model, "api_key_masked": _mask_key(s.llm_api_key),
                "configured": s.llm_configured, "temperature": s.llm_temperature},
        "embedding": {"base_url": s.embedding_base_url, "model": s.embedding_model,
                      "api_key_masked": _mask_key(s.embedding_api_key), "configured": s.embedding_configured,
                      "dim": s.embedding_dim},
        "rerank": {"base_url": s.rerank_base_url, "model": s.rerank_model,
                   "api_key_masked": _mask_key(s.rerank_api_key), "configured": s.rerank_configured,
                   "enabled": s.rerank_enabled},
        "ocr": {"engine": "RapidOCR (onnxruntime, 本地)", "available": _ocr_available()},
        "retrieval": {"top_k": s.top_k, "rerank_top_n": s.rerank_top_n,
                      "mode": "BM25 + 向量(bge-m3) + RRF + 重排(可选)"},
        "data": {"data_dir": str(s.data_path), "documents": len(docs), "chunks": db.count_chunks(),
                 "status_counts": _doc_status_counts(docs)},
    }


def _doc_status_counts(docs: list[dict]) -> dict:
    out: dict[str, int] = {}
    for d in docs:
        out[d["status"]] = out.get(d["status"], 0) + 1
    return out


def _ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except Exception:
        return False


@app.get("/api/ingest/status")
def ingest_status():
    """入库流水线运行状态（队列/并发/自适应/计数器/配置），只读。"""
    s = get_settings()
    out = {"pipeline_enabled": s.ingest_pipeline_enabled}
    try:
        from .services.pipeline import get_pipeline

        out.update(get_pipeline().snapshot())
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:200]
    return out


@app.post("/api/ingest/recover")
def ingest_recover():
    """手动触发过期认领恢复（心跳超时的活动任务 → retryable/failed）。"""
    s = get_settings()
    res = db.recover_stale_documents(s.ingest_claim_lease_seconds, s.ingest_max_attempts)
    try:
        from .services.pipeline import get_pipeline

        get_pipeline().wake()
    except Exception:  # noqa: BLE001
        pass
    return res


@app.post("/api/ingest/gc")
def ingest_gc():
    """批次结束后的独立 GC 阶段（仅在 RAG_HYBRID_GC=true 时生效；分页不完整/异常时不删除）。"""
    try:
        from .services import fastgpt_sync

        return {"result": fastgpt_sync.gc_unmapped_collections()}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(exc)[:300]})


# ------------------------------- 文档管理 -------------------------------
@app.post("/api/documents/upload")
async def upload_documents(
    background: BackgroundTasks,
    files: list[UploadFile] = File(...),
    year: str = Form(""),
    version: str = Form(""),
    access_level: str = Form("team"),
    effective_from: str = Form(""),
    effective_to: str = Form(""),
    scope: str = Form(""),
    batch_id: str = Form(""),
    source_path: str = Form(""),
    source_file_size: str = Form(""),
):
    created = []
    s = get_settings()
    extra_meta = {"effective_from": effective_from.strip() or None, "effective_to": effective_to.strip() or None,
                  "scope": scope.strip() or "unknown", "source_type": "upload", "updated_at": db.now_iso()}
    if source_path.strip():
        extra_meta["source_path"] = source_path.strip()
    if source_file_size.strip():
        try:
            extra_meta["source_file_size"] = int(source_file_size)
        except ValueError:
            pass
    for f in files:
        content = await f.read()
        if not content:
            created.append({"filename": f.filename, "error": "空文件"})
            continue
        if len(content) > 200 * 1024 * 1024:
            created.append({"filename": f.filename, "error": "超过 200MB 单文件限制"})
            continue
        doc = ingest.save_upload(f.filename or "unnamed", content, year=year.strip(),
                                 version=version.strip(), access_level=access_level, extra_meta=extra_meta,
                                 batch_id=batch_id.strip())
        if s.ingest_pipeline_enabled:
            try:
                from .services.pipeline import get_pipeline

                get_pipeline().start()
                get_pipeline().wake()
            except Exception as exc:  # noqa: BLE001
                log.warning("提交入库流水线失败，回退后台任务: %s", exc)
                background.add_task(ingest.process_document, doc["id"])
        else:
            background.add_task(ingest.process_document, doc["id"])
        created.append(doc)
    return {"documents": created}


@app.get("/api/documents")
def documents():
    return {"documents": db.list_documents()}


@app.get("/api/documents/{doc_id}")
def document_detail(doc_id: str):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    return doc


@app.post("/api/documents/{doc_id}/retry")
def retry_document(doc_id: str, background: BackgroundTasks):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    # 重试前清掉旧的残留切片与底座映射，避免半成品/重复灌入
    try:
        from .services import fastgpt_sync

        fastgpt_sync.delete_document(doc_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("重试前清理 FastGPT 旧数据失败: %s", exc)
    db.delete_chunks_for_doc(doc_id)
    s = get_settings()
    if s.ingest_pipeline_enabled:
        ingest.enqueue_document(doc_id)
        return {"ok": True, "doc_id": doc_id, "status": "uploaded"}
    db.update_document(doc_id, status="parsing", progress=0, error="")
    background.add_task(ingest.process_document, doc_id)
    return {"ok": True, "doc_id": doc_id, "status": "parsing"}


@app.delete("/api/documents/{doc_id}")
def delete_doc(doc_id: str):
    res = ingest.delete_document(doc_id)
    if not res.get("deleted"):
        raise HTTPException(404, "文档不存在")
    return res


@app.get("/api/documents/{doc_id}/chunks")
def doc_chunks(doc_id: str):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    chunks = []
    for c in db.list_chunks(doc_id):
        chunks.append({
            "id": c["id"], "seq": c["seq"], "type": c["type"], "question": c["question"],
            "answer": c["answer"], "text": c["text"], "page": c["page"], "section": c["section"],
            "ocr_conf": c["ocr_conf"], "dim": c["dim"], "meta": c["meta"],
        })
    return {"document": doc, "chunks": chunks}


# ------------------------------- 问答 -------------------------------
@app.post("/api/chat/ask")
def ask(req: AskRequest):
    try:
        res = QAEngine().chat(req.question, session_id=req.session_id)
    except LLMNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"code": "llm_not_configured", "message": str(exc)})
    return shape_ask_response(res)


@app.get("/api/audit/{request_id}")
def audit_detail(request_id: str):
    """内部审计：客户档下不对外暴露（防通过审计接口反推出处）；内部记录本身始终写入。"""
    if _display_mode() == "customer":
        raise HTTPException(404, "not found")
    row = db.get_qa_audit(request_id)
    if not row:
        raise HTTPException(404, "审计记录不存在")
    return row


# ------------------------------- 测试评估 -------------------------------
@app.get("/api/eval/cases")
def eval_cases():
    return {"cases": db.list_cases()}


@app.post("/api/eval/cases")
def eval_create_case(body: CaseIn):
    return db.create_case(body.model_dump())


@app.put("/api/eval/cases/{cid}")
def eval_update_case(cid: str, body: CaseUpdate):
    if not db.get_case(cid):
        raise HTTPException(404, "测试题不存在")
    return db.update_case(cid, body.model_dump(exclude_none=True))


@app.delete("/api/eval/cases/{cid}")
def eval_delete_case(cid: str):
    if not db.delete_case(cid):
        raise HTTPException(404, "测试题不存在")
    return {"ok": True}


@app.post("/api/eval/run")
def eval_run(body: RunRequest | None = None):
    try:
        out = evaluation.run_cases(body.case_ids if body else None)
    except LLMNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"code": "llm_not_configured", "message": str(exc)})
    if _display_mode() == "customer":  # 客户档同样不返回出处/证据字段
        out = {**out, "results": [strip_result_for_customer(r) for r in out.get("results", [])]}
    return out


@app.get("/api/eval/results")
def eval_results(run_group: str | None = Query(default=None)):
    return {"results": [strip_result_for_customer(r) for r in db.list_results(run_group)]}


@app.patch("/api/eval/results/{rid}")
def eval_verdict(rid: str, body: VerdictIn):
    if not db.update_result_verdict(rid, body.manual_verdict):
        raise HTTPException(400, "判定值必须是 pending/pass/fail 或记录不存在")
    return {"ok": True}


@app.get("/api/eval/stats")
def eval_stats(run_group: str | None = Query(default=None)):
    return evaluation.stats(run_group)


@app.get("/api/eval/export")
def eval_export(run_group: str | None = Query(default=None)):
    csv_text = evaluation.export_csv(run_group)
    return PlainTextResponse(csv_text, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=eval_results.csv"})


# ------------------------------- 前端静态文件 -------------------------------
_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=str(_dist / "assets")), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404, "not found")
        target = _dist / full_path
        if full_path and target.is_file():
            return FileResponse(str(target))
        return FileResponse(str(_dist / "index.html"))
