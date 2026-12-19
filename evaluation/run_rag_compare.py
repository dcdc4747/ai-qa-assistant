"""FastGPT 底座检索 vs 自研混合检索：同一批真实文档 15 题逐题对照。

对照口径（统一业务条件）：
- 同一份真实文档《示例院校培训材料.docx》：自研薄层切片入库 vs FastGPT 原生长传入库（chunk 模式，chunkSize=1000）。
- 同一对话模型（gpt-6-sol，temperature=0）与同一套服务端严格校验：FastGPT 只替换「检索到的证据」，
  后续证据清洗、结构化生成、引用/数字校验、拒答、冲突判定与自研路径完全一致。
- 同一 Embedding：BAAI/bge-m3（1024 维），通过 FastGPT 渠道配置接入。
- 差异项（无法统一，如实记录）：自研检索 = BM25(jieba) + bge-m3 + RRF + bge-reranker-v2-m3 重排 TOP5；
  FastGPT 检索 = mixedRecall(embeddingWeight=0.5) 无 rerank，topk=5；FastGPT 原生解析不含 OCR、页码。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.services.qa import QAEngine  # noqa: E402

OUT = ROOT / "evaluation" / "results" / "rag_compare.json"
cases = json.loads((ROOT / "evaluation" / "real_doc_test_cases.json").read_text(encoding="utf-8"))
s = get_settings()
FG_DATASET = "6b256b4d0075966144280c61"
FG_URL = s.rag_url.rstrip("/") + "/api/core/dataset/search"
FG_KEY = s.rag_api_key
OWN_URL = "http://127.0.0.1:8000/api/chat/ask"


def docker_stats() -> dict:
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}"],
            capture_output=True, text=True, timeout=40, encoding="utf-8", errors="replace",
        ).stdout
    except Exception as exc:
        return {"error": str(exc)}
    total_mem = 0.0
    fg_mem = 0.0
    cpu_sum = 0.0
    per = {}
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3:
            continue
        name, mem, cpu = parts
        m = re.match(r"([\d.]+)\s*(\w+)", mem.strip())
        if not m:
            continue
        val, unit = float(m.group(1)), m.group(2)
        mb = val if unit.endswith("MiB") else val * 1024 if unit.endswith("GiB") else val / 1024 if unit.endswith("KiB") else val
        try:
            cpu_v = float(cpu.replace("%", "").strip())
        except ValueError:
            cpu_v = 0.0
        per[name] = {"mem_mib": round(mb, 1), "cpu_pct": cpu_v}
        total_mem += mb
        cpu_sum += cpu_v
        if name.startswith("fastgpt"):
            fg_mem += mb
    return {"total_mem_mib": round(total_mem, 1), "fastgpt_mem_mib": round(fg_mem, 1),
            "cpu_pct_sum": round(cpu_sum, 2), "containers": per}


def fastgpt_search(q: str, topk: int = 5) -> tuple[list[dict], float, dict]:
    body = {
        "scope": {"datasetIds": [FG_DATASET]},
        "query": {"text": q},
        "retrieval": {"mode": "mixedRecall", "embeddingWeight": 0.5},
        "rerank": {"enabled": False},
        "queryExtension": {"enabled": False},
        "result": {"topk": topk},
    }
    t0 = time.perf_counter()
    r = httpx.post(FG_URL, headers={"Authorization": f"Bearer {FG_KEY}", "Content-Type": "application/json"},
                   json=body, timeout=60)
    dt = (time.perf_counter() - t0) * 1000
    if r.status_code != 200:
        return [], dt, {"http_status": r.status_code, "text": r.text[:200]}
    data = r.json().get("data", {})
    raw = data.get("list", []) or []
    ev = []
    for i, it in enumerate(raw, start=1):
        scores = {}
        for sc in it.get("score", []) or []:
            if sc.get("type") in ("embedding", "fullText", "rrf", "rerank"):
                scores[sc["type"]] = round(float(sc.get("value", 0)), 5)
        ev.append({
            "evidence_id": f"F{i}",
            "chunk_id": it.get("id", ""),
            "doc_id": it.get("collectionId", ""),
            "doc_name": "示例院校培训材料.docx（FastGPT底座）",
            "page": 0,
            "section": f"chunkIndex={it.get('chunkIndex')}",
            "type": "fastgpt_chunk",
            "year": "2024",
            "version": "",
            "access_level": "team",
            "ocr_conf": None,
            "old_confidence": False,
            "question": "",
            "text": it.get("q") or it.get("a") or "",
            "scores": scores,
        })
    return ev, dt, {"n": len(raw)}


def main() -> None:
    engine = QAEngine()
    results = []
    stats_samples = []
    print("[docker stats] idle:", json.dumps(docker_stats().get("fastgpt_mem_mib")), "MiB (fastgpt)")
    idle = docker_stats()
    for idx, c in enumerate(cases, start=1):
        q = c["question"]
        print(f"\n[{idx}/{len(cases)}] {c['category']} | {q}")
        # ---------- A: 自研检索 + 薄层严格问答（线上服务） ----------
        t0 = time.perf_counter()
        own = httpx.post(OWN_URL, json={"question": q}, timeout=180).json()
        own_wall = int((time.perf_counter() - t0) * 1000)
        # ---------- B: FastGPT 底座检索 + 同一套严格问答 ----------
        fg_ev, fg_search_ms, fg_meta = fastgpt_search(q)
        st = docker_stats()
        stats_samples.append({"q": q, "fastgpt_mem_mib": st.get("fastgpt_mem_mib"),
                              "docker_total_mem_mib": st.get("total_mem_mib"), "cpu_pct_sum": st.get("cpu_pct_sum")})
        if fg_ev:
            t1 = time.perf_counter()
            try:
                fg = engine.ask(q, evidence_override=fg_ev, mode_label="fastgpt_mixedRecall")
            except Exception as exc:  # noqa: BLE001
                fg = {"answer": "", "refused": True, "refusal_reason": f"执行异常: {exc}", "citations": [],
                      "evidence": fg_ev, "latency_ms": 0, "claims": []}
            fg_wall = int((time.perf_counter() - t1) * 1000)
        else:
            fg = {"answer": "", "refused": True, "refusal_reason": f"FastGPT 检索失败或无结果: {fg_meta}",
                  "citations": [], "evidence": [], "latency_ms": 0, "claims": []}
            fg_wall = 0
        row = {
            "id": c.get("id"), "category": c["category"], "question": q,
            "expect_refusal": bool(c.get("expect_refusal")), "key_facts": c.get("key_facts", []),
            "self": {
                "answer": own.get("answer"), "refused": own.get("refused"),
                "refusal_reason": own.get("refusal_reason"), "refusal_code": own.get("refusal_code"),
                "citations": own.get("citations"), "claims": own.get("claims"),
                "latency_ms": own.get("latency_ms"), "wall_ms": own_wall,
                "retrieval_mode": own.get("retrieval_mode"), "attempts": own.get("attempts"),
                "warnings": own.get("warnings"),
                "evidence_top": [{"evidence_id": e["evidence_id"], "doc": e.get("doc_name"), "type": e.get("type"),
                                  "page": e.get("page"), "scores": e.get("scores"), "text": (e.get("text") or "")[:300]}
                                 for e in (own.get("evidence") or [])],
            },
            "fastgpt": {
                "answer": fg.get("answer"), "refused": fg.get("refused"),
                "refusal_reason": fg.get("refusal_reason"), "refusal_code": fg.get("refusal_code"),
                "citations": fg.get("citations"), "claims": fg.get("claims"),
                "latency_ms": fg.get("latency_ms"), "wall_ms": fg_wall,
                "search_ms": round(fg_search_ms, 1), "retrieval_mode": fg.get("retrieval_mode"),
                "attempts": fg.get("attempts"), "warnings": fg.get("warnings"), "search_meta": fg_meta,
                "evidence_top": [{"evidence_id": e["evidence_id"], "chunk_index": e.get("section"),
                                  "scores": e.get("scores"), "text": (e.get("text") or "")[:300]} for e in fg_ev],
            },
        }
        results.append(row)
        print(f"   自研: refused={own.get('refused')} err={str(own.get('refusal_reason'))[:36]} | A={str(own.get('answer'))[:60]}")
        print(f"   FG  : refused={fg.get('refused')} err={str(fg.get('refusal_reason'))[:36]} | search={fg_search_ms:.0f}ms | A={str(fg.get('answer'))[:60]}")
        OUT.write_text(json.dumps({
            "meta": {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "cases_file": "evaluation/real_doc_test_cases.json",
                "fastgpt_dataset_id": FG_DATASET,
                "fastgpt_collection_mode": "原生 localFile 上传（trainingType=chunk, chunkSize=1000），由 FastGPT 自行解析与切片",
                "self_ingest": "薄层解析：问答对 44 / 表格 3 / OCR 5 / 正文 24，共 76 切片，Top5 重排",
                "fastgpt_search": "混合检索 mixedRecall(embeddingWeight=0.5)、rerank=false、topk=5",
                "common": "同一对话模型 gpt-6-sol，同一套严格校验与拒答规则；FastGPT 仅替换检索证据",
            },
            "docker_stats_idle": idle,
            "docker_stats_during": stats_samples,
            "docker_stats_summary": {
                "fastgpt_mem_mib_max": max([x["fastgpt_mem_mib"] or 0 for x in stats_samples] + [idle.get("fastgpt_mem_mib") or 0]),
                "docker_total_mem_mib_max": max([x["docker_total_mem_mib"] or 0 for x in stats_samples] + [idle.get("total_mem_mib") or 0]),
                "cpu_pct_sum_max": max([x["cpu_pct_sum"] or 0 for x in stats_samples]),
                "samples": len(stats_samples),
            },
            "results": results,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\nDONE ->", OUT)


if __name__ == "__main__":
    main()
