"""导出最终全量实例（deploy/data_opt_full4）全部 184 份文档的最终状态与阶段耗时，并汇总统计。"""
from __future__ import annotations

import csv
import json
import sqlite3
import statistics
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "deploy" / "data_opt_full4" / "app.db"
OUT = ROOT / "evidence" / "full_ingestion" / "final_state.json"
CSV_OUT = ROOT / "evidence" / "full_ingestion" / "final_per_doc.csv"


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f), 1)


def stats(xs):
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": round(statistics.mean(xs), 1), "p50": pct(xs, 0.5), "p90": pct(xs, 0.9),
            "p95": pct(xs, 0.95), "max": round(max(xs), 1), "sum": round(sum(xs), 1)}


def main() -> None:
    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    rows = []
    for r in con.execute("select * from documents order by upload_time, rowid"):
        d = dict(r)
        meta = json.loads(d.get("meta") or "{}")
        tm = json.loads(d.get("timings") or "{}")
        chunks = con.execute("select count(*) from chunks where doc_id=?", (d["id"],)).fetchone()[0]
        maps = con.execute("select count(*) from fastgpt_map where doc_id=?", (d["id"],)).fetchone()[0]
        rows.append({
            "document_id": d["id"], "batch_id": d.get("batch_id"), "filename": d["filename"],
            "rel_path": meta.get("source_path") or "", "file_type": d["file_type"],
            "file_size": d["size_bytes"], "status": d["status"], "error": d.get("error") or "",
            "error_category": meta.get("error_category") or "",
            "attempts": d.get("attempts") or 0, "retry_count": d.get("retry_count") or 0,
            "chunk_count": chunks, "fastgpt_map_count": maps,
            "page_count": meta.get("page_count") or 0, "ocr_page_count": meta.get("ocr_page_count") or 0,
            "table_page_count": meta.get("table_page_count") or 0,
            "triage_summary": meta.get("triage_summary") or {},
            "conversion_detail": meta.get("conversion_detail") or {},
            "queue_wait_ms": tm.get("queue_wait_ms", 0), "conversion_ms": tm.get("conversion_ms", 0),
            "triage_ms": tm.get("triage_ms", 0), "parsing_ms": tm.get("parsing_ms", 0),
            "table_ms": tm.get("table_ms", 0), "ocr_ms": tm.get("ocr_ms", 0),
            "ocr_queue_wait_ms": tm.get("ocr_queue_wait_ms", 0), "chunking_ms": tm.get("chunking_ms", 0),
            "embedding_ms": tm.get("embedding_ms", 0), "sqlite_ms": tm.get("sqlite_ms", 0),
            "fastgpt_push_ms": tm.get("fastgpt_push_ms", 0), "index_wait_ms": tm.get("index_wait_ms", 0),
            "service_ms": tm.get("service_ms", 0), "end_to_end_ms": tm.get("end_to_end_ms", 0),
            "fastgpt_index_info": meta.get("fastgpt_index_info") or {},
        })
    con.close()
    ready = [x for x in rows if x["status"] == "ready"]
    failed = [x for x in rows if x["status"] == "failed"]
    stage_keys = ["queue_wait_ms", "conversion_ms", "triage_ms", "parsing_ms", "table_ms", "ocr_ms",
                  "ocr_queue_wait_ms", "chunking_ms", "embedding_ms", "sqlite_ms", "fastgpt_push_ms",
                  "index_wait_ms", "service_ms", "end_to_end_ms"]
    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database": str(DB),
        "total": len(rows), "ready": len(ready), "failed": len(failed),
        "by_ext": {ext: {"total": sum(1 for x in rows if x["file_type"] == ext),
                         "ready": sum(1 for x in ready if x["file_type"] == ext),
                         "failed": sum(1 for x in failed if x["file_type"] == ext)}
                   for ext in ("pdf", "doc")},
        "chunks_ready": sum(x["chunk_count"] for x in ready),
        "chunks_failed_residue": sum(x["chunk_count"] for x in failed),
        "fastgpt_map_ready": sum(x["fastgpt_map_count"] for x in ready),
        "pages_total": sum(x["page_count"] for x in rows),
        "ocr_pages_total": sum(x["ocr_page_count"] for x in rows),
        "table_pages_total": sum(x["table_page_count"] for x in rows),
        "ready_stats": {k: stats([float(x.get(k) or 0) for x in ready]) for k in stage_keys},
        "all_terminal_stats": {k: stats([float(x.get(k) or 0) for x in rows if x["status"] in ("ready", "failed")])
                               for k in ("queue_wait_ms", "service_ms", "end_to_end_ms")},
        "failed_list": [{"filename": x["filename"], "rel_path": x["rel_path"], "error": x["error"],
                         "error_category": x["error_category"], "document_id": x["document_id"]} for x in failed],
        "slowest_ready": sorted([{"filename": x["filename"], "chunks": x["chunk_count"], "pages": x["page_count"],
                                  "ocr_pages": x["ocr_page_count"], "parsing_ms": x["parsing_ms"],
                                  "ocr_ms": x["ocr_ms"], "index_wait_ms": x["index_wait_ms"],
                                  "service_ms": x["service_ms"], "end_to_end_ms": x["end_to_end_ms"]} for x in ready],
                                key=lambda z: -float(z["end_to_end_ms"] or 0))[:12],
        "largest_ready": sorted([{"filename": x["filename"], "chunks": x["chunk_count"],
                                  "index_wait_ms": x["index_wait_ms"], "end_to_end_ms": x["end_to_end_ms"]} for x in ready],
                                key=lambda z: -int(z["chunks"] or 0))[:10],
        "retried_docs": [{"filename": x["filename"], "attempts": x["attempts"], "retry_count": x["retry_count"],
                          "status": x["status"], "chunks": x["chunk_count"]} for x in rows if (x["attempts"] or 0) > 1],
    }
    OUT.write_text(json.dumps({"summary": summary, "per_doc": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    with CSV_OUT.open("w", encoding="utf-8-sig", newline="") as fh:
        keys = ["document_id", "batch_id", "filename", "rel_path", "file_type", "file_size", "status", "error",
                "error_category", "attempts", "retry_count", "chunk_count", "fastgpt_map_count", "page_count",
                "ocr_page_count", "table_page_count"] + stage_keys
        w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for x in rows:
            w.writerow(x)
    print(json.dumps({k: summary[k] for k in ("total", "ready", "failed", "by_ext", "chunks_ready",
                                               "fastgpt_map_ready", "pages_total", "ocr_pages_total",
                                               "table_pages_total")}, ensure_ascii=False, indent=1))
    print("ready end_to_end:", summary["ready_stats"]["end_to_end_ms"])
    print("ready service:", summary["ready_stats"]["service_ms"])
    print("failed:", [(f["filename"][:40], f["error"][:60]) for f in summary["failed_list"]])
    print("retried:", [(r["filename"][:35], r["attempts"], r["status"]) for r in summary["retried_docs"]])


if __name__ == "__main__":
    main()
