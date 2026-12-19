"""大库压测批量入库脚本：逐文件调用测试实例 /api/documents/upload 并轮询到终态，逐文件落盘、可断点续跑。

不改业务代码、不绕过入库门禁（后端 process_document 的解析/向量化/FastGPT 全量索引探针门禁原样执行）。
用法：
  backend/.venv/Scripts/python.exe evaluation/bigkb_ingest.py --base http://127.0.0.1:8011
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"
CORPUS_ROOT = Path(r"D:\BaiduNetdiskDownload\水导文字版启发\SCI论文写作保姆级指导资料")
MANIFEST = RES / "bigkb_stress_corpus_manifest.json"
STATE = RES / "bigkb_stress_ingest_state.json"
LOG = RES / "bigkb_stress_ingest_log.jsonl"


def classify_error(error: str) -> str:
    if not error:
        return ""
    e = error.lower()
    if "转换失败" in error:
        return "conversion_failed"
    if "暂不支持" in error or "不支持的文件类型" in error:
        return "unsupported_format"
    if "ocr 失败" in e:
        return "ocr_failed"
    if "embedding" in e:
        return "embedding_failed"
    if "fastgpt 同步失败" in e:
        return "fastgpt_sync_failed"
    if "未能从文档中解析出任何有效文本" in error:
        return "parse_failed"
    if "docx" in e or "pdf" in e or "pymupdf" in e or "解析" in error:
        return "parse_failed"
    return "other_failed"


def atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def append_log(entry: dict) -> None:
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8011")
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--state", default=str(STATE))
    ap.add_argument("--exts", default=".pdf,.doc")
    ap.add_argument("--order", default="pdf_first", choices=["pdf_first", "doc_first", "manifest"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--poll", type=float, default=2.0)
    args = ap.parse_args()

    base = args.base.rstrip("/")
    exts = {e.strip().lower() for e in args.exts.split(",") if e.strip()}
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    files = [f for f in manifest["files"] if f["ext"] in exts]
    if args.order == "pdf_first":
        files.sort(key=lambda f: (0 if f["ext"] == ".pdf" else 1, f["rel_path"]))
    elif args.order == "doc_first":
        files.sort(key=lambda f: (0 if f["ext"] == ".doc" else 1, f["rel_path"]))
    else:
        files.sort(key=lambda f: f["rel_path"])

    state_path = Path(args.state)
    state: dict = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    state.setdefault("_meta", {
        "base": base,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "corpus_root": str(CORPUS_ROOT),
        "exts": sorted(exts),
        "note": "逐文件落盘；状态 ready/failed 视为终态，断点续跑跳过终态，未终态用原 doc_id 继续轮询",
    })
    state["_meta"]["last_run_started_at"] = datetime.now().isoformat(timespec="seconds")
    state["_meta"]["base"] = base
    atomic_write(state_path, state)
    LOG.parent.mkdir(parents=True, exist_ok=True)

    # 连通性检查
    h = httpx.get(base + "/api/health", timeout=15).json()
    print("test health:", json.dumps(h, ensure_ascii=False), flush=True)
    if h.get("documents", 0) == 1 and h.get("chunks") == 76:
        # 可能误连演示实例；演示实例 8080 不会被传入，这里仅防御
        raise SystemExit("base 返回 1 篇/76 切片，疑似演示实例，拒绝继续")

    done = 0
    with httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0)) as client:
        for idx, f in enumerate(files, start=1):
            rel = f["rel_path"]
            abs_path = CORPUS_ROOT / rel
            rec = state.get(rel)
            if rec and rec.get("status") in ("ready", "failed"):
                continue
            if args.limit and done >= args.limit:
                break
            done += 1
            rec = rec or {"rel_path": rel, "ext": f["ext"], "size_bytes": f["size_bytes"], "attempts": 0}
            rec["attempts"] = int(rec.get("attempts") or 0) + 1
            t0 = time.time()
            started = datetime.now().isoformat(timespec="seconds")
            print(f"[{idx}/{len(files)}] START {rel} ({f['size_bytes']/1024:.1f} KiB) attempt={rec['attempts']}", flush=True)
            try:
                if not abs_path.exists():
                    raise FileNotFoundError(f"源文件不存在: {abs_path}")
                if not rec.get("sha256"):
                    rec["sha256"] = sha256_file(abs_path)
                rec["started_at"] = started
                rec["last_attempt_started_at"] = started
                doc_id = rec.get("doc_id")
                if not doc_id:
                    with abs_path.open("rb") as fh:
                        r = client.post(base + "/api/documents/upload",
                                        files={"files": (abs_path.name, fh, "application/octet-stream")},
                                        data={"source_path": rel})
                    rec["upload_http_status"] = r.status_code
                    if r.status_code != 200:
                        raise RuntimeError(f"upload HTTP {r.status_code}: {r.text[:300]}")
                    docs = (r.json() or {}).get("documents") or []
                    if not docs:
                        raise RuntimeError(f"upload 返回空 documents: {r.text[:300]}")
                    d0 = docs[0]
                    if d0.get("error"):
                        raise RuntimeError(f"upload 拒绝: {d0['error']}")
                    doc_id = d0["id"]
                    rec["doc_id"] = doc_id
                    rec["status"] = d0.get("status") or "uploaded"
                    atomic_write(state_path, state)

                # 轮询到终态
                deadline = time.time() + args.timeout
                last = None
                while time.time() < deadline:
                    dr = client.get(f"{base}/api/documents/{doc_id}", timeout=30)
                    if dr.status_code != 200:
                        raise RuntimeError(f"查询文档失败 HTTP {dr.status_code}: {dr.text[:200]}")
                    d = dr.json()
                    last = d
                    st = d.get("status")
                    rec["status"] = st
                    rec["progress"] = d.get("progress")
                    if st in ("ready", "failed"):
                        break
                    time.sleep(args.poll)
                else:
                    raise TimeoutError(f"轮询超时（>{args.timeout}s），最后状态={rec.get('status')}")

                d = last or {}
                rec["finished_at"] = datetime.now().isoformat(timespec="seconds")
                rec["duration_s"] = round(time.time() - t0, 2)
                rec["status"] = d.get("status")
                rec["error"] = d.get("error") or ""
                rec["error_category"] = classify_error(rec["error"])
                rec["chunk_count"] = d.get("chunk_count") or 0
                meta = d.get("meta") or {}
                rec["fastgpt_collection_id"] = meta.get("fastgpt_collection_id")
                rec["fastgpt_pushed"] = meta.get("fastgpt_pushed")
                rec["fastgpt_indexed_verified"] = meta.get("fastgpt_indexed_verified")
                rec["fastgpt_index_info"] = meta.get("fastgpt_index_info")
                rec["chunk_types"] = meta.get("chunk_types") or {}
                rec["warnings"] = meta.get("warnings") or []
                rec["year"] = d.get("year") or ""
                rec["version"] = d.get("version") or ""
                rec["stored_filename"] = d.get("filename")
                print(f"[{idx}/{len(files)}] END   {rel} status={rec['status']} chunks={rec['chunk_count']} "
                      f"dur={rec['duration_s']}s cat={rec['error_category']} err={rec['error'][:120]}", flush=True)
            except Exception as exc:  # noqa: BLE001
                rec["finished_at"] = datetime.now().isoformat(timespec="seconds")
                rec["duration_s"] = round(time.time() - t0, 2)
                rec["error"] = f"{type(exc).__name__}: {exc}"
                rec["error_category"] = "request_or_timeout"
                if rec.get("status") not in ("ready", "failed"):
                    rec["status"] = "request_failed"
                print(f"[{idx}/{len(files)}] ERR   {rel} {rec['error'][:200]}", flush=True)
            state[rel] = rec
            state["_meta"]["last_updated_at"] = datetime.now().isoformat(timespec="seconds")
            atomic_write(state_path, state)
            append_log({"ts": datetime.now().isoformat(timespec="seconds"), **rec})

    # 汇总
    rows = [v for k, v in state.items() if k != "_meta"]
    summary = {"total_tracked": len(rows), "by_status": {}, "by_error_category": {}, "total_chunks": 0}
    for r in rows:
        summary["by_status"][r.get("status")] = summary["by_status"].get(r.get("status"), 0) + 1
        if r.get("error_category"):
            summary["by_error_category"][r["error_category"]] = summary["by_error_category"].get(r["error_category"], 0) + 1
        summary["total_chunks"] += int(r.get("chunk_count") or 0)
    print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
