"""优化版批量入库压测执行器：上传真实语料到 8011 测试实例 → 轮询终态 → 导出逐文档/阶段/队列/资源证据。

用法：
  backend/.venv/Scripts/python.exe evaluation/opt_ingest_run.py --base http://127.0.0.1:8011 \
      --batch matrix_B --out-dir evidence/optimization/matrix_B --limit 24 --select stratified
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
CORPUS = Path(r"D:\BaiduNetdiskDownload\水导文字版启发\SCI论文写作保姆级指导资料")
MANIFEST = ROOT / "evaluation" / "results" / "bigkb_stress_corpus_manifest.json"


def atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return round(xs[f] + (xs[c] - xs[f]) * (k - f), 1)


def select_files(manifest: dict, limit: int, mode: str, only_rels: list[str] | None = None) -> list[dict]:
    files = [f for f in manifest["files"] if f["ext"] in (".pdf", ".doc")]
    if only_rels:
        wanted = set(only_rels)
        return [f for f in files if f["rel_path"] in wanted]
    if limit <= 0 or limit >= len(files):
        def _prio(f):
            pri = 0 if "科技英语常用词汇用法手册" in f["rel_path"] else (1 if f["ext"] == ".pdf" else 2)
            return (pri, f["rel_path"])
        return sorted(files, key=_prio)
    if mode == "first":
        files.sort(key=lambda f: (0 if f["ext"] == ".pdf" else 1, f["rel_path"]))
        return files[:limit]
    # stratified: 按扩展名/大小分层抽样，保证包含大文件、扫描件、.doc 与模板 .doc
    pdfs = sorted([f for f in files if f["ext"] == ".pdf"], key=lambda f: -f["size_bytes"])
    docs = sorted([f for f in files if f["ext"] == ".doc" and "EndNoteTemplates" not in f["rel_path"]],
                  key=lambda f: -f["size_bytes"])
    templates = [f for f in files if f["ext"] == ".doc" and "EndNoteTemplates" in f["rel_path"]]
    rng = random.Random(20261220)
    out: list[dict] = []
    # 大 PDF 3 份 + 中等/小 PDF + 大/小 DOC + 模板 DOC
    n_pdf = max(1, int(limit * 0.62))
    n_doc = max(1, int(limit * 0.25))
    n_tpl = max(0, limit - n_pdf - n_doc)
    out.extend(pdfs[:3])
    rest = pdfs[3:]
    if n_pdf - 3 > 0 and rest:
        out.extend(rng.sample(rest, min(len(rest), n_pdf - 3)))
    out.extend(docs[:2])
    rest_d = docs[2:]
    if n_doc - 2 > 0 and rest_d:
        out.extend(rng.sample(rest_d, min(len(rest_d), n_doc - 2)))
    if n_tpl > 0 and templates:
        out.extend(rng.sample(templates, min(len(templates), n_tpl)))
    seen = set()
    uniq = []
    for f in out:
        if f["rel_path"] not in seen:
            seen.add(f["rel_path"])
            uniq.append(f)
    return uniq[:limit]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8011")
    ap.add_argument("--batch", default=f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--select", default="stratified", choices=["stratified", "first", "all"])
    ap.add_argument("--only", default="", help="逗号分隔的 rel_path 列表")
    ap.add_argument("--poll-interval", type=float, default=2.0)
    ap.add_argument("--timeout", type=float, default=7200.0)
    ap.add_argument("--no-upload", action="store_true", help="只等待当前实例中已存在的本批次文档")
    ap.add_argument("--resume", action="store_true", help="跳过已上传过的同名文件（按 source_path）")
    ap.add_argument("--metrics-dir", default="", help="后端 metrics 目录（默认 deploy/data_opt_test/metrics）")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / "evidence" / "optimization" / args.batch
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    only = [x for x in args.only.split("||") if x.strip()]
    files = select_files(manifest, args.limit, "first" if args.select == "first" else "stratified", only or None)
    print(f"batch={args.batch} files={len(files)} out={out_dir}", flush=True)

    summary: dict = {"batch_id": args.batch, "base": base, "started_at": datetime.now().isoformat(timespec="seconds"),
                     "out_dir": str(out_dir), "selected_files": [f["rel_path"] for f in files],
                     "health_8080_before": None, "health_8011_before": None, "files": {}}
    try:
        summary["health_8080_before"] = httpx.get("http://localhost:8080/api/health", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        summary["health_8080_before"] = {"error": str(exc)}
    try:
        summary["health_8011_before"] = httpx.get(base + "/api/health", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        summary["health_8011_before"] = {"error": str(exc)}
    try:
        summary["pipeline_before"] = httpx.get(base + "/api/ingest/status", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        summary["pipeline_before"] = {"error": str(exc)}

    t_start = time.time()
    uploaded: dict[str, dict] = {}
    if not args.no_upload:
        with httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0)) as client:
            existing = {}
            if args.resume:
                try:
                    for d in client.get(base + "/api/documents", timeout=30).json().get("documents", []):
                        sp = (d.get("meta") or {}).get("source_path")
                        if sp:
                            existing[sp] = d
                except Exception:  # noqa: BLE001
                    pass
            for i, f in enumerate(files, start=1):
                rel = f["rel_path"]
                if args.resume and rel in existing:
                    uploaded[rel] = existing[rel]
                    continue
                p = CORPUS / rel
                t0 = time.time()
                try:
                    with p.open("rb") as fh:
                        r = client.post(base + "/api/documents/upload",
                                        files={"files": (p.name, fh, "application/octet-stream")},
                                        data={"batch_id": args.batch, "source_path": rel,
                                              "source_file_size": str(f["size_bytes"])})
                    if r.status_code != 200:
                        uploaded[rel] = {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
                    else:
                        docs = r.json().get("documents") or []
                        uploaded[rel] = docs[0] if docs else {"error": "empty documents"}
                except Exception as exc:  # noqa: BLE001
                    uploaded[rel] = {"error": f"{type(exc).__name__}: {exc}"}
                print(f"[upload {i}/{len(files)}] {rel[:70]} -> {uploaded[rel].get('id') or uploaded[rel].get('error')} "
                      f"({time.time()-t0:.2f}s)", flush=True)
    summary["uploaded_at"] = datetime.now().isoformat(timespec="seconds")

    # 轮询批次终态 + 队列采样
    queue_samples = []
    seen_doc_ids: set[str] = set()
    terminal = ("ready", "failed")
    final_docs: dict[str, dict] = {}
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        while True:
            elapsed = time.time() - t_start
            try:
                st = client.get(base + "/api/ingest/status", timeout=15).json()
            except Exception as exc:  # noqa: BLE001
                st = {"error": str(exc)}
            queue_samples.append({"ts": datetime.now().isoformat(timespec="seconds"), "elapsed_s": round(elapsed, 1),
                                  "status_counts": st.get("status_counts"), "doc_workers": st.get("doc_workers"),
                                  "index_queue": st.get("index_queue"), "pending": st.get("pending")})
            # 取本批次全部文档
            docs = []
            try:
                all_docs = client.get(base + "/api/documents", timeout=30).json().get("documents", [])
                docs = [d for d in all_docs if d.get("batch_id") == args.batch]
                for d in docs:
                    seen_doc_ids.add(d["id"])
                    final_docs[d["id"]] = d
            except Exception as exc:  # noqa: BLE001
                print("poll documents error", exc, flush=True)
            done = bool(docs) and all(d.get("status") in terminal for d in docs) and len(docs) >= len(files)
            counts = st.get("status_counts") or {}
            pending_active = sum(v for k, v in counts.items() if k not in terminal)
            if done and pending_active == 0:
                break
            if elapsed > args.timeout:
                print("TIMEOUT waiting batch; continuing with current state", flush=True)
                break
            time.sleep(args.poll_interval)
    wall = round(time.time() - t_start, 2)
    summary["wall_seconds"] = wall
    summary["finished_at"] = datetime.now().isoformat(timespec="seconds")
    summary["queue_samples"] = queue_samples
    try:
        summary["pipeline_after"] = httpx.get(base + "/api/ingest/status", timeout=15).json()
    except Exception as exc:  # noqa: BLE001
        summary["pipeline_after"] = {"error": str(exc)}
    try:
        summary["health_8080_after"] = httpx.get("http://localhost:8080/api/health", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        summary["health_8080_after"] = {"error": str(exc)}
    try:
        summary["health_8011_after"] = httpx.get(base + "/api/health", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        summary["health_8011_after"] = {"error": str(exc)}

    # 逐文档明细
    rows = []
    for rel, up in uploaded.items():
        did = up.get("id")
        d = final_docs.get(did) if did else None
        if d is None and did:
            try:
                d = httpx.get(f"{base}/api/documents/{did}", timeout=15).json()
            except Exception:  # noqa: BLE001
                d = None
        d = d or {}
        tm = d.get("timings") or {}
        meta = d.get("meta") or {}
        rows.append({
            "rel_path": rel, "document_id": did or "", "filename": d.get("filename") or Path(rel).name,
            "file_type": d.get("file_type") or Path(rel).suffix.lstrip("."),
            "file_size": d.get("size_bytes") or 0, "status": d.get("status") or up.get("error") or "unknown",
            "error": (d.get("error") or up.get("error") or "")[:300],
            "error_category": (d.get("meta") or {}).get("error_category") or "",
            "chunk_count": d.get("chunk_count") or 0,
            "page_count": meta.get("page_count") or 0,
            "ocr_page_count": meta.get("ocr_page_count") or 0,
            "table_page_count": meta.get("table_page_count") or 0,
            "queue_wait_ms": tm.get("queue_wait_ms", 0), "conversion_ms": tm.get("conversion_ms", 0),
            "triage_ms": tm.get("triage_ms", 0), "parsing_ms": tm.get("parsing_ms", 0),
            "table_ms": tm.get("table_ms", 0), "ocr_ms": tm.get("ocr_ms", 0),
            "ocr_queue_wait_ms": tm.get("ocr_queue_wait_ms", 0),
            "chunking_ms": tm.get("chunking_ms", 0), "embedding_ms": tm.get("embedding_ms", 0),
            "sqlite_ms": tm.get("sqlite_ms", 0), "fastgpt_push_ms": tm.get("fastgpt_push_ms", 0),
            "index_wait_ms": tm.get("index_wait_ms", 0), "service_ms": tm.get("service_ms", 0),
            "end_to_end_ms": tm.get("end_to_end_ms", 0),
            "attempts": d.get("attempts") or 0, "retry_count": d.get("retry_count") or 0,
            "triage_summary": json.dumps(meta.get("triage_summary") or {}, ensure_ascii=False),
            "conversion_detail": json.dumps(meta.get("conversion_detail") or {}, ensure_ascii=False),
        })
    rows.sort(key=lambda r: r["rel_path"])
    summary["per_doc"] = rows
    done_rows = [r for r in rows if r["status"] in ("ready", "failed")]
    ready = [r for r in rows if r["status"] == "ready"]
    failed = [r for r in rows if r["status"] == "failed"]

    def stats(key: str, rs: list[dict]) -> dict:
        xs = [float(r.get(key) or 0) for r in rs if r.get("status") == "ready"]
        if not xs:
            xs = [float(r.get(key) or 0) for r in rs]
        return {"n": len(xs), "mean": round(statistics.mean(xs), 1) if xs else None,
                "p50": pct(xs, 0.5), "p90": pct(xs, 0.9), "p95": pct(xs, 0.95),
                "max": round(max(xs), 1) if xs else None, "sum": round(sum(xs), 1)}

    summary["summary"] = {
        "selected": len(files), "completed": len(done_rows), "ready": len(ready), "failed": len(failed),
        "wall_seconds": wall,
        "ready_by_ext": {ext: sum(1 for r in ready if r["file_type"] == ext) for ext in ("pdf", "doc")},
        "failed_by_ext": {ext: sum(1 for r in failed if r["file_type"] == ext) for ext in ("pdf", "doc")},
        "end_to_end_ms": stats("end_to_end_ms", rows),
        "service_ms": stats("service_ms", rows),
        "queue_wait_ms": stats("queue_wait_ms", rows),
        "index_wait_ms": stats("index_wait_ms", rows),
        "stage_mean_ms_ready": {k: round(statistics.mean([float(r.get(k) or 0) for r in ready]), 1) if ready else None
                                for k in ("conversion_ms", "triage_ms", "parsing_ms", "table_ms", "ocr_ms",
                                          "chunking_ms", "embedding_ms", "sqlite_ms", "fastgpt_push_ms", "index_wait_ms")},
        "stage_sum_ms_ready": {k: round(sum(float(r.get(k) or 0) for r in ready), 1) for k in
                               ("conversion_ms", "triage_ms", "parsing_ms", "table_ms", "ocr_ms", "chunking_ms",
                                "embedding_ms", "sqlite_ms", "fastgpt_push_ms", "index_wait_ms")},
        "chunks_ready": sum(int(r.get("chunk_count") or 0) for r in ready),
        "pages_total": sum(int(r.get("page_count") or 0) for r in rows),
        "ocr_pages_total": sum(int(r.get("ocr_page_count") or 0) for r in rows),
        "table_pages_total": sum(int(r.get("table_page_count") or 0) for r in rows),
        "throughput_docs_per_min": round(len(ready) / wall * 60, 2) if wall else None,
        "failure_categories": {},
    }
    cats: dict[str, int] = {}
    for r in failed:
        c = r["error_category"] or "unknown"
        cats[c] = cats.get(c, 0) + 1
    summary["summary"]["failure_categories"] = cats

    atomic_write(out_dir / "run_summary.json", summary)
    # CSV
    if rows:
        with (out_dir / "per_doc.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow(r)
    with (out_dir / "queue_samples.jsonl").open("w", encoding="utf-8") as fh:
        for s in queue_samples:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    # 复制后端 metrics 文件快照
    metrics_dir = Path(args.metrics_dir) if args.metrics_dir else (ROOT / "deploy" / "data_opt_test" / "metrics")
    if metrics_dir.exists():
        (out_dir / "metrics").mkdir(exist_ok=True)
        import shutil

        for name in ("docs_metrics.jsonl", "resource_samples.jsonl", "concurrency_adjustments.jsonl",
                     "pipeline_events.jsonl", "embedding_requests.jsonl", "fastgpt_push.jsonl",
                     "index_confirm.jsonl", "triage_pages.jsonl", "collection_create.jsonl", "errors.jsonl"):
            src = metrics_dir / name
            if src.exists():
                shutil.copyfile(src, out_dir / "metrics" / name)
    print(json.dumps(summary["summary"], ensure_ascii=False, indent=1)[:4000], flush=True)
    print("saved", out_dir / "run_summary.json", flush=True)


if __name__ == "__main__":
    main()
