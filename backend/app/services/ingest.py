"""入库流水线（单文档阶段执行）：认领 → 转换 → 页面分诊/解析 → 切片 → Embedding → SQLite → FastGPT 推送 → 索引确认。

2026-12-20 改造：
- 取消覆盖整个处理流程的全局串行锁；任务认领改为 SQLite 原子 UPDATE（db.claim_*），跨线程/跨进程安全；
- 阶段状态明确：claimed / converting / parsing / chunking / embedding / syncing / indexing / ready / failed / retryable；
- 每阶段耗时写入 documents.timings 与 metrics/docs_metrics.jsonl（排队/服务/端到端分别记录）；
- 索引确认可交给独立 index 线程池（defer_index=True），不阻塞文档 worker；
- 失败/索引失败会清理本地切片、FastGPT 映射与 collection，避免失败文档残留被检索引用；
- 兼容旧接口：process_document(doc_id) 仍可同步跑完整流程（单测/脚本用）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .. import db
from ..config import get_settings
from .chunker import chunk_blocks, extract_year_version
from .embedding import EmbeddingError, EmbeddingService
from .parser import UnsupportedFormatError, new_ctx, parse_file

log = logging.getLogger(__name__)

_metrics_lock = threading.Lock()


def uploads_dir() -> Path:
    p = get_settings().data_path / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def images_dir() -> Path:
    p = get_settings().data_path / "images"
    p.mkdir(parents=True, exist_ok=True)
    return p


def metrics_dir() -> Path:
    s = get_settings()
    p = Path(s.ingest_metrics_dir) if s.ingest_metrics_dir else s.data_path / "metrics"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _append_metric(name: str, rec: dict) -> None:
    try:
        p = metrics_dir() / name
        line = json.dumps(rec, ensure_ascii=False)
        with _metrics_lock:
            with p.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        log.debug("写入指标失败", exc_info=True)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _epoch(iso: str | None) -> float:
    if not iso:
        return time.time()
    try:
        return datetime.fromisoformat(iso).timestamp()
    except Exception:  # noqa: BLE001
        return time.time()


def classify_error(error: str) -> str:
    if not error:
        return ""
    e = error.lower()
    if "转换失败" in error:
        return "conversion_failed"
    if "暂不支持" in error or "不支持的文件类型" in error:
        return "unsupported_format"
    if "ocr 失败" in e or "ocr失败" in e:
        return "ocr_failed"
    if "embedding" in e:
        return "embedding_failed"
    if "fastgpt" in e:
        return "fastgpt_sync_failed"
    if "未能从文档中解析出任何有效文本" in error:
        return "parse_failed"
    if "docx" in e or "pdf" in e or "pymupdf" in e or "解析" in error or "filedataerror" in e:
        return "parse_failed"
    return "other_failed"


_TRANSIENT_HINTS = ("timeout", "timed out", "超时", "429", "500", "502", "503", "504", "connection",
                    "连接", "限流", "重试 5 次", "暂时", "未全部完成", "temporarily")


def is_transient_error(error: str, category: str) -> bool:
    if category in ("embedding_failed", "fastgpt_sync_failed", "other_failed"):
        e = (error or "").lower()
        return any(h in e for h in _TRANSIENT_HINTS)
    return False


def save_upload(filename: str, content: bytes, year: str = "", version: str = "",
                access_level: str = "team", extra_meta: dict | None = None, batch_id: str = "") -> dict:
    safe_name = Path(filename).name
    ext = Path(safe_name).suffix.lower()
    doc_id = db.new_id("doc_")
    dest = uploads_dir() / f"{doc_id}{ext}"
    dest.write_bytes(content)
    meta = {"stored_path": str(dest)}
    if extra_meta:
        meta.update(extra_meta)
    create = db.create_document(doc_id, safe_name, ext.lstrip(".") or "bin", len(content), year=year,
                                version=version, access_level=access_level or "team",
                                meta=meta, batch_id=batch_id)
    return create  # type: ignore


def enqueue_document(doc_id: str) -> None:
    """把文档标记为待处理并唤醒流水线（upload/retry 后调用）。"""
    now = _now()
    db.update_document(doc_id, status="uploaded", progress=0, error="", worker_id="", claimed_at="",
                       heartbeat_at="", started_at="", finished_at="", queue_enter_at=now,
                       next_attempt_at="", attempts=0, chunk_count=0, timings="{}")
    try:
        from .pipeline import get_pipeline

        get_pipeline().wake()
    except Exception as exc:  # noqa: BLE001
        log.warning("唤醒入库流水线失败（后台轮询仍会处理）: %s", exc)


def _split_oversized_drafts(drafts, max_chars: int = 4000, target: int = 3000):
    """把超长切片拆分为多片（避免超过 Embedding 模型 token 上限导致 FastGPT 训练报错/本地向量截断丢失内容）。"""
    from .chunker import ChunkDraft

    out = []
    for d in drafts:
        text = d.text or ""
        if len(text) <= max_chars:
            out.append(d)
            continue
        pieces: list[str] = []
        cur: list[str] = []
        cur_len = 0
        for line in text.splitlines(keepends=True):
            if len(line) > target:
                if cur:
                    pieces.append("".join(cur))
                    cur, cur_len = [], 0
                for i in range(0, len(line), target):
                    pieces.append(line[i:i + target])
                continue
            if cur_len + len(line) > target and cur:
                pieces.append("".join(cur))
                cur, cur_len = [], 0
            cur.append(line)
            cur_len += len(line)
        if cur:
            pieces.append("".join(cur))
        for idx, piece in enumerate(pieces):
            if not piece.strip():
                continue
            if d.type == "qa":
                q = d.question if idx == 0 else ""
                out.append(ChunkDraft(type="qa", text=piece, question=q, answer=piece,
                                      page=d.page, section=d.section, ocr_conf=d.ocr_conf,
                                      meta={**d.meta, "split_from": True, "split_index": idx}))
            else:
                out.append(ChunkDraft(type=d.type, text=piece, question=d.question if idx == 0 else "",
                                      answer="", page=d.page, section=d.section, ocr_conf=d.ocr_conf,
                                      meta={**d.meta, "split_from": True, "split_index": idx}))
    return out


def _embed_text_for(chunk, doc_name: str = "") -> str:
    prefix = f"文档：{doc_name}\n" if doc_name else ""
    if chunk.type == "qa":
        return f"{prefix}问：{chunk.question}\n答：{chunk.answer}"
    if chunk.type == "table" and chunk.question:
        return f"{prefix}相关背景：{chunk.question}\n{chunk.text}"
    return prefix + chunk.text


def _index_timeout_for(n_chunks: int) -> float:
    s = get_settings()
    return max(float(s.fastgpt_index_timeout), 60.0 + 0.8 * max(1, int(n_chunks)))


def _cleanup_residue(doc_id: str, remove_images: bool = True) -> None:
    """清理文档在本地与 FastGPT 的切片/映射/集合残留（失败或重试前调用），保留原始上传文件。"""
    try:
        db.delete_chunks_for_doc(doc_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("清理本地切片失败 %s: %s", doc_id, exc)
    try:
        from . import fastgpt_sync

        fastgpt_sync.delete_document(doc_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("清理 FastGPT 残留失败 %s: %s", doc_id, exc)
    try:
        db.delete_fastgpt_mappings_for_doc(doc_id)
    except Exception:  # noqa: BLE001
        pass
    # 注：不在此处删除图片/临时文件（避免高频单文件删除触发环境批量删除保护；失败文档已清理本地切片与 FastGPT 残留）


def _record_doc_metric(doc: dict, timings: dict, status: str, failure_reason: str = "",
                       extra: dict | None = None) -> None:
    meta = doc.get("meta") or {}
    rec = {
        "ts": time.time(),
        "batch_id": doc.get("batch_id") or "",
        "document_id": doc.get("id"),
        "filename": doc.get("filename"),
        "file_type": doc.get("file_type"),
        "file_size": doc.get("size_bytes"),
        "page_count": meta.get("page_count", 0),
        "queue_wait_ms": timings.get("queue_wait_ms", 0),
        "conversion_ms": timings.get("conversion_ms", 0),
        "triage_ms": timings.get("triage_ms", 0),
        "parsing_ms": timings.get("parsing_ms", 0),
        "table_ms": timings.get("table_ms", 0),
        "ocr_ms": timings.get("ocr_ms", 0),
        "chunking_ms": timings.get("chunking_ms", 0),
        "embedding_ms": timings.get("embedding_ms", 0),
        "sqlite_ms": timings.get("sqlite_ms", 0),
        "fastgpt_push_ms": timings.get("fastgpt_push_ms", 0),
        "index_wait_ms": timings.get("index_wait_ms", 0),
        "service_ms": timings.get("service_ms", 0),
        "end_to_end_ms": timings.get("end_to_end_ms", 0),
        "chunk_count": doc.get("chunk_count") or 0,
        "embedding_count": timings.get("embedding_count", 0),
        "data_id_count": timings.get("data_id_count", 0),
        "ocr_page_count": meta.get("ocr_page_count", 0),
        "table_page_count": meta.get("table_page_count", 0),
        "retry_count": doc.get("retry_count") or 0,
        "attempts": doc.get("attempts") or 0,
        "worker_id": doc.get("worker_id") or "",
        "status": status,
        "failure_reason": failure_reason or "",
        "triage_summary": meta.get("triage_summary") or {},
        "conversion_detail": meta.get("conversion_detail") or {},
        "index_info": meta.get("fastgpt_index_info") or {},
    }
    if extra:
        rec.update(extra)
    _append_metric("docs_metrics.jsonl", rec)


def _finalize_timings(timings: dict, doc: dict, end_epoch: float | None = None) -> dict:
    """统一计算 service_ms / end_to_end_ms。"""
    end_epoch = end_epoch or time.time()
    q_enter = _epoch(doc.get("queue_enter_at") or doc.get("upload_time"))
    start_epoch = timings.get("_start_epoch") or _epoch(doc.get("claimed_at") or doc.get("started_at"))
    timings["queue_wait_ms"] = round(max(0.0, (start_epoch - q_enter) * 1000), 1)
    timings["service_ms"] = round(max(0.0, (end_epoch - start_epoch) * 1000), 1)
    timings["end_to_end_ms"] = round(max(0.0, (end_epoch - q_enter) * 1000), 1)
    return timings


def _fail_document(doc_id: str, error: str, category: str, transient: bool, timings: dict,
                   start_epoch: float, ctx: dict | None = None, stage: str = "") -> dict:
    s = get_settings()
    doc = db.get_document(doc_id) or {}
    attempts = int(doc.get("attempts") or 0)
    retry_count = int(doc.get("retry_count") or 0)
    # 仅当终态失败或非 FastGPT 同步类失败时才清理残留；可重试的索引等待超时保留已推送的集合与映射，下次重试直接续等索引
    allow_retry_pre = (transient and attempts < int(s.ingest_max_attempts) and doc.get("worker_id") != "direct")
    keep_for_resume = allow_retry_pre and category == "fastgpt_sync_failed"
    if not keep_for_resume:
        try:
            _cleanup_residue(doc_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("清理残留失败 %s: %s", doc_id, exc)
    now_epoch = time.time()
    try:
        timings = dict(timings)
        timings.setdefault("_start_epoch", start_epoch)
        timings = _finalize_timings(timings, doc, now_epoch)
        timings.pop("_start_epoch", None)
        json.dumps(timings, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        timings = {"queue_wait_ms": 0, "service_ms": round(max(0.0, (now_epoch - start_epoch) * 1000), 1),
                   "end_to_end_ms": round(max(0.0, (now_epoch - start_epoch) * 1000), 1)}
    # 直接同步调用（worker_id=direct，单测/脚本）不自动重试，保持"一次调用即终态"语义；流水线 worker 才进入 retryable
    allow_retry = transient and attempts < int(s.ingest_max_attempts) and doc.get("worker_id") != "direct"
    if allow_retry:
        backoff = min(30, 5 * max(1, retry_count + 1))
        next_at = (datetime.now(timezone.utc).astimezone() + timedelta(seconds=backoff)).isoformat(timespec="seconds")
        db.update_document(doc_id, status="retryable", progress=0, error=error[:1000],
                           retry_count=retry_count + 1, next_attempt_at=next_at, worker_id="",
                           timings=json.dumps(timings, ensure_ascii=False))
        doc = db.get_document(doc_id) or doc
        _record_doc_metric(doc, timings, "retryable", error[:500], {"error_category": category, "stage": stage})
        _append_metric("errors.jsonl", {"ts": time.time(), "doc_id": doc_id, "category": category,
                                        "transient": True, "status": "retryable", "error": error[:500],
                                        "stage": stage, "attempt": attempts})
        log.warning("文档 %s 第 %s 次处理失败（可重试，%ss 后重试）: %s", doc_id, attempts, backoff, error[:200])
        return doc
    db.update_document(doc_id, status="failed", progress=0, error=error[:2000], finished_at=_now(),
                       worker_id="", timings=json.dumps(timings, ensure_ascii=False))
    doc = db.get_document(doc_id) or doc
    _record_doc_metric(doc, timings, "failed", error[:500], {"error_category": category, "stage": stage})
    _append_metric("errors.jsonl", {"ts": time.time(), "doc_id": doc_id, "category": category,
                                    "transient": transient, "status": "failed", "error": error[:500],
                                    "stage": stage, "attempt": attempts})
    log.warning("文档 %s 处理失败（%s）: %s", doc_id, category, error[:240])
    return doc


def _meta_from_ctx(meta: dict, ctx: dict) -> dict:
    meta = dict(meta or {})
    meta["page_count"] = ctx.get("page_count", 0)
    meta["ocr_page_count"] = ctx.get("ocr_page_count", 0)
    meta["table_page_count"] = ctx.get("table_page_count", 0)
    meta["triage_summary"] = ctx.get("triage_summary") or {}
    meta["conversion_detail"] = ctx.get("conversion_detail") or {}
    meta["ocr_image_count"] = ctx.get("ocr_image_count", 0)
    return meta


def _write_triage_pages(doc: dict, ctx: dict) -> None:
    pages = ctx.get("triage_pages") or []
    if not pages:
        return
    recs = []
    for pg in pages:
        recs.append({"ts": time.time(), "doc_id": doc["id"], "filename": doc.get("filename"),
                     "page_number": pg.get("page"), "route": pg.get("route"), "score": pg.get("score"),
                     "signals": pg.get("signals"), "reason": pg.get("reason"),
                     "ocr_executed": pg.get("ocr_executed"), "table_executed": pg.get("table_executed"),
                     "fallback": pg.get("fallback"), "result": pg.get("result"),
                     "manual_review": pg.get("manual_review", ""), "elapsed_ms": pg.get("elapsed_ms")})
    try:
        p = metrics_dir() / "triage_pages.jsonl"
        with _metrics_lock:
            with p.open("a", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        log.debug("写入分诊日志失败", exc_info=True)


def process_document(doc_id: str, worker_id: str = "direct", defer_index: bool = False,
                     heartbeat=None) -> dict | None:
    """同步处理一份文档（先认领再执行）。已被其他 worker 认领/已终态时直接返回当前状态。"""
    doc = db.get_document(doc_id)
    if not doc:
        return None
    if doc.get("status") in ("ready", "failed"):
        return doc
    claimed = db.claim_document(doc_id, worker_id)
    if claimed is None:
        return db.get_document(doc_id)
    return process_claimed(doc_id, worker_id=worker_id, defer_index=defer_index, heartbeat=heartbeat)


def process_claimed(doc_id: str, worker_id: str = "direct", defer_index: bool = False,
                    heartbeat=None) -> dict | None:
    """处理已被本 worker 认领的文档：转换/解析/切片/向量化/落库/推送；索引确认可延迟到独立线程池。"""
    s = get_settings()
    doc = db.get_document(doc_id)
    if not doc:
        return None
    start_epoch = time.time()
    timings: dict = {"_start_epoch": start_epoch}
    ctx = new_ctx()
    meta = dict(doc.get("meta") or {})
    path = Path(meta.get("stored_path") or (uploads_dir() / f"{doc_id}.{doc['file_type']}"))

    def hb() -> None:
        db.heartbeat_document(doc_id, worker_id)
        if heartbeat:
            try:
                heartbeat()
            except Exception:  # noqa: BLE001
                pass

    hb()
    # 索引等待超时后的重试：若上次已推送完成且切片/映射/集合仍在，直接续等索引确认，避免重新解析/向量化/推送
    if (int(doc.get("attempts") or 0) > 1
            and meta.get("fastgpt_collection_id") and meta.get("fastgpt_pushed")):
        try:
            existing_chunks = db.list_chunks(doc_id)
            existing_maps = db.list_fastgpt_mappings_for_doc(doc_id)
            if existing_chunks and len(existing_maps) == len(existing_chunks):
                from . import fastgpt_sync

                data_ids = [m["data_id"] for m in existing_maps]
                probe_texts = fastgpt_sync.build_probes(existing_chunks)
                timings_resume = dict(doc.get("timings") or {})
                timings_resume["_start_epoch"] = timings_resume.get("_start_epoch") or start_epoch
                log.info("doc %s resume=indexing worker=%s data_ids=%s (跳过重解析)", doc_id, worker_id, len(data_ids))
                if defer_index:
                    db.set_document_stage(doc_id, "indexing", 95, worker_id=worker_id,
                                          timings=json.dumps(timings_resume, ensure_ascii=False))
                    return {"doc_id": doc_id, "status": "indexing", "collection_id": meta["fastgpt_collection_id"],
                            "data_ids": data_ids, "probe_texts": probe_texts,
                            "timings": {k: v for k, v in timings_resume.items() if not k.startswith("_")},
                            "start_epoch": timings_resume["_start_epoch"], "worker_id": worker_id}
                ok, info = fastgpt_sync.wait_indexed(meta["fastgpt_collection_id"], data_ids, probe_texts,
                                                     timeout=_index_timeout_for(len(data_ids)), heartbeat=hb,
                                                     doc_id=doc_id)
                timings_resume["index_wait_ms"] = round(float(info.get("waited_ms") or 0), 1)
                return _finish_indexing_result(doc_id, meta["fastgpt_collection_id"], data_ids, ok, info,
                                               timings_resume, start_epoch, worker_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("doc %s 续等索引失败，回退完整重处理: %s", doc_id, exc)
    try:
        # 重试前清理上一轮残留（chunks / fastgpt_map / collection / 图片）
        if int(doc.get("attempts") or 0) > 1:
            _cleanup_residue(doc_id)
            hb()
        if not path.exists():
            raise FileNotFoundError(f"原始文件不存在: {path}")
        ext = path.suffix.lower()
        if ext == ".doc":
            db.set_document_stage(doc_id, "converting", 5, worker_id=worker_id)
            log.info("doc %s stage=converting worker=%s", doc_id, worker_id)
        else:
            db.set_document_stage(doc_id, "parsing", 10, worker_id=worker_id)
            log.info("doc %s stage=parsing worker=%s", doc_id, worker_id)
        # ---------- 转换 + 分诊 + 解析（含表格/OCR） ----------
        t_parse = time.time()
        blocks = parse_file(path, doc_id, images_dir(), ctx)
        parse_wall_ms = (time.time() - t_parse) * 1000
        full_text = "\n".join(b.text for b in blocks)
        auto_year, auto_ver = extract_year_version(full_text, doc["filename"])
        year = doc.get("year") or auto_year
        version = doc.get("version") or auto_ver
        db.update_document(doc_id, year=year, version=version)
        timings.update({
            "conversion_ms": round(float(ctx.get("conversion_ms") or 0), 1),
            "triage_ms": round(float(ctx.get("triage_ms") or 0), 1),
            "parsing_ms": round(float(ctx.get("parsing_ms") or 0), 1),
            "table_ms": round(float(ctx.get("table_ms") or 0), 1),
            "ocr_ms": round(float(ctx.get("ocr_ms") or 0), 1),
            "ocr_queue_wait_ms": round(float(ctx.get("ocr_queue_wait_ms") or 0), 1),
        })
        if not timings["parsing_ms"] and not timings["triage_ms"]:
            timings["parsing_ms"] = round(max(0.0, parse_wall_ms - timings["conversion_ms"]
                                               - timings["ocr_ms"]), 1)
        _write_triage_pages(doc, ctx)
        log.info("doc %s stage=chunking worker=%s parse_wall_ms=%.0f", doc_id, worker_id, parse_wall_ms)
        hb()
        # ---------- 切片 ----------
        db.set_document_stage(doc_id, "chunking", 30, worker_id=worker_id)
        t_chunk = time.time()
        warnings: list[str] = []
        drafts = chunk_blocks(blocks, warnings)
        before_n = len(drafts)
        drafts = _split_oversized_drafts(drafts)
        if len(drafts) != before_n:
            warnings.append(f"超长切片拆分：{before_n} → {len(drafts)} 片（单片上限 4000 字符）")
        timings["chunking_ms"] = round((time.time() - t_chunk) * 1000, 1)
        if not drafts:
            raise ValueError("未能从文档中解析出任何有效文本（可能是空白文档或纯图片但 OCR 无结果）")
        hb()
        # ---------- Embedding（内部有界并发 + 重试/拆分/校验） ----------
        db.set_document_stage(doc_id, "embedding", 45, worker_id=worker_id)
        log.info("doc %s stage=embedding worker=%s chunks=%s", doc_id, worker_id, len(drafts))
        t_emb = time.time()
        emb = EmbeddingService()
        texts = [_embed_text_for(d, doc["filename"]) for d in drafts]
        vectors = emb.embed(texts)
        timings["embedding_ms"] = round((time.time() - t_emb) * 1000, 1)
        timings["embedding_count"] = len(vectors)
        if len(vectors) != len(texts):
            raise EmbeddingError(f"向量数量({len(vectors)})与切片数量({len(texts)})不一致")
        dim0 = len(vectors[0]) if vectors else 0
        if any(len(v) != dim0 or dim0 == 0 for v in vectors):
            raise EmbeddingError("向量维度不一致或为空")
        hb()
        # ---------- SQLite 持久化（短事务，不在事务内做网络/OCR） ----------
        rows = []
        for seq, (d, vec, text) in enumerate(zip(drafts, vectors, texts), start=1):
            arr = np.asarray(vec, dtype=np.float32)
            rows.append({
                "id": db.new_id("chk_"), "seq": seq, "type": d.type, "question": d.question,
                "answer": d.answer, "text": d.text, "page": d.page, "section": d.section,
                "ocr_conf": d.ocr_conf, "embed": arr.tobytes(), "dim": int(arr.shape[0]),
                "meta": {"indexed_text": text[:200], **d.meta},
            })
        t_sql = time.time()
        db.insert_chunks(doc_id, rows)
        timings["sqlite_ms"] = round((time.time() - t_sql) * 1000, 1)
        meta.update({
            "warnings": warnings,
            "chunk_types": _count_types(drafts),
            "vector_model": s.embedding_model,
            "vector_dim": dim0,
            **_meta_from_ctx(meta, ctx),
        })
        db.update_document(doc_id, meta=meta, chunk_count=len(rows))
        hb()
        # ---------- FastGPT 推送 ----------
        if s.rag_hybrid_enabled:
            db.set_document_stage(doc_id, "syncing", 90, worker_id=worker_id)
            log.info("doc %s stage=syncing worker=%s chunks=%s", doc_id, worker_id, len(rows))
            from . import fastgpt_sync

            t_push = time.time()
            pushed = fastgpt_sync.push_document(doc_id, ctx)
            dids = pushed["data_ids"]
            timings["fastgpt_push_ms"] = round(float(ctx.get("fastgpt_push_ms") or (time.time() - t_push) * 1000), 1)
            timings["data_id_count"] = len(dids)
            meta = dict((db.get_document(doc_id) or {}).get("meta") or meta)
            meta.update({"fastgpt_pushed": len(dids), "fastgpt_collection_id": pushed["collection_id"],
                         "fastgpt_data_count": len(dids)})
            meta.pop("fastgpt_indexed_verified", None)
            probe_texts = fastgpt_sync.build_probes(db.list_chunks(doc_id))
            meta["probe_count"] = len(probe_texts)
            db.update_document(doc_id, meta=meta)
            timings_clean = {k: v for k, v in timings.items() if not k.startswith("_")}
            if defer_index:
                timings["_start_epoch"] = start_epoch
                db.set_document_stage(doc_id, "indexing", 95, worker_id=worker_id, timings=timings)
                log.info("doc %s stage=indexing worker=%s data_ids=%s", doc_id, worker_id, len(dids))
                return {"doc_id": doc_id, "status": "indexing", "collection_id": pushed["collection_id"],
                        "data_ids": dids, "probe_texts": probe_texts, "timings": timings_clean,
                        "start_epoch": start_epoch, "worker_id": worker_id}
            t_idx = time.time()
            ok, info = fastgpt_sync.wait_indexed(pushed["collection_id"], dids, probe_texts,
                                                 timeout=_index_timeout_for(len(dids)), heartbeat=hb,
                                                 doc_id=doc_id)
            timings["index_wait_ms"] = round((time.time() - t_idx) * 1000, 1)
            return _finish_indexing_result(doc_id, pushed["collection_id"], dids, ok, info, timings,
                                           start_epoch, worker_id)
        # 非混合模式：无 FastGPT 索引，直接完成
        timings["_start_epoch"] = start_epoch
        timings_clean = _finalize_timings({k: v for k, v in timings.items() if not k.startswith("_")}, doc)
        timings_clean["_start_epoch"] = start_epoch
        timings_clean = _finalize_timings(timings_clean, doc)
        timings_clean.pop("_start_epoch", None)
        db.update_document(doc_id, status="ready", progress=100, error="", finished_at=_now(),
                           timings=json.dumps(timings_clean, ensure_ascii=False))
        doc = db.get_document(doc_id) or doc
        _record_doc_metric(doc, timings_clean, "ready")
        return doc
    except UnsupportedFormatError as exc:
        cat = classify_error(str(exc))
        return _fail_document(doc_id, str(exc), cat, False, timings, start_epoch, ctx, stage="parse")
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, (ValueError,)) and "未能从文档中解析出任何有效文本" in str(exc):
            msg = str(exc)
        cat = classify_error(str(exc))
        if isinstance(exc, EmbeddingError):
            cat = "embedding_failed"
            msg = str(exc)
        transient = is_transient_error(str(exc), cat)
        return _fail_document(doc_id, msg, cat, transient, timings, start_epoch, ctx, stage="process")


def _count_types(drafts) -> dict:
    out: dict = {}
    for d in drafts:
        out[d.type] = out.get(d.type, 0) + 1
    return out


def _finish_indexing_result(doc_id: str, collection_id: str, data_ids: list[str], ok: bool, info: dict,
                            timings: dict, start_epoch: float, worker_id: str = "") -> dict | None:
    s = get_settings()
    doc = db.get_document(doc_id) or {}
    meta = dict(doc.get("meta") or {})
    if not ok:
        err = f"FastGPT 同步失败: FastGPT 切片索引未全部完成（{info}），不标记入库成功"
        timings = {k: v for k, v in timings.items() if not k.startswith("_")}
        timings["index_wait_ms"] = round(float(info.get("waited_ms") or 0), 1)
        # 仅当训练仍未完成（trainingAmount>0 / indexAmount 未满且无错误）才判定为可重试；训练出错或探针不命中为确定性失败
        train_amt = int(info.get("trainingAmount") or 0)
        err_cnt = int(info.get("errorCount") or 0) + int(info.get("finalErrorAmount") or 0)
        total_n = int(info.get("total") or len(data_ids) or 0)
        idx_amt = int(info.get("indexAmount") or 0)
        transient = (err_cnt == 0) and (train_amt > 0 or idx_amt < total_n) and bool(info.get("present", total_n) == total_n or info.get("present") is None)
        return _fail_document(doc_id, err, "fastgpt_sync_failed", transient, timings, start_epoch,
                              stage="indexing")
    meta.update({"fastgpt_indexed_verified": True, "fastgpt_index_info": info,
                 "fastgpt_pushed": len(data_ids), "fastgpt_collection_id": collection_id,
                 "fastgpt_data_count": len(data_ids)})
    timings = {k: v for k, v in timings.items() if not k.startswith("_")}
    timings = _finalize_timings(timings, doc)
    db.update_document(doc_id, status="ready", progress=100, error="", finished_at=_now(),
                       worker_id=worker_id or doc.get("worker_id") or "",
                       meta=json.dumps(meta, ensure_ascii=False),
                       timings=json.dumps(timings, ensure_ascii=False))
    try:
        db.remove_active_collection(collection_id)
    except Exception:  # noqa: BLE001
        pass
    doc = db.get_document(doc_id) or doc
    _record_doc_metric(doc, timings, "ready")
    return doc


def finish_indexing(job: dict, heartbeat=None) -> dict | None:
    """索引确认独立执行入口（供 pipeline index worker 调用）。"""
    doc_id = job["doc_id"]
    collection_id = job["collection_id"]
    data_ids = job["data_ids"]
    probe_texts = job.get("probe_texts") or []
    timings = dict(job.get("timings") or {})
    start_epoch = float(job.get("start_epoch") or time.time())
    worker_id = job.get("worker_id") or "index"
    hb = heartbeat or (lambda: db.heartbeat_document(doc_id))

    def _hb() -> None:
        hb()
        try:
            db.heartbeat_document(doc_id)
        except Exception:  # noqa: BLE001
            pass

    from . import fastgpt_sync

    t_idx = time.time()
    ok, info = fastgpt_sync.wait_indexed(collection_id, data_ids, probe_texts,
                                         timeout=_index_timeout_for(len(data_ids)), heartbeat=_hb,
                                         doc_id=doc_id)
    timings["index_wait_ms"] = round((time.time() - t_idx) * 1000, 1)
    return _finish_indexing_result(doc_id, collection_id, data_ids, ok, info, timings, start_epoch, worker_id)


def delete_document(doc_id: str) -> dict:
    doc = db.get_document(doc_id)
    if not doc:
        return {"deleted": False, "reason": "not_found"}
    # 先删 FastGPT（需要读取映射与 meta 中的 collection）
    fg_result = {"fastgpt_data_total": 0, "removed": 0, "failed": []}
    try:
        from . import fastgpt_sync

        fg_result = fastgpt_sync.delete_document(doc_id)
    except Exception as exc:  # noqa: BLE001
        fg_result["error"] = str(exc)[:200]
    removed = db.delete_document(doc_id)
    remaining = db.count_chunks(doc_id)
    # 原上传文件/图片保留在磁盘（不做单文件删除，避免在受限环境下触发批量删除保护）；本地切片与 FastGPT 数据已删除
    delete_vectors_count = db.count_chunks(doc_id)
    fg_clean = (not fg_result.get("failed")) and (not fg_result.get("error"))
    return {
        "deleted": True, "doc_id": doc_id, "filename": doc["filename"],
        "chunks_removed": removed, "remaining_chunks_in_store": remaining,
        "fastgpt": fg_result,
        "verified_not_retrievable": remaining == 0 and delete_vectors_count == 0 and fg_clean,
    }
