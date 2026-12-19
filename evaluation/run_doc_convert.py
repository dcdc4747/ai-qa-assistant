"""旧版 .doc 验证：LibreOffice headless（kb-lo-convert 容器）转 docx 后按薄层真实链路入库。
6 份真实旧版 .doc 副本 + 1 份损坏文件失败对照；隔离 DATA_DIR，不污染主库。结果写 evaluation/results/doc_convert_results.json。
"""
from __future__ import annotations
import json, os, shutil, sys, time
from datetime import datetime
from pathlib import Path
from collections import Counter

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "evaluation" / "doc_convert_data"
if DATA.exists():
    shutil.rmtree(DATA, ignore_errors=True)
os.environ["DATA_DIR"] = str(DATA)
os.environ["RAG_HYBRID_ENABLED"] = "false"
sys.path.insert(0, str(ROOT / "backend"))
from app import db  # noqa: E402
from app.services import ingest  # noqa: E402
from app.services.parser import convert_doc_with_libreoffice  # noqa: E402

SRC = ROOT / "evaluation/c_samples"
OUT = ROOT / "evaluation/results/doc_convert_results.json"
rows = []
for i in range(1, 7):
    fp = SRC / f"legacy_{i:02d}.doc"
    doc_id = db.new_id("chk")
    # 先单独测 LibreOffice 转换本身（可观察输出文件与耗时）
    t0 = time.time()
    conv_info = {"ok": False, "error": "", "docx_path": "", "docx_bytes": 0, "secs": None}
    try:
        out = convert_doc_with_libreoffice(fp, doc_id + "_conv")
        conv_info.update({"ok": True, "docx_path": str(out.relative_to(ROOT)), "docx_bytes": out.stat().st_size,
                          "secs": round(time.time() - t0, 2)})
    except Exception as exc:  # noqa: BLE001
        conv_info.update({"error": str(exc)[:300], "secs": round(time.time() - t0, 2)})
    # 再走完整入库链路（parse_file 会自动调用 LibreOffice 转换）
    t1 = time.time()
    doc = ingest.save_upload(fp.name, fp.read_bytes())
    ingest.process_document(doc["id"])
    got = db.get_document(doc["id"])
    total_s = round(time.time() - t1, 1)
    chunks = db.list_chunks(doc["id"]) if got and got["status"] == "ready" else []
    types = Counter(c["type"] for c in chunks)
    rows.append({"file": fp.name, "size_bytes": fp.stat().st_size, "convert": conv_info,
                 "ingest_status": got["status"] if got else "missing", "ingest_error": (got or {}).get("error", "")[:300],
                 "ingest_total_secs": total_s, "chunks": len(chunks), "chunk_types": dict(types),
                 "sample_text": (chunks[0]["text"][:120] if chunks else "")})
    print(f"[{i}/6] {fp.name} convert={'OK '+str(conv_info['secs'])+'s' if conv_info['ok'] else 'FAIL'} ingest={rows[-1]['ingest_status']} chunks={len(chunks)} total={total_s}s err={rows[-1]['ingest_error'][:60]}", flush=True)

# 失败对照：损坏文件
bad = SRC / "legacy_broken.doc"
bad.write_bytes(os.urandom(512))  # 随机二进制：LibreOffice 会产出乱码 docx，需由可读性校验拦截
doc = ingest.save_upload(bad.name, bad.read_bytes())
ingest.process_document(doc["id"])
got = db.get_document(doc["id"])
bad_row = {"file": bad.name, "ingest_status": got["status"], "ingest_error": got["error"][:400], "chunks": db.count_chunks(doc["id"])}
bad.unlink(missing_ok=True)
print("broken:", bad_row)

summary = {
    "generated_at": datetime.now().isoformat(timespec="seconds"),
    "converter": "LibreOffice headless via Docker image kb-lo-convert:7.x (debian:bookworm-slim + libreoffice-writer-nogui)",
    "total": len(rows), "convert_ok": sum(1 for r in rows if r["convert"]["ok"]),
    "ingest_ready": sum(1 for r in rows if r["ingest_status"] == "ready"),
    "ingest_failed": sum(1 for r in rows if r["ingest_status"] == "failed"),
    "avg_convert_secs": round(sum(r["convert"]["secs"] or 0 for r in rows) / len(rows), 1),
    "avg_total_secs": round(sum(r["ingest_total_secs"] for r in rows) / len(rows), 1),
    "total_chunks": sum(r["chunks"] for r in rows),
    "broken_control": bad_row,
}
OUT.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
print("SUMMARY", json.dumps(summary, ensure_ascii=False)[:600])
