"""汇总大库压测入库阶段的统计数据，落盘 evaluation/results/bigkb_stress_summary.json。

输入（均已落盘）：
  - evaluation/results/bigkb_stress_corpus_manifest.json
  - evaluation/results/bigkb_stress_ingest_state.json
  - evaluation/results/bigkb_stress_resource_summary.json（monitor 停止后生成，可选）
  - deploy/data_bigkb_test/app.db（测试实例 SQLite）
  - FastGPT 测试数据集集合清单（实时查询）
用法：
  backend/.venv/Scripts/python.exe evaluation/bigkb_summarize.py
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"
TEST_DATA = ROOT / "deploy" / "data_bigkb_test"
TEST_DATASET = "6b269f833b8e8e284cdd08f3"
FASTGPT_BASE = "http://localhost:3000"
ENDNOTE_DIR_MARK = "EndNoteTemplates"


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (ROOT / "deploy" / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def dir_size_mib(p: Path) -> float:
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
    return round(total / (1024 * 1024), 2)


def fastgpt_dataset_snapshot(dataset_id: str) -> dict:
    env = load_env()
    headers = {"Authorization": f"Bearer {env.get('RAG_API_KEY', '')}"}
    r = httpx.post(f"{FASTGPT_BASE}/api/core/dataset/list", headers=headers,
                   json={"offset": 0, "pageSize": 100}, timeout=60)
    datasets = r.json().get("data") or []
    target = next((d for d in datasets if d.get("_id") == dataset_id), None)
    collections = []
    off = 0
    while True:
        r2 = httpx.post(f"{FASTGPT_BASE}/api/core/dataset/collection/listV2", headers=headers,
                        json={"datasetId": dataset_id, "offset": off, "pageSize": 200}, timeout=60)
        data2 = r2.json().get("data") or {}
        lst = data2.get("list") or []
        collections.extend(lst)
        if len(lst) < 200:
            break
        off += len(lst)
    out_cols = []
    for c in collections:
        cid = c.get("_id") or c.get("id")
        detail = httpx.get(f"{FASTGPT_BASE}/api/core/dataset/collection/detail", headers=headers,
                           params={"id": cid}, timeout=60).json().get("data") or {}
        out_cols.append({"collection_id": cid, "name": c.get("name"),
                         "indexAmount": detail.get("indexAmount"), "errorCount": detail.get("errorCount")})
    return {
        "dataset_id": dataset_id,
        "dataset_found": target is not None,
        "dataset_name": target.get("name") if target else None,
        "all_datasets": [{"dataset_id": d.get("_id"), "name": d.get("name")} for d in datasets],
        "collection_total": len(out_cols),
        "index_amount_sum": sum(int(c.get("indexAmount") or 0) for c in out_cols),
        "error_count_sum": sum(int(c.get("errorCount") or 0) for c in out_cols),
        "collections": sorted(out_cols, key=lambda x: x["collection_id"]),
    }


def main() -> None:
    manifest = json.loads((RES / "bigkb_stress_corpus_manifest.json").read_text(encoding="utf-8"))
    state = json.loads((RES / "bigkb_stress_ingest_state.json").read_text(encoding="utf-8"))
    rows = [v for k, v in state.items() if k != "_meta"]
    meta = state.get("_meta") or {}

    by_ext_manifest = Counter(f["ext"] for f in manifest["files"])
    ingestable = [f for f in manifest["files"] if f["ext"] in (".pdf", ".doc")]
    expected = {f["rel_path"] for f in ingestable}
    tracked_paths = {r["rel_path"] for r in rows}

    # ---- 入库状态统计（以 state 为准） ----
    status_cnt = Counter(r.get("status") for r in rows)
    err_cnt = Counter(r.get("error_category") for r in rows if r.get("error_category"))
    ready_rows = [r for r in rows if r.get("status") == "ready"]
    failed_rows = [r for r in rows if r.get("status") == "failed"]
    pending_rows = [r for r in rows if r.get("status") not in ("ready", "failed")]
    durations = [float(r.get("duration_s") or 0) for r in rows if r.get("duration_s")]
    starts = [r.get("started_at") for r in rows if r.get("started_at")]
    finishes = [r.get("finished_at") for r in rows if r.get("finished_at")]
    wall_seconds = 0.0
    if starts and finishes:
        try:
            t0 = datetime.fromisoformat(min(starts))
            t1 = datetime.fromisoformat(max(finishes))
            wall_seconds = round((t1 - t0).total_seconds(), 1)
        except Exception:  # noqa: BLE001
            pass

    # ---- SQLite 事实 ----
    con = sqlite3.connect(f"file:{TEST_DATA / 'app.db'}?mode=ro", uri=True)
    db_docs = con.execute("select count(*) from documents").fetchone()[0]
    db_docs_by_status = dict(con.execute("select status, count(*) from documents group by status").fetchall())
    db_chunks_all = con.execute("select count(*) from chunks").fetchone()[0]
    db_chunks_ready = con.execute(
        "select count(*) from chunks c join documents d on d.id=c.doc_id where d.status='ready'").fetchone()[0]
    db_chunks_failed_docs = con.execute(
        "select count(*) from chunks c join documents d on d.id=c.doc_id where d.status='failed'").fetchone()[0]
    db_map_all = con.execute("select count(*) from fastgpt_map").fetchone()[0]
    db_map_failed_docs = con.execute(
        "select count(*) from fastgpt_map m join documents d on d.id=m.doc_id where d.status='failed'").fetchone()[0]
    integrity = con.execute("pragma integrity_check").fetchone()[0]
    con.close()

    # ---- 按扩展名统计 ----
    def ext_stats(ext: str) -> dict:
        subset = [r for r in rows if r.get("ext") == ext]
        st = Counter(r.get("status") for r in subset)
        ec = Counter(r.get("error_category") for r in subset if r.get("error_category"))
        return {
            "total_in_corpus": by_ext_manifest.get(ext, 0),
            "tracked": len(subset),
            "ready": st.get("ready", 0),
            "failed": st.get("failed", 0),
            "pending": len(subset) - st.get("ready", 0) - st.get("failed", 0),
            "by_error_category": dict(ec),
            "chunks_ready": sum(int(r.get("chunk_count") or 0) for r in subset if r.get("status") == "ready"),
        }

    # .doc 细分：EndNoteTemplates 目录下的期刊样式模板 vs 内容型 .doc
    doc_rows = [r for r in rows if r.get("ext") == ".doc"]
    doc_endnote = [r for r in doc_rows if ENDNOTE_DIR_MARK in r["rel_path"]]
    doc_content = [r for r in doc_rows if ENDNOTE_DIR_MARK not in r["rel_path"]]

    def doc_group(rs: list[dict]) -> dict:
        st = Counter(r.get("status") for r in rs)
        ec = Counter(r.get("error_category") for r in rs if r.get("error_category"))
        return {"total": len(rs), "ready": st.get("ready", 0), "failed": st.get("failed", 0),
                "pending": len(rs) - st.get("ready", 0) - st.get("failed", 0),
                "by_error_category": dict(ec),
                "conversion_failed": ec.get("conversion_failed", 0)}

    def conversion_rate(rs: list[dict]) -> dict:
        """.doc 转换成功率口径：转换失败数从已尝试（终态）文档中单列；
        成功率 = (终态数 - conversion_failed) / 终态数（其余失败如 FastGPT 同步失败说明转换本身成功）。"""
        done = [r for r in rs if r.get("status") in ("ready", "failed")]
        conv_fail = [r for r in done if r.get("error_category") == "conversion_failed"]
        ok = len(done) - len(conv_fail)
        return {"attempted_terminal": len(done), "conversion_ok": ok, "conversion_failed": len(conv_fail),
                "conversion_success_rate": round(ok / len(done), 4) if done else None}

    failed_list = [{
        "rel_path": r["rel_path"], "ext": r.get("ext"), "doc_id": r.get("doc_id"),
        "error_category": r.get("error_category"), "error": r.get("error"),
        "chunk_count": r.get("chunk_count"), "duration_s": r.get("duration_s"),
        "fastgpt_collection_id": r.get("fastgpt_collection_id"),
        "fastgpt_index_info": r.get("fastgpt_index_info"),
    } for r in sorted(failed_rows, key=lambda x: x["rel_path"])]

    res_summary = RES / "bigkb_stress_resource_summary.json"
    resource = json.loads(res_summary.read_text(encoding="utf-8")) if res_summary.exists() else None

    try:
        fg = fastgpt_dataset_snapshot(TEST_DATASET)
    except Exception as exc:  # noqa: BLE001
        fg = {"error": str(exc)}

    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "test_instance": {"base": "http://127.0.0.1:8011", "data_dir": str(TEST_DATA),
                          "fastgpt_dataset_id": TEST_DATASET, "rag_hybrid_gc": "false"},
        "corpus": {
            "root": meta.get("corpus_root"),
            "total_files": len(manifest["files"]),
            "ext_counts": dict(by_ext_manifest),
            "excluded_from_ingest": {"note": "按任务要求排除 .dot 模板/.exe/.zip/视频包；.ppt 系统不支持单列不计入可入库；.png 为图片",
                                     "counts": {k: v for k, v in by_ext_manifest.items() if k not in (".pdf", ".doc")}},
            "ingestable_total": len(ingestable),
            "ingestable_by_ext": {"pdf": by_ext_manifest.get(".pdf", 0), ".doc": by_ext_manifest.get(".doc", 0)},
        },
        "ingest": {
            "tracked_in_state": len(rows),
            "expected_ingestable": len(expected),
            "missing_from_state": sorted(expected - tracked_paths),
            "status_counts": dict(status_cnt),
            "error_category_counts": dict(err_cnt),
            "success_rate_of_ingestable": round(len(ready_rows) / len(ingestable), 4) if ingestable else None,
            "success_rate_of_attempted_terminal": round(
                len(ready_rows) / max(1, len(ready_rows) + len(failed_rows)), 4),
            "sum_file_duration_s": round(sum(durations), 1),
            "wall_clock_first_start_to_last_finish_s": wall_seconds,
            "chunks_ready_docs": sum(int(r.get("chunk_count") or 0) for r in ready_rows),
            "chunks_all_tracked": sum(int(r.get("chunk_count") or 0) for r in rows),
            "by_ext": {".pdf": ext_stats(".pdf"), ".doc": ext_stats(".doc")},
            "doc_conversion": {
                "all_doc": conversion_rate(doc_rows),
                "content_doc_excluding_EndNoteTemplates": conversion_rate(doc_content),
                "content_doc_detail": doc_group(doc_content),
                "endnote_template_doc": conversion_rate(doc_endnote),
                "endnote_template_detail": doc_group(doc_endnote),
            },
        },
        "sqlite_truth": {
            "documents_total": db_docs, "documents_by_status": db_docs_by_status,
            "chunks_total": db_chunks_all, "chunks_of_ready_docs": db_chunks_ready,
            "chunks_of_failed_docs_residue": db_chunks_failed_docs,
            "fastgpt_map_total": db_map_all, "fastgpt_map_of_failed_docs_residue": db_map_failed_docs,
            "integrity_check": integrity,
            "note": "documents_total 可能大于 state tracked：首轮被中断的入库进程遗留了未跟踪的文档（含重复上传）",
        },
        "disk": {"data_dir_mib": dir_size_mib(TEST_DATA),
                 "sqlite_db_mib": round((TEST_DATA / "app.db").stat().st_size / (1024 * 1024), 2),
                 "uploads_mib": dir_size_mib(TEST_DATA / "uploads"),
                 "images_mib": dir_size_mib(TEST_DATA / "images") if (TEST_DATA / "images").exists() else 0.0},
        "resource_peak": resource,
        "fastgpt_test_dataset": {k: v for k, v in fg.items() if k != "collections"} if isinstance(fg, dict) else fg,
        "failed_list": failed_list,
    }
    out_path = RES / "bigkb_stress_summary.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("ingest", "sqlite_truth", "disk")}, ensure_ascii=False, indent=1)[:6000])
    print("saved", out_path)


if __name__ == "__main__":
    main()
