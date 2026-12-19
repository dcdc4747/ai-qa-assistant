"""C 档抽样批量入库（薄层）：真实执行解析/切片/向量化，记录逐份耗时、失败率、内存峰值、磁盘占用。"""
from __future__ import annotations
import json, os, sys, time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "evaluation" / "c_data"
os.environ["DATA_DIR"] = str(DATA)
os.environ["RERANK_ENABLED"] = "false"
sys.path.insert(0, str(ROOT / "backend"))
import psutil  # noqa: E402

proc = psutil.Process()
from app import db  # noqa: E402
from app.services import ingest  # noqa: E402

SRC = ROOT / "evaluation" / "c_samples"
MANIFEST = json.loads((ROOT / "evaluation" / "c_samples_manifest.json").read_text(encoding="utf-8"))
OUT = ROOT / "evaluation" / "results" / "c_samples_results.json"

if DATA.exists():
    import shutil
    shutil.rmtree(DATA, ignore_errors=True)

# 清空同一进程内的旧连接缓存（新进程无需处理）
t_all = time.time()
rows = []
peak_rss = 0.0
for i, m in enumerate(MANIFEST, start=1):
    fp = SRC / m["name"]
    content = fp.read_bytes()
    t0 = time.time()
    doc = ingest.save_upload(m["name"], content)
    ingest.process_document(doc["id"])
    got = db.get_document(doc["id"])
    dt = time.time() - t0
    rss = proc.memory_info().rss / 1024 / 1024
    peak_rss = max(peak_rss, rss)
    chunks = db.list_chunks(doc["id"]) if got and got["status"] == "ready" else []
    types = Counter(c["type"] for c in chunks)
    rows.append({"name": m["name"], "kind": m["kind"], "expected": m["expected"], "status": got["status"] if got else "missing",
                 "error": got["error"] if got else "", "secs": round(dt, 2), "chunks": len(chunks), "chunk_types": dict(types),
                 "ocr_confs": [c["ocr_conf"] for c in chunks if c["type"] == "ocr"], "size_bytes": len(content)})
    print(f"[{i}/{len(MANIFEST)}] {m['kind']:12s} {got['status']:6s} {dt:5.1f}s chunks={len(chunks)} {m['name'][:32]} | {str(got['error'])[:40]}")

total_secs = round(time.time() - t_all, 1)
by_kind = {}
for r in rows:
    k = r["kind"]
    by_kind.setdefault(k, {"total": 0, "ready": 0, "failed": 0, "secs": 0.0, "chunks": 0})
    by_kind[k]["total"] += 1
    by_kind[k]["ready" if r["status"] == "ready" else "failed"] += 1
    by_kind[k]["secs"] = round(by_kind[k]["secs"] + r["secs"], 2)
    by_kind[k]["chunks"] += r["chunks"]

data_dir_bytes = sum(f.stat().st_size for f in DATA.rglob("*") if f.is_file()) if DATA.exists() else 0
summary = {
    "generated_at": datetime.now().isoformat(timespec="seconds"),
    "note": "C 档为拟真替代抽样：原 SCI 写作文件夹未在本机找到；12 PDF + 6 真实旧版 .doc 副本 + 2 海报 PNG = 20 份",
    "total": len(rows), "ready": sum(1 for r in rows if r["status"] == "ready"), "failed": sum(1 for r in rows if r["status"] == "failed"),
    "success_rate": round(sum(1 for r in rows if r["status"] == "ready") / len(rows), 3),
    "total_secs": total_secs, "avg_sec_per_doc": round(total_secs / len(rows), 2),
    "peak_python_rss_mib": round(peak_rss, 1), "data_dir_mib": round(data_dir_bytes / 1024 / 1024, 1),
    "by_kind": by_kind,
    "old_doc_error_examples": [r["error"] for r in rows if r["kind"] == "legacy_doc"][:2],
}
OUT.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
print("SUMMARY", json.dumps(summary, ensure_ascii=False)[:900])
