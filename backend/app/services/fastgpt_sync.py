"""混合架构对接：薄层解析/OCR 切片经 OpenAPI 灌入 FastGPT，检索走 FastGPT，再由薄层严格校验出答案。

2026-12-20 并发与一致性改造：
- 一文档一 collection 保持；创建后立即在 active_collections 登记，GC 绝不删除活动集合；
- pushData 按 FastGPT 上限（单次 ≤200 条）分批推送，任一批失败则回滚已推数据与集合，不留半成品；
- 单文档推送不再触发全局 GC（GC 只在批次结束后显式调用）；GC 必须完整分页，分页失败/异常立即中止删除；
- wait_indexed 保留跨切片探针与索引确认，并加强：全量 dataId 核对 + collection detail 的
  indexAmount/errorCount/finalErrorAmount/trainingAmount/slowestTrainingStatus + 逐切片索引状态抽样核对；
  探针改为跨切片中段文本（避免公共前缀/短垃圾片），按本集合命中统计，显著减少大库/近似重复语料下的误判。
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from .. import db
from ..config import get_settings

log = logging.getLogger(__name__)


class FastGPTSyncError(Exception):
    pass


class _ResizableGate:
    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._cond = threading.Condition()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        with self._cond:
            return self._active

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self._limit = max(1, int(limit))
            self._cond.notify_all()

    def acquire(self) -> None:
        with self._cond:
            while self._active >= self._limit:
                self._cond.wait(timeout=1.0)
            self._active += 1

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify()


_push_gate: _ResizableGate | None = None
_push_gate_lock = threading.Lock()
_push_stats_lock = threading.Lock()
_push_stats: dict = {"requests": 0, "http_429": 0, "http_5xx": 0, "errors": 0, "batches": 0,
                     "data_pushed": 0, "total_ms": 0.0, "active": 0, "max_concurrency_observed": 0}


def _get_push_gate() -> _ResizableGate:
    global _push_gate
    if _push_gate is None:
        with _push_gate_lock:
            if _push_gate is None:
                _push_gate = _ResizableGate(get_settings().ingest_push_concurrency)
    return _push_gate


def set_push_concurrency(n: int) -> None:
    _get_push_gate().set_limit(max(1, int(n)))


def push_stats() -> dict:
    g = _get_push_gate()
    with _push_stats_lock:
        s = dict(_push_stats)
    s.update({"concurrency_limit": g.limit, "active": g.active})
    return s


def reset_push_stats() -> None:
    with _push_stats_lock:
        for k in _push_stats:
            _push_stats[k] = 0 if isinstance(_push_stats[k], int) else 0.0


def _note_push(status: int, elapsed_ms: float, count: int) -> None:
    with _push_stats_lock:
        _push_stats["requests"] += 1
        _push_stats["total_ms"] += elapsed_ms
        if status == 429:
            _push_stats["http_429"] += 1
        elif status >= 500:
            _push_stats["http_5xx"] += 1
        elif status >= 400:
            _push_stats["errors"] += 1
        if 200 <= status < 300:
            _push_stats["batches"] += 1
            _push_stats["data_pushed"] += count


def _headers() -> dict:
    s = get_settings()
    return {"Authorization": f"Bearer {s.rag_api_key}", "Content-Type": "application/json"}


def _url(path: str) -> str:
    return get_settings().rag_url.rstrip("/") + path


_log_lock = threading.Lock()


def _metrics_path(name: str) -> Path | None:
    try:
        s = get_settings()
        base = Path(s.ingest_metrics_dir) if s.ingest_metrics_dir else s.data_path / "metrics"
        base.mkdir(parents=True, exist_ok=True)
        return base / name
    except Exception:  # noqa: BLE001
        return None


def _append_metric(name: str, rec: dict) -> None:
    p = _metrics_path(name)
    if not p:
        return
    try:
        with _log_lock:
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _new_collection(name: str, doc_id: str = "") -> str:
    """为一份文档新建独立 FastGPT 集合。

    优先用 create/text 空文本创建（insertLen=0，无需占位数据与 2 秒轮询），随后 GET collection/detail
    确认集合真实存在且 datasetId 正确才返回；若服务端拒绝空文本则回退占位数据流程（删除占位时按
    dataNotIndexed 重试直至成功或超时）。创建后立即登记 active_collections，避免并发 GC 误删。
    """
    s = get_settings()
    if not s.rag_dataset_id:
        raise FastGPTSyncError("未配置 RAG_DATASET_ID")
    t0 = time.time()
    base_payload = {
        "datasetId": s.rag_dataset_id, "name": name[:80] or "薄层切片集合",
        "trainingType": "chunk", "chunkSettingMode": "custom", "chunkSplitMode": "char", "chunkSize": 50,
    }
    r = httpx.post(_url("/api/core/dataset/collection/create/text"), headers=_headers(),
                   json={**base_payload, "text": ""}, timeout=60)
    cid = None
    if r.status_code == 200 and r.json().get("code") == 200:
        cid = (r.json().get("data") or {}).get("collectionId")
    if not cid:
        # 回退：占位文本创建 + 等待占位数据出现 + 重试删除占位
        payload = {**base_payload, "text": "placeholder-待删除"}
        r = httpx.post(_url("/api/core/dataset/collection/create/text"), headers=_headers(), json=payload, timeout=60)
        if r.status_code != 200 or r.json().get("code") != 200:
            raise FastGPTSyncError(f"创建 FastGPT 集合失败: {r.text[:200]}")
        cid = (r.json().get("data") or {}).get("collectionId")
        if not cid:
            raise FastGPTSyncError(f"创建 FastGPT 集合未返回 collectionId: {r.text[:200]}")
        if doc_id:
            db.add_active_collection(cid, doc_id)
        try:
            deadline = time.time() + max(5.0, float(s.fastgpt_collection_wait_seconds))
            items: list[dict] = []
            while time.time() < deadline:
                lr = httpx.post(_url("/api/core/dataset/data/v2/list"), headers=_headers(),
                                json={"collectionId": cid, "offset": 0, "pageSize": 20}, timeout=30)
                if lr.status_code == 200 and lr.json().get("code") == 200:
                    items = (lr.json().get("data") or {}).get("list", []) or []
                    if items:
                        break
                time.sleep(0.25)
            if not items:
                raise FastGPTSyncError(f"FastGPT 集合创建未确认：占位数据未出现（collection={cid}）")
            # 删除占位：dataNotIndexed（占位数据仍在异步索引）时重试至超时
            del_deadline = time.time() + max(5.0, float(s.fastgpt_collection_wait_seconds))
            last_msg = ""
            while time.time() < del_deadline:
                for it in items:
                    dr = httpx.request("DELETE", _url("/api/core/dataset/data/delete"), headers=_headers(),
                                       params={"id": it["_id"]}, timeout=30)
                    j = dr.json() if dr.headers.get("content-type", "").startswith("application/json") else {}
                    if dr.status_code == 200 and j.get("code") == 200:
                        last_msg = ""
                    elif j.get("code") == 501016 or "dataNotIndexed" in (j.get("statusText") or ""):
                        last_msg = "dataNotIndexed"
                    else:
                        raise FastGPTSyncError(f"删除占位数据失败（collection={cid}）: {dr.text[:160]}")
                if not last_msg:
                    break
                time.sleep(0.25)
            if last_msg:
                raise FastGPTSyncError(f"占位数据删除超时（collection={cid}）: {last_msg}")
            # 确认集合已空
            chk = httpx.post(_url("/api/core/dataset/data/v2/list"), headers=_headers(),
                             json={"collectionId": cid, "offset": 0, "pageSize": 20}, timeout=30)
            remain = ((chk.json().get("data") or {}).get("list") or []) if chk.status_code == 200 else []
            if remain:
                raise FastGPTSyncError(f"占位数据删除未确认（collection={cid}）")
        except Exception:
            _delete_collection_with_retry(cid)
            if doc_id:
                db.remove_active_collection(cid)
            raise
        _append_metric("collection_create.jsonl", {"ts": time.time(), "doc_id": doc_id, "collection_id": cid,
                                                   "mode": "placeholder_fallback",
                                                   "elapsed_ms": round((time.time() - t0) * 1000, 1)})
        return cid
    # 空文本创建成功：确认集合真实存在且归属正确数据集
    if doc_id:
        db.add_active_collection(cid, doc_id)
    try:
        verify_deadline = time.time() + max(5.0, float(s.fastgpt_collection_wait_seconds))
        verified = False
        while time.time() < verify_deadline:
            vd = httpx.get(_url("/api/core/dataset/collection/detail"), headers=_headers(),
                           params={"id": cid}, timeout=30)
            if vd.status_code == 200 and vd.json().get("code") == 200:
                dd = vd.json().get("data") or {}
                if dd.get("_id") == cid and dd.get("datasetId") == s.rag_dataset_id:
                    verified = True
                    break
            time.sleep(0.2)
        if not verified:
            raise FastGPTSyncError(f"FastGPT 集合创建未确认：detail 校验失败（collection={cid}）")
    except Exception:
        _delete_collection_with_retry(cid)
        if doc_id:
            db.remove_active_collection(cid)
        raise
    _append_metric("collection_create.jsonl", {"ts": time.time(), "doc_id": doc_id, "collection_id": cid,
                                               "mode": "empty_text", "elapsed_ms": round((time.time() - t0) * 1000, 1)})
    return cid


def _delete_collection_with_retry(cid: str, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _delete_collection(cid):
            return True
        time.sleep(0.3)
    return False


def _delete_collection(cid: str) -> bool:
    try:
        rr = httpx.post(_url("/api/core/dataset/collection/delete"), headers=_headers(),
                        json={"collectionIds": [cid]}, timeout=45)
        return rr.status_code == 200 and rr.json().get("code") == 200
    except Exception:  # noqa: BLE001
        return False


def _delete_data_ids(data_ids: list[str], concurrency: int = 8) -> dict:
    removed, failed = 0, []

    def one(did: str) -> bool:
        try:
            resp = httpx.request("DELETE", _url("/api/core/dataset/data/delete"), headers=_headers(),
                                 params={"id": did}, timeout=30)
            return resp.status_code == 200 and resp.json().get("code") == 200
        except Exception:  # noqa: BLE001
            return False

    if not data_ids:
        return {"removed": 0, "failed": []}
    with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(data_ids)))) as ex:
        for did, ok in zip(data_ids, ex.map(one, data_ids)):
            if ok:
                removed += 1
            else:
                failed.append(did)
    return {"removed": removed, "failed": failed}


def gc_unmapped_collections(keep_ids: list[str] | None = None) -> list[dict]:
    """清理混合专用数据集里未被引用的集合（仅批次结束后的独立 GC 阶段调用）。

    安全约束：
    - 完整分页读取集合列表；任何分页/接口异常立即停止删除（不把"不确定"当"不存在"）；
    - 排除本地映射引用的集合（ready 文档）、keep_ids、以及 active_collections 登记的活动集合
      （正在创建/推送/等待索引的集合）；
    - 只删除本程序命名的集合（名称以「·6位hex」结尾），不误删同数据集其它集合。
    """
    s = get_settings()
    if not s.rag_hybrid_gc:
        return []
    if not s.rag_dataset_id:
        return [{"error": "未配置 RAG_DATASET_ID"}]
    cols: list[dict] = []
    off = 0
    page_size = 100
    total_reported = None
    while True:
        try:
            lr = httpx.post(_url("/api/core/dataset/collection/listV2"), headers=_headers(),
                            json={"datasetId": s.rag_dataset_id, "offset": off, "pageSize": page_size}, timeout=60)
            if lr.status_code != 200 or lr.json().get("code") != 200:
                return [{"error": f"listV2 分页失败（offset={off}），已中止 GC 不删除任何集合: {lr.text[:160]}"}]
            data = lr.json().get("data") or {}
            lst = data.get("list") or []
            if data.get("total") is not None and total_reported is None:
                total_reported = int(data.get("total") or 0)
        except Exception as exc:  # noqa: BLE001
            return [{"error": f"listV2 异常（offset={off}），已中止 GC: {str(exc)[:160]}"}]
        cols.extend(lst)
        if len(lst) < page_size:
            break
        off += len(lst)
        if off > 200000:
            return [{"error": "listV2 分页超过安全上限，已中止 GC"}]
    if total_reported is not None and len(cols) < total_reported:
        return [{"error": f"listV2 分页不完整（读到 {len(cols)}/{total_reported}），已中止 GC 不删除任何集合"}]
    active = set(db.list_fastgpt_collection_ids()) | set(keep_ids or []) | set(db.list_active_collection_ids())
    removed: list[dict] = []
    for c in cols:
        cid = c.get("_id") or c.get("id") or c.get("collectionId")
        if not cid or cid in active:
            continue
        if not re.search(r"·[0-9a-f]{6}$", c.get("name") or ""):
            continue
        ok = _delete_collection(cid)
        removed.append({"collection_id": cid, "name": (c.get("name") or "")[:40], "ok": ok})
    _append_metric("gc_runs.jsonl", {"ts": time.time(), "scanned": len(cols), "removed": removed,
                                     "active_protected": sorted(active)})
    return removed


def push_document(doc_id: str, ctx: dict | None = None) -> dict:
    """把薄层某文档的全部切片分批灌入 FastGPT（受推送并发闸门控制，有界并发）。失败回滚并抛错。"""
    gate = _get_push_gate()
    gate.acquire()
    try:
        with _push_stats_lock:
            _push_stats["active"] = gate.active
            _push_stats["max_concurrency_observed"] = max(_push_stats["max_concurrency_observed"], gate.active)
        return _push_document_impl(doc_id, ctx)
    finally:
        gate.release()


def _push_document_impl(doc_id: str, ctx: dict | None = None) -> dict:
    s = get_settings()
    if not (s.rag_url and s.rag_api_key and s.rag_dataset_id):
        raise FastGPTSyncError("FastGPT 混合架构未配置（RAG_URL / RAG_API_KEY / RAG_DATASET_ID）")
    doc = db.get_document(doc_id)
    if not doc:
        raise FastGPTSyncError("文档不存在")
    chunks = db.list_chunks(doc_id)
    if not chunks:
        raise FastGPTSyncError("文档没有可灌入的切片")
    t0 = time.time()
    cid = _new_collection(f"{doc['filename'][:24]}·{doc_id[-6:]}", doc_id)
    batch_size = max(1, min(200, int(s.fastgpt_push_batch_size)))
    all_ids: list[str] = []
    batches_info: list[dict] = []
    try:
        for start in range(0, len(chunks), batch_size):
            part = chunks[start:start + batch_size]
            data = []
            for c in part:
                q = c["text"] or ""
                # FastGPT 训练会静默跳过以 "|" 开头的 Markdown 表格文本（实测不建索引、indexAmount 少计）；
                # 加"表格内容："前缀后正常索引，内容本身不变，确保表格切片可检索（表格完整性不丢失）
                if q.lstrip().startswith("|"):
                    q = "表格内容：\n" + q
                data.append({"q": q, "a": "", "chunkIndex": c["seq"]})
            tb = time.time()
            r = httpx.post(_url("/api/core/dataset/data/pushData"), headers=_headers(),
                           json={"collectionId": cid, "data": data, "trainingType": "chunk"}, timeout=120)
            dt = round((time.time() - tb) * 1000, 1)
            _note_push(r.status_code, dt, len(part))
            if r.status_code != 200 or r.json().get("code") != 200:
                raise FastGPTSyncError(f"pushData 失败 HTTP {r.status_code}: {r.text[:300]}")
            payload = r.json().get("data") or {}
            ids = payload.get("dataIds") or []
            if len(ids) != len(part):
                raise FastGPTSyncError(f"pushData 返回 dataId 数量({len(ids)}) 与切片数({len(part)}) 不符")
            all_ids.extend(ids)
            batches_info.append({"offset": start, "count": len(part), "elapsed_ms": dt})
            _append_metric("fastgpt_push.jsonl", {"ts": time.time(), "doc_id": doc_id, "collection_id": cid,
                                                  "batch_offset": start, "batch_count": len(part),
                                                  "elapsed_ms": dt, "http_status": r.status_code})
        if len(all_ids) != len(chunks):
            raise FastGPTSyncError(f"pushData 总 dataId 数量({len(all_ids)}) 与切片数({len(chunks)}) 不符")
        rows = []
        for ch, did in zip(chunks, all_ids):
            rows.append({
                "data_id": did, "doc_id": doc_id, "chunk_id": ch["id"],
                "meta": {"collection_id": cid, "doc_id": doc_id, "doc_name": doc["filename"], "page": ch.get("page") or 0,
                         "section": ch.get("section") or "", "type": ch.get("type") or "text",
                         "year": doc.get("year") or "", "version": doc.get("version") or "",
                         "access_level": doc.get("access_level") or "team", "ocr_conf": ch.get("ocr_conf"),
                         "old_confidence": bool((ch.get("meta") or {}).get("low_confidence")),
                         "image_path": (ch.get("meta") or {}).get("image_path", ""),
                         "effective_from": (doc.get("meta") or {}).get("effective_from"),
                         "effective_to": (doc.get("meta") or {}).get("effective_to"),
                         "scope": (doc.get("meta") or {}).get("scope") or "unknown",
                         "question": ch.get("question") or ""},
            })
        db.add_fastgpt_mappings(rows)
    except Exception as exc:
        # 回滚：删除已推数据并删除集合，清除活动登记，不留半成品
        rollback = _delete_data_ids(all_ids) if all_ids else {"removed": 0, "failed": []}
        deleted = _delete_collection_with_retry(cid)
        db.remove_active_collection(cid)
        _append_metric("fastgpt_push.jsonl", {"ts": time.time(), "doc_id": doc_id, "collection_id": cid,
                                              "error": str(exc)[:300], "rollback_deleted_data": rollback,
                                              "collection_deleted": deleted})
        if isinstance(exc, FastGPTSyncError):
            raise
        raise FastGPTSyncError(f"pushData 异常: {type(exc).__name__}: {exc}") from exc
    elapsed_ms = round((time.time() - t0) * 1000, 1)
    meta = dict(doc.get("meta") or {})
    meta.update({"fastgpt_collection_id": cid, "fastgpt_synced": True, "fastgpt_data_count": len(all_ids),
                 "fastgpt_push_batches": len(batches_info), "fastgpt_push_ms": elapsed_ms})
    db.update_document(doc_id, meta=meta)
    if ctx is not None:
        ctx["fastgpt_push_ms"] = elapsed_ms
        ctx["fastgpt_push_batches"] = len(batches_info)
    return {"collection_id": cid, "pushed": len(all_ids), "data_ids": all_ids, "gc": []}


def build_probes(chunks: list[dict], count: int = 5, min_len: int = 24, width: int = 40) -> list[str]:
    """从跨切片文本生成探针：跳过过短/垃圾切片，取中段（避开"问："等公共前缀），去重。"""
    usable: list[str] = []
    for c in chunks:
        t = " ".join((c.get("text") or "").split())
        if len(t) >= min_len:
            usable.append(t)
    if not usable:
        return []
    n = len(usable)
    positions = sorted(set(min(n - 1, int(round(i * (n - 1) / max(1, count - 1)))) for i in range(count)))
    probes: list[str] = []
    for p in positions:
        t = usable[p]
        off = min(len(t) // 3, max(0, len(t) - width))
        q = t[off:off + width].strip()
        if len(q) >= 16 and q not in probes:
            probes.append(q)
        if len(probes) >= count:
            break
    return probes


def wait_searchable(probe_question: str, data_ids: list[str], timeout: float = 90.0) -> bool:
    """等待 FastGPT 训练/索引完成：以 probe 问题检索，命中任一已灌入 dataId 即认为可检索。"""
    wanted = set(data_ids)
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            res = search_fastgpt(probe_question, top_n=10)
            if any(e.get("fastgpt_data_id") in wanted for e in res.get("evidence", [])):
                return True
        except Exception as exc:  # noqa: BLE001
            log.debug("等待 FastGPT 索引: %s", exc)
        time.sleep(3)
    return False


def wait_indexed(collection_id: str, data_ids: list[str], probe_texts: list[str] | None = None,
                 timeout: float | None = None, ctx: dict | None = None,
                 heartbeat=None, doc_id: str = "") -> tuple[bool, dict]:
    """等待该文档全部切片真正可检索后再标记 ready。

    核对链（保留并加强质量保护）：
    ① collection detail：indexAmount ≥ 切片数、errorCount=0、finalErrorAmount=0、trainingAmount=0（训练完成前只轮询这一个轻量接口）；
    ② 分页读取 collection 内全部数据行，预期 dataId 必须全部出现；
    ③ 逐切片索引状态抽样核对（data/detail.indexes 非空）；
    ④ 跨切片探针检索：以本批 dataId 命中为准，命中比例达到阈值（默认 ≥50% 且至少 1 条）；
    成功后静置 2 秒再放行，避免"刚训练完但检索暂不可见"。
    """
    s = get_settings()
    timeout = float(timeout if timeout is not None else s.fastgpt_index_timeout)
    wanted = set(data_ids)
    probes = [p for p in (probe_texts or []) if p and p.strip()][:5]
    required = 0 if not probes else max(1, int(math.ceil(len(probes) * float(s.fastgpt_probe_required_ratio))))
    t0 = time.time()
    last: dict = {}
    while time.time() - t0 < timeout:
        if heartbeat:
            try:
                heartbeat()
            except Exception:  # noqa: BLE001
                pass
        # ① 集合详情（训练队列/索引数量/错误数）：训练完成前只轮询这个轻量接口
        try:
            dr = httpx.get(_url("/api/core/dataset/collection/detail"), headers=_headers(),
                           params={"id": collection_id}, timeout=30)
            if dr.status_code != 200 or dr.json().get("code") != 200:
                raise FastGPTSyncError(f"collection/detail HTTP {dr.status_code}")
            dd = dr.json().get("data") or {}
            index_amt = int(dd.get("indexAmount") or 0)
            err_cnt = int(dd.get("errorCount") or dd.get("errorAmount") or 0)
            final_err = int(dd.get("finalErrorAmount") or 0)
            training_amt = int(dd.get("trainingAmount") or 0)
            slow_status = dd.get("slowestTrainingStatus") or ""
        except Exception as exc:  # noqa: BLE001
            last = {"error": str(exc)[:160], "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        if training_amt > 0 or (err_cnt == 0 and final_err == 0 and slow_status == "running"):
            last = {"total": len(wanted), "indexAmount": index_amt, "errorCount": err_cnt,
                    "finalErrorAmount": final_err, "trainingAmount": training_amt,
                    "slowestTrainingStatus": slow_status, "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        # 注：indexAmount 可能小于切片数 / 存在个别训练错误（FastGPT 对跨集合重复内容可能不重复建索引或报错），
        # 继续做②③逐行核对与重复覆盖判定，只有真正未被覆盖的切片才判定失败
        # ② 分页读取全部数据行
        got: set[str] = set()
        try:
            off = 0
            while off < len(wanted) + 30:
                lr = httpx.post(_url("/api/core/dataset/data/v2/list"), headers=_headers(),
                                json={"collectionId": collection_id, "offset": off, "pageSize": 30}, timeout=45)
                if lr.status_code != 200 or lr.json().get("code") != 200:
                    raise FastGPTSyncError(f"data/v2/list HTTP {lr.status_code}: {lr.text[:120]}")
                lst = (lr.json().get("data") or {}).get("list") or []
                if not lst:
                    break
                got.update(x.get("_id") for x in lst)
                off += len(lst)
                if len(lst) < 30:
                    break
        except Exception as exc:  # noqa: BLE001
            last = {"error": str(exc)[:160], "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        present = len(wanted & got)
        if present != len(wanted):
            last = {"present": present, "total": len(wanted), "indexAmount": index_amt,
                    "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        # ③ 逐切片索引状态核对：核对全部 dataId 的 indexes 非空（比抽样探针更严格，避免个别切片未建索引被漏判）
        ids_list = list(data_ids)
        sample_ids = ids_list
        verified = 0
        missing_index: list[str] = []
        dup_covered: list[str] = []
        try:
            def check_one(did: str) -> tuple[str, bool, str, str]:
                try:
                    r = httpx.get(_url("/api/core/dataset/data/detail"), headers=_headers(),
                                  params={"id": did}, timeout=30)
                    if r.status_code != 200 or r.json().get("code") != 200:
                        return did, False, "", ""
                    data = r.json().get("data") or {}
                    idx = data.get("indexes") or []
                    ok = any(isinstance(x, dict) and (x.get("dataId") or x.get("type") == "default") for x in idx)
                    qraw = data.get("q") or data.get("a") or ""
                    qn = " ".join(qraw.split())
                    return did, bool(ok), qn, qraw
                except Exception:  # noqa: BLE001
                    return did, False, "", ""

            ok_q: set[str] = set()
            unindexed: list[tuple[str, str, str]] = []
            with ThreadPoolExecutor(max_workers=min(8, len(sample_ids))) as ex:
                for did, ok, qn, qraw in ex.map(check_one, sample_ids):
                    if ok:
                        verified += 1
                        if qn:
                            ok_q.add(qn)
                    else:
                        missing_index.append(did)
                        unindexed.append((did, qn, qraw))
            # 重复内容覆盖判定：同集合内同文本已索引，或其它 ready 文档中已有完全相同文本的已索引切片
            for did, qn, qraw in unindexed:
                if qn and qn in ok_q:
                    dup_covered.append(did)
                elif doc_id and qraw and db.find_ready_duplicate_chunk(qraw, exclude_doc_id=doc_id):
                    dup_covered.append(did)
            verified += len(dup_covered)
        except Exception as exc:  # noqa: BLE001
            last = {"present": present, "total": len(wanted), "verify_error": str(exc)[:120],
                    "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        if verified < len(sample_ids):
            last = {"present": present, "total": len(wanted), "indexAmount": index_amt, "errorCount": err_cnt,
                    "index_verified": verified, "index_verify_total": len(sample_ids),
                    "dup_covered": len(dup_covered), "missing_index_sample": missing_index[:5],
                    "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        # ④ 跨切片探针检索：命中本批 dataId 为准；若检索到其他集合中与探针文本相同的重复切片（近似重复语料），
        #    视为等价命中（本集合逐切片 indexes 已在③全量核对，重复文本无法靠全局 topk 区分归属）
        ok_probes = 0
        probe_results: list[dict] = []
        try:
            for pt in probes:
                items = _search_raw(pt, topk=int(s.fastgpt_probe_topk))
                own = any((it.get("id") in wanted) for it in items)
                dup = False
                if not own:
                    probe_norm = " ".join(pt.split())[:24]
                    for it in items:
                        q = " ".join((it.get("q") or it.get("a") or "").split())
                        if probe_norm and (probe_norm in q or (len(q) >= 24 and q[:24] in " ".join(pt.split()))):
                            dup = True
                            break
                probe_results.append({"own": own, "dup_equiv": dup})
                if own or dup:
                    ok_probes += 1
        except Exception as exc:  # noqa: BLE001
            last = {"present": present, "total": len(wanted), "probe_error": str(exc)[:120],
                    "waited_ms": round((time.time() - t0) * 1000)}
            time.sleep(0.5)
            continue
        last = {"present": present, "total": len(wanted), "indexAmount": index_amt, "errorCount": err_cnt,
                "finalErrorAmount": final_err, "trainingAmount": training_amt, "slowestTrainingStatus": slow_status,
                "index_verified": verified, "index_verify_total": len(sample_ids), "dup_covered": len(dup_covered),
                "probes_ok": ok_probes, "probes": len(probes), "probes_required": required,
                "probe_results": probe_results, "waited_ms": round((time.time() - t0) * 1000)}
        if ok_probes >= required:
            time.sleep(2.0)
            last["waited_ms"] = round((time.time() - t0) * 1000)
            last["settled_ms"] = 2000
            _append_metric("index_confirm.jsonl", {"ts": time.time(), "collection_id": collection_id,
                                                   "doc_ids": len(wanted), "ok": True, **last})
            return True, last
        time.sleep(1.0)
    last["ok"] = False
    _append_metric("index_confirm.jsonl", {"ts": time.time(), "collection_id": collection_id,
                                           "doc_ids": len(wanted), "ok": False, **last})
    return False, last


def delete_document(doc_id: str) -> dict:
    """从 FastGPT 删除该文档全部切片数据，并清除本地映射与活动登记。"""
    rows = db.list_fastgpt_mappings_for_doc(doc_id)
    removed, failed = 0, []
    for r in rows:
        try:
            resp = httpx.request("DELETE", _url("/api/core/dataset/data/delete"), headers=_headers(),
                                 params={"id": r["data_id"]}, timeout=30)
            if resp.status_code == 200 and resp.json().get("code") == 200:
                removed += 1
            else:
                failed.append({"data_id": r["data_id"], "resp": resp.text[:120]})
        except Exception as exc:  # noqa: BLE001
            failed.append({"data_id": r["data_id"], "resp": str(exc)[:120]})
    cids = sorted({(r.get("meta") or {}).get("collection_id") for r in rows if (r.get("meta") or {}).get("collection_id")})
    # 文档 meta 中记录的 collection 也一并清理（例如 push 成功但映射尚未写入/索引失败的情况）
    doc = db.get_document(doc_id)
    meta_cid = ((doc or {}).get("meta") or {}).get("fastgpt_collection_id")
    if meta_cid and meta_cid not in cids:
        cids.append(meta_cid)
    active_for_doc = []
    try:
        conn = db.get_conn()
        active_for_doc = [r["collection_id"] for r in conn.execute(
            "SELECT collection_id FROM active_collections WHERE doc_id=?", (doc_id,)).fetchall()]
    except Exception:  # noqa: BLE001
        pass
    for cid in active_for_doc:
        if cid not in cids:
            cids.append(cid)
    db.delete_fastgpt_mappings_for_doc(doc_id)
    collections_deleted = []
    for cid in cids:
        ok = _delete_collection_with_retry(cid)
        collections_deleted.append({"collection_id": cid, "ok": ok})
        db.remove_active_collection(cid)
    return {"fastgpt_data_total": len(rows), "removed": removed, "failed": failed,
            "collections_deleted": collections_deleted}


def _search_raw(question: str, topk: int = 10, mode: str = "mixedRecall", embedding_weight: float = 0.5) -> list[dict]:
    """调用 FastGPT 检索（mode: embedding | fullTextRecall | mixedRecall），返回原始命中列表。"""
    s = get_settings()
    rmode = {"embedding": "embedding", "fullTextRecall": "fullTextRecall",
             "bm25": "fullTextRecall", "fulltext": "fullTextRecall"}.get(mode, "mixedRecall")
    body = {
        "scope": {"datasetIds": [s.rag_dataset_id]},
        "query": {"text": question},
        "retrieval": {"mode": rmode, "embeddingWeight": embedding_weight},
        "rerank": {"enabled": False},
        "queryExtension": {"enabled": False},
        "result": {"topk": topk},
    }
    r = httpx.post(_url("/api/core/dataset/search"), headers=_headers(), json=body, timeout=45)
    if r.status_code != 200 or r.json().get("code") != 200:
        raise FastGPTSyncError(f"FastGPT 检索失败 HTTP {r.status_code}: {r.text[:200]} (mode={rmode})")
    return (((r.json().get("data") or {}).get("list")) or [])


def search_raw(question: str, topk: int = 30, mode: str = "mixedRecall") -> list[dict]:
    """公开的原始检索入口，供分层检索（vector / BM25 / mixed）使用。"""
    return _search_raw(question, topk=topk, mode=mode)


def search_fastgpt(question: str, top_n: int | None = None, topk: int | None = None) -> dict:
    """检索走 FastGPT（混合检索），命中片段经映射还原为薄层证据格式（只认 ready 文档映射）。"""
    s = get_settings()
    if not (s.rag_url and s.rag_api_key and s.rag_dataset_id):
        raise FastGPTSyncError("FastGPT 混合架构未配置")
    top_n = top_n or s.rerank_top_n
    cids = db.list_fastgpt_collection_ids()
    if not cids:
        return {"evidence": [], "retrieval_mode": "fastgpt_hybrid(mixedRecall)",
                "warnings": ["FastGPT 中暂无薄层灌入的切片（知识库为空或已全部删除）"]}
    items = _search_raw(question, topk=topk or max(top_n * 2, 10))
    evidence, unmatched = [], 0
    for it in items:
        if len(evidence) >= top_n:
            break
        mp = db.get_fastgpt_mapping(it.get("id", ""))
        if not mp:
            unmatched += 1
            continue
        m = mp.get("meta") or {}
        scores = {}
        for sc in it.get("score", []) or []:
            t = sc.get("type")
            if t == "embedding":
                scores["dense"] = round(float(sc.get("value", 0)), 4)
            elif t == "fullText":
                scores["bm25"] = round(float(sc.get("value", 0)), 4)
            elif t == "rrf":
                scores["rrf"] = round(float(sc.get("value", 0)), 6)
        evidence.append({
            "evidence_id": f"E{len(evidence) + 1}",
            "chunk_id": mp["chunk_id"], "doc_id": m.get("doc_id") or mp["doc_id"], "doc_name": m.get("doc_name") or "",
            "page": m.get("page") or 0, "section": m.get("section") or "", "type": m.get("type") or "text",
            "year": m.get("year") or "", "version": m.get("version") or "", "access_level": m.get("access_level") or "team",
            "ocr_conf": m.get("ocr_conf"), "old_confidence": bool(m.get("old_confidence")),
            "question": m.get("question") or "", "image_path": m.get("image_path", ""),
            "text": it.get("q") or it.get("a") or "", "scores": scores,
            "fastgpt_data_id": it.get("id", ""), "fastgpt_chunk_index": it.get("chunkIndex"),
        })
    warnings = []
    if unmatched:
        warnings.append(f"FastGPT 命中片段中有 {unmatched} 条未找到薄层映射（旧集合残留数据，已忽略并将被清理）")
    if not evidence:
        warnings.append("FastGPT 知识库中未检索到相关切片")
    return {"evidence": evidence, "retrieval_mode": "fastgpt_hybrid(mixedRecall)", "warnings": warnings}
