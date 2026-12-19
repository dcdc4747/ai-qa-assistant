"""P0-4 部分回答验证：对 3 个多子问题用例调用真实 8080 服务并落盘原始响应。

用法：python evaluation/run_partial_tests.py
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

BASE = "http://localhost:8080"
OUT = Path(__file__).resolve().parent / "results" / "partial_answer_tests.json"

QUESTIONS = [
    "5G+套餐的月租是多少？另外它的合约期是多久？",
    "介绍一下5G+套餐的月租和是否支持国际漫游",
    "5G+套餐月租多少钱、合约期多久、是否支持国际漫游？",
]


def ask(question: str) -> dict:
    body = json.dumps({"question": question}, ensure_ascii=False).encode("utf-8")
    req = Request(BASE + "/api/chat/ask", data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    results = []
    for i, q in enumerate(QUESTIONS, start=1):
        t0 = time.perf_counter()
        try:
            res = ask(q)
            err = ""
        except Exception as exc:  # noqa: BLE001
            res, err = {}, str(exc)[:300]
        results.append({
            "id": f"P{i}", "question": q, "error": err,
            "refused": res.get("refused"), "partial": res.get("partial"),
            "evidence_status": res.get("evidence_status"),
            "refusal_category": res.get("refusal_category"),
            "refusal_reason": res.get("refusal_reason"),
            "answer": res.get("answer"),
            "missing_facts": res.get("missing_facts"),
            "claims": res.get("claims"),
            "citation_ids": [c.get("evidence_id") for c in (res.get("citations") or [])],
            "validation": res.get("validation"),
            "attempts": res.get("attempts"),
            "latency_ms": res.get("latency_ms"),
            "request_id": res.get("request_id"),
            "session_id": res.get("session_id"),
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "raw": res,
        })
        print(f"[{i}/3] {q} -> refused={res.get('refused')} partial={res.get('partial')} "
              f"status={res.get('evidence_status')} missing={res.get('missing_facts')} "
              f"cat={res.get('refusal_category')} ms={res.get('latency_ms')} err={err}")
        print("    answer:", (res.get("answer") or "")[:160].replace("\n", " "))
    OUT.write_text(json.dumps({
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "base": BASE, "display_mode": "demo", "results": results,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", OUT)


if __name__ == "__main__":
    main()
