"""40 题回归结果整理：提取每题原始回答/引用/关键事实命中情况，输出便于人工逐题判定的表格。

用法：python evaluation/score_40_questions.py <run.json> <out_dir>
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLD = ROOT / "evaluation" / "results" / "bigkb_stress_questions_gold.json"


def main() -> None:
    run_path = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    run = json.loads(run_path.read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in run.get("results", [])}
    rows = []
    for q in gold["questions"]:
        qid = q["id"]
        rec = by_id.get(qid, {})
        resp = rec.get("raw_response") or {}
        ans = resp.get("answer") or ""
        cites = resp.get("citations") or []
        cite_docs = [c.get("doc_name") for c in cites]
        cite_pages = [c.get("page") for c in cites]
        src_docs = [s["filename"] for s in q.get("sources", [])]
        # 关键事实字面命中（仅辅助，不代替人工判定）
        facts = q.get("key_facts") or []
        fact_hits = {f: (str(f) in ans or str(f).replace(" ", "") in ans.replace(" ", "")) for f in facts}
        cite_match = any(any(sd and cd and (sd in cd or cd in sd) for cd in cite_docs) for sd in src_docs) if src_docs else None
        rows.append({
            "id": qid, "type": q["type"], "question": q["question"],
            "expected_answer": q["expected_answer"],
            "answer": ans,
            "refused": resp.get("refused"), "insufficient": resp.get("insufficient"),
            "refusal_category": resp.get("refusal_category"),
            "evidence_status": resp.get("evidence_status"),
            "citations": json.dumps([{"doc": c.get("doc_name"), "page": c.get("page"), "type": c.get("type")}
                                     for c in cites], ensure_ascii=False),
            "citation_docs": " || ".join(str(x) for x in cite_docs),
            "citation_pages": ",".join(str(x) for x in cite_pages),
            "expected_sources": " || ".join(src_docs),
            "citation_source_match": cite_match,
            "key_facts": " | ".join(facts),
            "key_fact_hits": json.dumps(fact_hits, ensure_ascii=False),
            "latency_ms": resp.get("latency_ms"),
            "request_id": resp.get("request_id"),
            "retrieval_mode": resp.get("retrieval_mode"),
            "error": rec.get("error") or "",
        })
    with (out_dir / "review_table.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    (out_dir / "review_table.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(f"== {r['id']} [{r['type']}] refused={r['refused']} status={r['evidence_status']} lat={r['latency_ms']}")
        print("   Q:", r["question"][:90])
        print("   EXP:", r["expected_answer"][:130])
        print("   ANS:", (r["answer"] or "")[:220].replace("\n", " "))
        print("   CITE:", r["citation_docs"][:110], "p", r["citation_pages"], "| match_src", r["citation_source_match"],
              "| facts", r["key_fact_hits"][:160])
    print("saved", out_dir / "review_table.csv")


if __name__ == "__main__":
    main()
