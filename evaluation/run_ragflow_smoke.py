"""RAGFlow 限时冒烟：真实文档已由 RAGFlow 原生解析入库，取 12 题做检索 + 同一套严格问答校验。

口径：RAGFlow /api/v1/retrieval（keyword=true 混合检索，similarity_threshold=0.1，knn_top_k=5）
→ 命中片段映射为证据（type=ragflow_<doc_type_kwd>）→ 同一 QAEngine（同一模型、同一套引用/数字/拒答校验）。
RAGFlow 解析使用其原生 general 解析器（DeepDoc/Naive），未做任何定制。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.services.qa import QAEngine  # noqa: E402

RF_BASE = "http://127.0.0.1:9380/api/v1"
TOKEN = (ROOT / "evaluation/results/.rf_token.txt").read_text(encoding="utf-8").strip()
DATASET = "51b2230e42f34602b0ea0ceb3d75480e"
PICK = ["real_01", "real_02", "real_03", "real_05", "real_07", "real_08", "real_09", "real_11", "real_12", "real_13", "real_14", "real_15"]

cases = {c["id"]: c for c in json.loads((ROOT / "evaluation/real_doc_test_cases.json").read_text(encoding="utf-8"))}
OUT = ROOT / "evaluation/results/ragflow_smoke.json"


def docker_stats() -> dict:
    try:
        out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}"],
                             capture_output=True, text=True, timeout=40, encoding="utf-8", errors="replace").stdout
    except Exception as exc:
        return {"error": str(exc)}
    total = 0.0
    rf = 0.0
    cpu = 0.0
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3:
            continue
        name, mem, c = parts
        m = re.match(r"([\d.]+)\s*(\w+)", mem.strip())
        if not m:
            continue
        v, u = float(m.group(1)), m.group(2)
        mb = v if u.endswith("MiB") else v * 1024 if u.endswith("GiB") else v / 1024
        try:
            cv = float(c.replace("%", "").strip())
        except ValueError:
            cv = 0.0
        total += mb
        cpu += cv
        if name.startswith("docker-ragflow") or name in ("docker-es01-1", "docker-mysql-1", "docker-minio-1", "docker-kvrocks-1", "docker-nats-1"):
            rf += mb
    return {"ragflow_stack_mem_mib": round(rf, 1), "all_mem_mib": round(total, 1), "cpu_pct_sum": round(cpu, 2)}


def retrieve(question: str) -> tuple[list[dict], float, dict]:
    body = {"question": question, "dataset_ids": [DATASET], "knn_top_k": 5, "similarity_threshold": 0.1,
            "keyword": True, "highlight": False}
    t0 = time.perf_counter()
    r = httpx.post(f"{RF_BASE}/retrieval", headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
                   json=body, timeout=90)
    ms = (time.perf_counter() - t0) * 1000
    if r.status_code != 200:
        return [], ms, {"http": r.status_code, "text": r.text[:200]}
    data = r.json().get("data") or {}
    chunks = data.get("chunks") or []
    ev = []
    for i, c in enumerate(chunks[:5], start=1):
        ev.append({
            "evidence_id": f"R{i}", "chunk_id": c.get("id", ""), "doc_id": c.get("dataset_id", DATASET),
            "doc_name": c.get("document_keyword") or "示例院校培训材料.docx",
            "page": 0, "section": c.get("doc_type_kwd", ""), "type": f"ragflow_{c.get('doc_type_kwd', 'text')}",
            "year": "2024", "version": "", "access_level": "team", "ocr_conf": None, "old_confidence": False,
            "question": "", "text": c.get("content") or "",
            "scores": {"similarity": round(float(c.get("similarity", 0)), 4),
                       "term": round(float(c.get("term_similarity", 0)), 4),
                       "vector": round(float(c.get("vector_similarity", 0)), 4)},
        })
    return ev, ms, {"total": data.get("total"), "doc_types": [c.get("doc_type_kwd") for c in chunks[:5]]}


def main() -> None:
    engine = QAEngine()
    idle = docker_stats()
    print("idle:", idle)
    results = []
    samples = []
    for idx, cid in enumerate(PICK, start=1):
        c = cases[cid]
        q = c["question"]
        ev, search_ms, meta = retrieve(q)
        st = docker_stats()
        samples.append({"q": q, **st})
        if ev:
            t0 = time.perf_counter()
            res = engine.ask(q, evidence_override=ev, mode_label="ragflow_hybrid")
            wall = int((time.perf_counter() - t0) * 1000)
        else:
            res = {"answer": "", "refused": True, "refusal_reason": f"RAGFlow 无检索结果: {meta}", "refusal_code": "no_evidence",
                   "citations": [], "claims": [], "evidence": [], "latency_ms": 0}
            wall = 0
        # 自动判定（同 evaluation._auto_judge 规则）
        if c.get("expect_refusal"):
            ok = bool(res.get("refused"))
            note = "按预期拒答" if ok else "应拒答但作答"
        elif res.get("refused"):
            ok, note = False, "应回答但拒答：" + str(res.get("refusal_reason", ""))[:60]
        else:
            from app.services.validators import normalize_text
            miss = [f for f in c.get("key_facts", []) if normalize_text(f) not in normalize_text(res.get("answer", ""))]
            ok = (not miss) and bool(res.get("citations"))
            note = "通过" if ok else ("缺少关键事实：" + "、".join(miss) if miss else "无引用")
        row = {"id": cid, "category": c["category"], "question": q, "expect_refusal": bool(c.get("expect_refusal")),
               "key_facts": c.get("key_facts", []), "auto_pass": ok, "auto_note": note,
               "ragflow_search_ms": round(search_ms, 1), "search_meta": meta,
               "answer": res.get("answer"), "refused": res.get("refused"), "refusal_reason": res.get("refusal_reason"),
               "refusal_code": res.get("refusal_code"), "claims": res.get("claims"), "citations": res.get("citations"),
               "qa_ms": res.get("latency_ms"), "wall_ms": wall, "attempts": res.get("attempts"),
               "warnings": res.get("warnings"),
               "evidence_top": [{"evidence_id": e["evidence_id"], "type": e["type"], "section": e.get("section"),
                                 "scores": e["scores"], "text": e["text"][:300]} for e in ev]}
        results.append(row)
        print(f"[{idx}/{len(PICK)}] {c['category']} | {q[:24]} | ok={ok} refused={res.get('refused')} search={search_ms:.0f}ms | A={str(res.get('answer'))[:50]}")
        OUT.write_text(json.dumps({
            "meta": {"generated_at": datetime.now().isoformat(timespec="seconds"),
                     "ragflow_version": "v1.1.0", "dataset_id": DATASET, "document_chunk_count": 16,
                     "parser": "general（RAGFlow 原生默认），embedding=BAAI/bge-m3，rerank=BAAI/bge-reranker-v2-m3（租户默认）",
                     "retrieval": "POST /api/v1/retrieval, knn_top_k=5, similarity_threshold=0.1, keyword=true",
                     "qa": "同一 QAEngine：gpt-6-sol + 同一套引用/数字/拒答校验"},
            "docker_stats_idle": idle,
            "docker_stats_during": samples,
            "docker_stats_summary": {"ragflow_stack_mem_mib_max": max([x["ragflow_stack_mem_mib"] for x in samples] + [idle.get("ragflow_stack_mem_mib", 0)]),
                                     "cpu_pct_sum_max": max([x["cpu_pct_sum"] for x in samples] + [idle.get("cpu_pct_sum", 0)])},
            "passed": sum(1 for r in results if r["auto_pass"]), "total": len(results),
            "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", OUT)


if __name__ == "__main__":
    main()
