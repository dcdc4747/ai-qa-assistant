"""入库优化改造的单元测试：原子认领/恢复、并行、GC 安全、pushData 分批回滚、索引确认门禁、分诊路由、Embedding 并发校验。"""
from __future__ import annotations

import io
import json
import threading
import time

import pytest


# ------------------------------ 任务认领 / 恢复 ------------------------------
def test_atomic_claim_concurrent(temp_app):
    from app import db

    doc = db.create_document(db.new_id("doc_"), "a.docx", "docx", 10)
    got = []
    lock = threading.Lock()

    def worker(i: int):
        r = db.claim_next_document(f"w{i}")
        if r:
            with lock:
                got.append(r["id"])

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert got == [doc["id"]]
    assert db.get_document(doc["id"])["status"] == "claimed"
    assert db.get_document(doc["id"])["attempts"] == 1


def test_stale_claim_recovery(temp_app):
    from app import db

    doc = db.create_document(db.new_id("doc_"), "a.docx", "docx", 10)
    db.claim_document(doc["id"], "w-dead")
    # 伪造过期心跳
    db.update_document(doc["id"], heartbeat_at="2020-01-01T00:00:00+08:00")
    res = db.recover_stale_documents(lease_seconds=1, max_attempts=3)
    assert doc["id"] in res["recovered"]
    d = db.get_document(doc["id"])
    assert d["status"] == "retryable"
    assert d["retry_count"] == 1
    # 再次认领并耗尽尝试次数 → 恢复时标记 failed
    db.claim_document(doc["id"], "w-dead2")
    db.update_document(doc["id"], attempts=3, heartbeat_at="2020-01-01T00:00:00+08:00")
    res2 = db.recover_stale_documents(lease_seconds=1, max_attempts=3)
    assert doc["id"] in res2["exhausted"]
    assert db.get_document(doc["id"])["status"] == "failed"


# ------------------------------ 并行处理（无全局串行锁） ------------------------------
def test_parallel_documents_processing(temp_app, monkeypatch):
    from app import db
    from app.config import get_settings
    from app.services import ingest, pipeline
    from app.services.chunker import Block
    from app.services.embedding import EmbeddingService

    monkeypatch.setenv("INGEST_WORKERS_START", "4")
    monkeypatch.setenv("INGEST_WORKERS_MIN", "4")
    monkeypatch.setenv("INGEST_WORKERS_MAX", "4")
    monkeypatch.setenv("INGEST_SAMPLE_INTERVAL", "0.2")
    monkeypatch.setenv("INGEST_ADAPTIVE_ENABLED", "false")
    get_settings.cache_clear()

    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_parse(path, doc_id, images_dir, ctx=None):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.35)
        with lock:
            active["now"] -= 1
        return [Block(kind="text", text="测试内容：青春卡月租 59 元，包含 30GB 流量。", page=1)]

    monkeypatch.setattr(ingest, "parse_file", fake_parse)
    monkeypatch.setattr(EmbeddingService, "embed", lambda self, texts: [[0.1] * 8 for _ in texts])
    monkeypatch.setattr(pipeline.IngestPipeline, "_warmup_ocr", lambda self: None)

    ids = []
    for i in range(4):
        d = ingest.save_upload(f"t{i}.txt", b"hello world", batch_id="b1")
        ids.append(d["id"])
    pipeline.reset_pipeline()
    p = pipeline.get_pipeline()
    try:
        p.start()
        p.wake()
        deadline = time.time() + 10
        while time.time() < deadline:
            sts = [db.get_document(i)["status"] for i in ids]
            if all(s in ("ready", "failed") for s in sts):
                break
            time.sleep(0.05)
    finally:
        p.stop()
        pipeline.reset_pipeline()
    sts = [db.get_document(i)["status"] for i in ids]
    assert sts == ["ready"] * 4
    # 4 份并行：解析阶段最大并发应 >= 2，且总耗时明显小于串行 1.4s
    assert active["max"] >= 2
    for i in ids:
        d = db.get_document(i)
        assert d["timings"]["service_ms"] > 0
        assert d["timings"]["end_to_end_ms"] >= d["timings"]["queue_wait_ms"]


# ------------------------------ FastGPT GC 安全 ------------------------------
def test_gc_aborts_on_incomplete_pagination(temp_app, monkeypatch):
    from app import db
    from app.config import get_settings
    from app.services import fastgpt_sync

    monkeypatch.setenv("RAG_HYBRID_GC", "true")
    monkeypatch.setenv("RAG_DATASET_ID", "ds_test")
    get_settings.cache_clear()
    deleted = []

    class Resp:
        def __init__(self, data):
            self.status_code = 200
            self._d = data

        def json(self):
            return self._d

    calls = {"n": 0}

    def fake_post(url, **kw):
        if url.endswith("/collection/listV2"):
            calls["n"] += 1
            if calls["n"] == 1:
                return Resp({"code": 200, "data": {"list": [{"_id": f"c{i}", "name": f"x·abcdef"} for i in range(100)], "total": 150}})
            return Resp({"code": 500, "data": None})
        if url.endswith("/collection/delete"):
            deleted.append(kw.get("json"))
            return Resp({"code": 200})
        return Resp({"code": 200, "data": {}})

    monkeypatch.setattr(fastgpt_sync.httpx, "post", fake_post)
    res = fastgpt_sync.gc_unmapped_collections()
    assert res and "error" in res[0]
    assert deleted == []  # 分页不完整绝不删除


def test_gc_protects_mapped_and_active_collections(temp_app, monkeypatch):
    from app import db
    from app.config import get_settings
    from app.services import fastgpt_sync

    monkeypatch.setenv("RAG_HYBRID_GC", "true")
    monkeypatch.setenv("RAG_DATASET_ID", "ds_test")
    get_settings.cache_clear()
    doc = db.create_document(db.new_id("doc_"), "a.docx", "docx", 10, batch_id="b")
    db.update_document(doc["id"], status="ready")
    db.add_fastgpt_mappings([{"data_id": "d1", "doc_id": doc["id"], "chunk_id": "c1", "meta": {"collection_id": "mapped"}}])
    db.add_active_collection("active1", doc["id"])
    cols = [
        {"_id": "mapped", "name": "a·111111"},
        {"_id": "active1", "name": "b·222222"},
        {"_id": "stale", "name": "old·333333"},
        {"_id": "foreign", "name": "客户手工集合"},
    ]
    deleted = []

    class Resp:
        def __init__(self, data):
            self.status_code = 200
            self._d = data

        def json(self):
            return self._d

    def fake_post(url, **kw):
        if url.endswith("/collection/listV2"):
            return Resp({"code": 200, "data": {"list": cols, "total": len(cols)}})
        if url.endswith("/collection/delete"):
            deleted.append(kw["json"]["collectionIds"][0])
            return Resp({"code": 200})
        return Resp({"code": 200, "data": {}})

    monkeypatch.setattr(fastgpt_sync.httpx, "post", fake_post)
    res = fastgpt_sync.gc_unmapped_collections()
    assert deleted == ["stale"]
    assert res and res[0]["ok"] is True


# ------------------------------ pushData 分批与回滚 ------------------------------
def _seed_doc_with_chunks(temp_app, n: int):
    from app import db

    doc = db.create_document(db.new_id("doc_"), "big.pdf", "pdf", 100, batch_id="b")
    rows = []
    for i in range(1, n + 1):
        cid = db.new_id("chk_")
        rows.append({"id": cid, "seq": i, "type": "text", "text": f"chunk {i}", "embed": b"x", "dim": 8,
                     "meta": {}})
    db.insert_chunks(doc["id"], rows)
    return doc


def test_push_document_batches_over_200(temp_app, monkeypatch):
    from app.config import get_settings
    from app.services import fastgpt_sync

    monkeypatch.setenv("FASTGPT_PUSH_BATCH_SIZE", "100")
    monkeypatch.setenv("RAG_HYBRID_ENABLED", "true")
    get_settings.cache_clear()
    doc = _seed_doc_with_chunks(temp_app, 250)
    calls = []

    class Resp:
        def __init__(self, data, status=200):
            self.status_code = status
            self._d = data
            self.text = json.dumps(data)
            self.headers = {"content-type": "application/json"}

        def json(self):
            return self._d

    def fake_new_collection(name, doc_id=""):
        return "cid1"

    def fake_post(url, **kw):
        if url.endswith("/data/pushData"):
            data = kw["json"]["data"]
            calls.append(len(data))
            return Resp({"code": 200, "data": {"dataIds": [f"did_{d['chunkIndex']}" for d in data]}})
        return Resp({"code": 200, "data": {}})

    monkeypatch.setattr(fastgpt_sync, "_new_collection", fake_new_collection)
    monkeypatch.setattr(fastgpt_sync.httpx, "post", fake_post)
    res = fastgpt_sync.push_document(doc["id"])
    assert calls == [100, 100, 50]
    assert res["pushed"] == 250
    assert len(temp_app.list_fastgpt_mappings_for_doc(doc["id"])) == 250


def test_push_document_rollback_on_failure(temp_app, monkeypatch):
    from app.config import get_settings
    from app.services import fastgpt_sync

    monkeypatch.setenv("FASTGPT_PUSH_BATCH_SIZE", "100")
    monkeypatch.setenv("RAG_HYBRID_ENABLED", "true")
    get_settings.cache_clear()
    doc = _seed_doc_with_chunks(temp_app, 150)
    deleted_data, deleted_collections = [], []
    state = {"calls": 0}

    class Resp:
        def __init__(self, data, status=200):
            self.status_code = status
            self._d = data
            self.text = json.dumps(data)
            self.headers = {"content-type": "application/json"}

        def json(self):
            return self._d

    def fake_new_collection(name, doc_id=""):
        return "cid_rb"

    def fake_post(url, **kw):
        if url.endswith("/data/pushData"):
            state["calls"] += 1
            if state["calls"] == 2:
                return Resp({"code": 400, "message": "bad"}, status=400)
            data = kw["json"]["data"]
            return Resp({"code": 200, "data": {"dataIds": [f"did_{d['chunkIndex']}" for d in data]}})
        if url.endswith("/collection/delete"):
            deleted_collections.append(kw["json"]["collectionIds"])
            return Resp({"code": 200})
        return Resp({"code": 200, "data": {}})

    def fake_request(method, url, **kw):
        if "data/delete" in url:
            deleted_data.append(kw.get("params", {}).get("id"))
            return Resp({"code": 200})
        return Resp({"code": 200})

    monkeypatch.setattr(fastgpt_sync, "_new_collection", fake_new_collection)
    monkeypatch.setattr(fastgpt_sync.httpx, "post", fake_post)
    monkeypatch.setattr(fastgpt_sync.httpx, "request", fake_request)
    with pytest.raises(fastgpt_sync.FastGPTSyncError):
        fastgpt_sync.push_document(doc["id"])
    assert len(deleted_data) == 100  # 已推的第一批全部回滚
    assert deleted_collections  # 集合已删除
    assert temp_app.list_fastgpt_mappings_for_doc(doc["id"]) == []


# ------------------------------ wait_indexed 门禁 ------------------------------
def _gate_mocks(monkeypatch, fastgpt_sync, wanted, *, missing_index=False, probe_hit=True, index_amount=None):
    class Resp:
        def __init__(self, data):
            self.status_code = 200
            self._d = data
            self.text = json.dumps(data)
            self.headers = {"content-type": "application/json"}

        def json(self):
            return self._d

    def fake_post(url, **kw):
        if url.endswith("/data/v2/list"):
            off = kw["json"].get("offset", 0)
            lst = [{"_id": x} for x in wanted][off:off + 30]
            return Resp({"code": 200, "data": {"list": lst}})
        if url.endswith("/dataset/search"):
            q = kw["json"]["query"]["text"]
            return Resp({"code": 200, "data": {"list": [{"id": (list(wanted)[0] if probe_hit else "other")}]}})
        return Resp({"code": 200, "data": {}})

    def fake_get(url, **kw):
        if url.endswith("/collection/detail"):
            return Resp({"code": 200, "data": {"indexAmount": index_amount if index_amount is not None else len(wanted),
                                               "errorCount": 0, "finalErrorAmount": 0, "trainingAmount": 0,
                                               "slowestTrainingStatus": "ready"}})
        if url.endswith("/data/detail"):
            did = kw["params"]["id"]
            if missing_index and did == list(wanted)[0]:
                return Resp({"code": 200, "data": {"indexes": []}})
            return Resp({"code": 200, "data": {"indexes": [{"type": "default", "dataId": "1"}]}})
        return Resp({"code": 200, "data": {}})

    monkeypatch.setattr(fastgpt_sync.httpx, "post", fake_post)
    monkeypatch.setattr(fastgpt_sync.httpx, "get", fake_get)
    monkeypatch.setattr(fastgpt_sync.time, "sleep", lambda s: None)


def test_wait_indexed_passes_with_full_verification(temp_app, monkeypatch):
    from app.services import fastgpt_sync

    wanted = ["d1", "d2", "d3", "d4", "d5"]
    _gate_mocks(monkeypatch, fastgpt_sync, wanted)
    ok, info = fastgpt_sync.wait_indexed("cid", wanted, ["p1", "p2", "p3"], timeout=1.0)
    assert ok is True
    assert info["probes_ok"] == 3 and info["index_verified"] == 5


def test_wait_indexed_fails_on_missing_chunk_index(temp_app, monkeypatch):
    from app.services import fastgpt_sync

    wanted = ["d1", "d2", "d3"]
    _gate_mocks(monkeypatch, fastgpt_sync, wanted, missing_index=True)
    ok, info = fastgpt_sync.wait_indexed("cid", wanted, ["p1", "p2", "p3"], timeout=0.3)
    assert ok is False
    assert info.get("index_verified", 0) < 3


def test_wait_indexed_fails_when_probes_miss(temp_app, monkeypatch):
    from app.services import fastgpt_sync

    wanted = ["d1", "d2", "d3"]
    _gate_mocks(monkeypatch, fastgpt_sync, wanted, probe_hit=False)
    ok, info = fastgpt_sync.wait_indexed("cid", wanted, ["p1", "p2", "p3"], timeout=0.3)
    assert ok is False
    assert info.get("probes_ok") == 0


# ------------------------------ 失败文档不可检索（BUG-001 修复） ------------------------------
def test_failed_document_mapping_not_visible(temp_app):
    from app import db

    doc = db.create_document(db.new_id("doc_"), "x.pdf", "pdf", 10)
    db.update_document(doc["id"], status="failed")
    db.add_fastgpt_mappings([{"data_id": "d_failed", "doc_id": doc["id"], "chunk_id": "c1",
                              "meta": {"collection_id": "c_failed"}}])
    assert db.get_fastgpt_mapping("d_failed") is None
    assert "c_failed" not in db.list_fastgpt_collection_ids()
    db.update_document(doc["id"], status="ready")
    assert db.get_fastgpt_mapping("d_failed") is not None
    assert "c_failed" in db.list_fastgpt_collection_ids()


# ------------------------------ Embedding 并发/校验 ------------------------------
class _FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.headers = {}
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def test_embedding_order_dim_and_bisect(temp_app, monkeypatch):
    from app.config import get_settings
    from app.services import embedding
    from app.services.embedding import EmbeddingError, EmbeddingService

    monkeypatch.setenv("EMBEDDING_DIM", "4")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "4")
    get_settings.cache_clear()
    calls = []

    class FakeClient:
        def post(self, url, headers=None, json=None):
            inp = json["input"]
            calls.append(len(inp))
            if len(inp) == 4 and any("BAD" in t for t in inp):
                return _FakeResp(400, {"error": "bad input"})
            if any("SHORTDIM" in t for t in inp):
                return _FakeResp(200, {"data": [{"index": i, "embedding": [0.1, 0.2]} for i in range(len(inp))]})
            # 故意乱序返回 index，验证按 index 排序后顺序与输入一致
            return _FakeResp(200, {"data": [{"index": i, "embedding": [float(i + 1)] * 4} for i in reversed(range(len(inp)))]})

    monkeypatch.setattr(embedding, "_get_client", lambda: FakeClient())
    svc = EmbeddingService()
    # 1) 正常：顺序保持
    vecs = svc.embed(["a", "b", "c", "d"])
    assert [v[0] for v in vecs] == [1.0, 2.0, 3.0, 4.0]
    # 2) 400 → 二分拆分后成功
    calls.clear()
    vecs2 = svc.embed(["x", "y", "BAD", "z"])
    assert len(vecs2) == 4
    assert any(c == 2 for c in calls)  # 发生了拆分
    # 3) 维度不符 → 显式失败
    with pytest.raises(EmbeddingError):
        svc.embed(["SHORTDIM"])


# ------------------------------ 页面分诊路由 ------------------------------
def test_pdf_triage_routes_and_no_false_table(temp_app, monkeypatch):
    import pymupdf
    from app.config import get_settings
    from app.services import parser

    get_settings.cache_clear()
    path = get_settings().data_path / "triage.pdf"
    doc = pymupdf.open()
    # 第 1 页：可靠文本页（无表格候选）
    p1 = doc.new_page()
    p1.insert_text((72, 72), "This is a normal text page with enough characters for reliable extraction. " * 3)
    # 第 2 页：文本 + 表格候选（绘制网格）
    p2 = doc.new_page()
    p2.insert_text((72, 60), "Table 1: Sample data columns and values")
    for i in range(4):
        p2.draw_line((60, 90 + i * 20), (500, 90 + i * 20))
    for j in range(4):
        p2.draw_line((60 + j * 140, 90), (60 + j * 140, 150))
    # 第 3 页：空白页
    doc.new_page()
    doc.save(str(path))
    doc.close()

    ocr_calls = []

    def fake_ocr(png, ctx=None, meta=None):
        ocr_calls.append(meta)
        return "ocr text", 0.9, 0.8, 1.0

    monkeypatch.setattr(parser, "_ocr_bytes_with_ctx", fake_ocr)
    ctx = parser.new_ctx()
    blocks = parser.parse_pdf(path, get_settings().data_path / "img", "doc_t", ctx=ctx)
    routes = {pg["page"]: pg["route"] for pg in ctx["triage_pages"]}
    assert routes[1] == "A"
    assert routes[2] == "B"
    assert routes[3] == "E"
    assert ctx["find_tables_calls"] == 1
    assert ctx["ocr_page_count"] == 0
    assert any(b.kind == "text" for b in blocks)
