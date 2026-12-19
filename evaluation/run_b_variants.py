"""B 档 36 份变体入库 + 相似对象张冠李戴检测。结果写 evaluation/results/b_variants_results.json。"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "evaluation/b_variants"
GT = json.loads((ROOT / "evaluation/b_variants_ground_truth.json").read_text(encoding="utf-8"))
API = "http://127.0.0.1:8000/api"
RESULT = ROOT / "evaluation/results/b_variants_results.json"


def wait_all(names: set[str], timeout: int = 600) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        docs = httpx.get(f"{API}/documents", timeout=30).json()["documents"]
        mine = [d for d in docs if d["filename"] in names]
        if len(mine) == len(names) and all(d["status"] in ("ready", "failed") for d in mine):
            return {"docs": mine, "secs": round(time.time() - t0, 1)}
        time.sleep(4)
    docs = httpx.get(f"{API}/documents", timeout=30).json()["documents"]
    return {"docs": [d for d in docs if d["filename"] in names], "secs": round(time.time() - t0, 1), "timeout": True}


def main() -> None:
    # 记录入库前状态
    before = httpx.get(f"{API}/documents", timeout=30).json()["documents"]
    existing = {d["filename"]: d for d in before}
    names = {g["file"] for g in GT}
    to_upload = [g for g in GT if g["file"] not in existing]
    t0 = time.time()
    upload_errors = []
    for g in to_upload:
        fp = OUT_DIR / g["file"]
        with fp.open("rb") as fh:
            r = httpx.post(f"{API}/documents/upload", files={"files": (g["file"], fh)}, data={"year": str(g["year"])}, timeout=120)
            if r.status_code != 200 or r.json().get("documents", [{}])[0].get("error"):
                upload_errors.append({"file": g["file"], "resp": r.text[:200]})
    print("uploaded request count:", len(to_upload), "errors:", len(upload_errors), "elapsed:", round(time.time() - t0, 1))
    wait = wait_all(names)
    docs = wait["docs"]
    from collections import Counter
    status = Counter(d["status"] for d in docs)
    print("ingest status:", dict(status), "wait_secs:", wait["secs"], "timeout:", wait.get("timeout"))
    failed = [{"file": d["filename"], "error": d["error"]} for d in docs if d["status"] == "failed"]
    # 切片类型统计
    total_chunks = sum(d["chunk_count"] for d in docs)
    types = Counter()
    for d in docs:
        for k, v in (d.get("meta") or {}).get("chunk_types", {}).items():
            types[k] += v

    by_id = {g["id"]: g for g in GT}
    # 构造问题：按格式挑选覆盖文本/表格/OCR/跨年口径
    q_specs = []
    dt24 = [g for g in GT if g["format"] == "docx_table" and g["year"] == 2024]
    dt25 = [g for g in GT if g["format"] == "docx_table" and g["year"] == 2025]
    for g in dt24[:6]:
        q_specs.append({"g": g, "type": "表格/文本-2024月租", "field": "fee_5g",
                        "q": f"{g['school']}2024年校园卡5G套餐月租多少元？", "expect": g["fields"]["fee_5g"], "source": "docx_table"})
    for g in dt25[:2]:
        q_specs.append({"g": g, "type": "同校跨年口径-2025月租", "field": "fee_5g",
                        "q": f"{g['school']}2025年校园卡5G套餐月租多少元？", "expect": g["fields"]["fee_5g"], "source": "docx_table"})
    for g in GT:
        if g["format"] == "pdf_scan":
            q_specs.append({"g": g, "type": "扫描PDF-OCR礼包流量", "field": "gift_gb",
                            "q": f"{g['school']}{g['year']}年新生礼包首月加赠多少流量？", "expect": g["fields"]["gift_gb"], "source": "pdf_scan"})
        if g["format"] == "image_poster":
            q_specs.append({"g": g, "type": "独立海报-OCR月租", "field": "fee_5gplus",
                            "q": f"{g['school']}{g['year']}年校园卡5G+套餐月租多少元？", "expect": g["fields"]["fee_5gplus"], "source": "image_poster"})
    dp = [g for g in GT if g["format"] == "docx_poster"]
    for g in dp[:2]:
        q_specs.append({"g": g, "type": "DOCX内嵌海报-OCR有效期", "field": "gift_days",
                        "q": f"{g['school']}{g['year']}年新生礼包有效期是多少天？", "expect": g["fields"]["gift_days"], "source": "docx_poster"})
    pt = [g for g in GT if g["format"] == "pdf_text"][:4]
    for g in pt:
        q_specs.append({"g": g, "type": "文本PDF-合约期", "field": "contract",
                        "q": f"{g['school']}{g['year']}年校园卡合约期多久？", "expect": g["fields"]["contract"], "source": "pdf_text"})

    results = []
    for i, sp in enumerate(q_specs, start=1):
        g = sp["g"]
        try:
            r = httpx.post(f"{API}/chat/ask", json={"question": sp["q"]}, timeout=180).json()
        except Exception as exc:  # noqa: BLE001
            r = {"answer": "", "refused": True, "refusal_reason": f"异常:{exc}", "citations": [], "evidence": []}
        ans = r.get("answer") or ""
        other_val = g["fields"]["fee_5g"] if sp["field"] == "fee_5g" and g["year"] == 2025 else ""
        # 同校另一年份的同字段值（用于识别张冠李戴）
        sibling = next((x for x in GT if x["school"] == g["school"] and x["year"] != g["year"]), None)
        other_year_val = sibling["fields"][sp["field"]] if sibling else ""
        contains = sp["expect"] in ans
        wrong_year = bool(other_year_val and other_year_val != sp["expect"] and other_year_val in ans)
        # 回答里是否混入另一所学校的名字
        other_school = next((s[0] for s in [(x["school"],) for x in GT] if s[0] != g["school"] and s[0] in ans), "")
        cited_docs = [c.get("doc_name", "") for c in (r.get("citations") or [])]
        right_doc = any(g["school"] in d and (str(g["year"]) in d) for d in cited_docs)
        passed = (not r.get("refused")) and contains and (not wrong_year) and not other_school
        row = {"n": i, "type": sp["type"], "source_format": sp["source"], "question": sp["q"], "school": g["school"], "year": g["year"],
               "field": sp["field"], "expected": sp["expect"], "other_year_value": other_year_val,
               "answer": ans, "refused": r.get("refused"), "refusal_reason": r.get("refusal_reason"),
               "contains_expected": contains, "wrong_year_value_in_answer": wrong_year, "other_school_in_answer": other_school,
               "citations_docs": cited_docs, "cited_right_doc": right_doc, "citations": r.get("citations"),
               "claims": r.get("claims"), "latency_ms": r.get("latency_ms"), "passed": passed,
               "evidence_top": [{"doc": e.get("doc_name"), "type": e.get("type"), "scores": e.get("scores"), "text": (e.get("text") or "")[:200]} for e in (r.get("evidence") or [])[:3]]}
        results.append(row)
        print(f"[{i}/{len(q_specs)}] {sp['type']} | {sp['q']} -> exp {sp['expect']} | {'PASS' if passed else 'FAIL'} | A={ans[:48]}")

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "variants_total": len(GT), "variants_ingested": len(docs), "ingest_status": dict(status),
        "ingest_wait_secs": wait["secs"], "ingest_upload_errors": upload_errors, "failed_docs": failed,
        "total_chunks": total_chunks, "chunk_types": dict(types),
        "questions_total": len(results), "questions_passed": sum(1 for r in results if r["passed"]),
        "by_type": {},
    }
    for r in results:
        k = r["type"]
        summary["by_type"].setdefault(k, {"total": 0, "passed": 0})
        summary["by_type"][k]["total"] += 1
        summary["by_type"][k]["passed"] += int(r["passed"])
    RESULT.write_text(json.dumps({"summary": summary, "docs": [{k: d[k] for k in ("id", "filename", "status", "chunk_count", "year", "error")} for d in docs], "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SUMMARY", json.dumps(summary, ensure_ascii=False)[:800])


if __name__ == "__main__":
    main()
