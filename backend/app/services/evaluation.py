"""自测评估：真实调用问答引擎执行测试题，记录回答、引用、耗时与自动判定，支持人工判定。"""
from __future__ import annotations

import csv
import io
import logging
from datetime import datetime

from .. import db
from .qa import QAEngine
from .validators import normalize_text

log = logging.getLogger(__name__)


def _auto_judge(case: dict, result: dict) -> tuple[str, str]:
    if case.get("expect_refusal"):
        if result.get("refused"):
            exp = (case.get("expected_category") or "").strip()
            got = result.get("refusal_category") or ""
            if exp and got and exp != got:
                return "fail", f"拒答分类不符：期望 {exp}，实际 {got}（{result.get('refusal_reason', '')[:40]}）"
            tag = f"[{got or '未分类'}] " if got else ""
            return "pass", f"{tag}按预期拒答（{result.get('refusal_reason', '')[:60]}）"
        return "fail", "应拒答但给出了回答"
    if result.get("refused"):
        return "fail", f"应回答但拒答：{result.get('refusal_reason', '')[:80]}"
    ans_norm = normalize_text(result.get("answer", ""))
    facts = case.get("key_facts") or []
    missing = [f for f in facts if normalize_text(str(f)) not in ans_norm]
    if missing:
        return "fail", "回答缺少关键事实：" + "、".join(missing)
    if not result.get("citations"):
        return "fail", "回答没有可追溯引用"
    return "pass", "回答包含全部关键事实且有引用"


def run_cases(case_ids: list[str] | None = None) -> dict:
    cases = db.list_cases()
    if case_ids:
        wanted = set(case_ids)
        cases = [c for c in cases if c["id"] in wanted]
    if not cases:
        return {"run_group": "", "total": 0, "results": [], "message": "没有可运行的测试题"}
    engine = QAEngine()
    run_group = "run_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    out = []
    for case in cases:
        try:
            res = engine.ask(case["question"])
        except Exception as exc:  # 单题异常不影响其它题，但如实记录失败
            res = {"answer": "", "refused": True, "insufficient": True, "refusal_reason": f"执行异常: {exc}",
                   "refusal_code": "exception", "claims": [], "citations": [], "conflicts": [], "evidence": [],
                   "latency_ms": 0, "retrieval_mode": "none", "warnings": [str(exc)], "attempts": 0}
        auto_verdict, auto_note = _auto_judge(case, res)
        rid = db.new_id("res_")
        row = {
            "id": rid, "case_id": case["id"], "run_group": run_group, "question": case["question"],
            "answer": res.get("answer", ""), "refused": res.get("refused", False),
            "insufficient": res.get("insufficient", False),
            "refusal_reason": res.get("refusal_reason", ""),
            "refusal_category": res.get("refusal_category", ""),
            "claims": res.get("claims", []), "citations": res.get("citations", []),
            "evidence": res.get("evidence", []), "conflicts": res.get("conflicts", []),
            "latency_ms": res.get("latency_ms", 0), "auto_verdict": auto_verdict,
            "auto_note": auto_note, "manual_verdict": "pending",
        }
        db.insert_result(row)
        out.append({**row, "case_category": case.get("category", ""), "expected_refusal": bool(case.get("expect_refusal"))})
    return {"run_group": run_group, "total": len(out), "results": out}


def stats(run_group: str | None = None) -> dict:
    results = db.list_results(run_group)
    n = len(results)
    auto_pass = sum(1 for r in results if r["auto_verdict"] == "pass")
    manual_pass = sum(1 for r in results if r["manual_verdict"] == "pass")
    manual_fail = sum(1 for r in results if r["manual_verdict"] == "fail")
    pending = sum(1 for r in results if r["manual_verdict"] == "pending")
    refused = sum(1 for r in results if r["refused"])
    avg_latency = int(sum(r["latency_ms"] for r in results) / n) if n else 0
    return {"total": n, "auto_pass": auto_pass, "auto_fail": n - auto_pass,
            "manual_pass": manual_pass, "manual_fail": manual_fail, "manual_pending": pending,
            "refused": refused, "avg_latency_ms": avg_latency,
            "latest_run_group": results[0]["run_group"] if results else ""}


def export_csv(run_group: str | None = None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["run_group", "case_id", "question", "answer", "refused", "refusal_reason",
                "auto_verdict", "auto_note", "manual_verdict", "latency_ms", "created_at"])
    for r in db.list_results(run_group):
        w.writerow([r["run_group"], r["case_id"], r["question"], r["answer"], r["refused"],
                    r["refusal_reason"], r["auto_verdict"], r["auto_note"], r["manual_verdict"],
                    r["latency_ms"], r["created_at"]])
    return "\ufeff" + buf.getvalue()
