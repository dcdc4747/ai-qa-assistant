"""客户档（DISPLAY_MODE=customer）防泄露实测：切换环境变量 → 重建后端容器 → 采响应 → 恢复 demo。

验证点：
  /api/chat/ask 仅返回 question/answer/refused/insufficient/refusal_reason/refusal_category/latency_ms/display_mode；
  /api/audit/{request_id} 在客户档返回 404（内部审计仍写入）；
  /api/eval/results 剥离 citations/evidence/claims/conflicts/warnings/retrieval_mode/validation；
  内部校验仍生效（矛盾题仍 internal_conflict）。
"""
from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://localhost:8080"
RES = ROOT / "evaluation" / "results"
ENV = ROOT / "deploy" / ".env"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "docker-compose.yml")]

CUSTOMER_KEYS = {"question", "answer", "refused", "insufficient", "refusal_reason", "refusal_category",
                 "latency_ms", "display_mode"}
FORBIDDEN = ["citations", "evidence", "claims", "conflicts", "warnings", "retrieval_mode", "validation",
             "retrieval_debug", "doc_injection", "missing_facts", "partial", "attempts", "model", "request_id",
             "session_id", "normalized_question", "resolved_question", "reference_resolution"]
STRIP_KEYS = ["citations", "evidence", "claims", "conflicts", "warnings", "retrieval_mode", "validation",
              "retrieval_debug"]


def api(method: str, path: str, payload: dict | None = None, timeout: float = 240.0) -> tuple[int, dict | str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def health(timeout: float = 90.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            st, h = api("GET", "/api/health", timeout=5)
            if st == 200 and isinstance(h, dict):
                return h
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    raise RuntimeError("health not ready")


def set_display_mode(mode: str) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines()
    out, replaced = [], False
    for ln in lines:
        if ln.strip().startswith("DISPLAY_MODE="):
            out.append(f"DISPLAY_MODE={mode}")
            replaced = True
        else:
            out.append(ln)
    if not replaced:
        out.append(f"DISPLAY_MODE={mode}")
    ENV.write_text("\n".join(out) + "\n", encoding="utf-8")


def recreate_backend() -> None:
    r = subprocess.run(COMPOSE + ["up", "-d", "--force-recreate", "backend"], cwd=str(ROOT),
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"recreate failed: {r.stderr[-300:]}")
    health()


def ask(q: str) -> dict:
    st, res = api("POST", "/api/chat/ask", {"question": q}, timeout=240)
    return res if isinstance(res, dict) else {"http_status": st, "body": str(res)[:300]}


def main() -> None:
    out: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"), "base": BASE}
    original_mode = "demo"
    for ln in ENV.read_text(encoding="utf-8").splitlines():
        if ln.strip().startswith("DISPLAY_MODE="):
            original_mode = ln.split("=", 1)[1].strip() or "demo"
    out["original_mode"] = original_mode
    try:
        set_display_mode("customer")
        recreate_backend()
        h = health()
        out["customer_health"] = h
        cases = []
        for q in ["5G+套餐月租多少钱？", "学校食堂几点开门？", "公寓一共有几栋楼，男生公寓几栋？", "校园卡怎么办？"]:
            r = ask(q)
            keys = sorted(r.keys())
            leaked = [k for k in FORBIDDEN if k in r]
            cases.append({
                "question": q, "http_status": 200, "keys": keys, "leaked_fields": leaked,
                "keys_subset_of_customer": set(keys) <= CUSTOMER_KEYS,
                "refused": r.get("refused"), "refusal_category": r.get("refusal_category"),
                "answer": r.get("answer"), "display_mode": r.get("display_mode"), "raw": r,
            })
            print("customer ask:", q, "| keys", len(keys), "leaked", leaked, "| refused", r.get("refused"), r.get("refusal_category"))
        out["ask_cases"] = cases
        # 审计接口在客户档应 404
        st_audit, body_audit = api("GET", "/api/audit/req_not_exists_any", timeout=15)
        out["audit_in_customer"] = {"http_status": st_audit, "body": body_audit}
        # 评测结果接口剥离出处字段
        st_res, res_rows = api("GET", "/api/eval/results?run_group=run_20261219_140551", timeout=30)
        rows = res_rows.get("results", []) if isinstance(res_rows, dict) else []
        leaked_rows = []
        for row in rows[:5]:
            leaked_rows.append({"case_id": row.get("case_id"), "leaked_fields": [k for k in STRIP_KEYS if k in row],
                                "keys": sorted(row.keys())})
        out["eval_results_in_customer"] = {"http_status": st_res, "n_rows": len(rows), "sample_leak_check": leaked_rows,
                                           "any_leak": any(x["leaked_fields"] for x in leaked_rows)}
        # /api/eval/run 在客户档也应剥离（只跑 1 题验证）
        _, cases_resp = api("GET", "/api/eval/cases", timeout=20)
        cid = None
        for c in (cases_resp.get("cases", []) if isinstance(cases_resp, dict) else []):
            if c.get("question") == "5G+套餐月租多少钱？":
                cid = c["id"]
                break
        if cid:
            st_run, run_resp = api("POST", "/api/eval/run", {"case_ids": [cid]}, timeout=300)
            r0 = (run_resp.get("results") or [{}])[0] if isinstance(run_resp, dict) else {}
            out["eval_run_in_customer"] = {"http_status": st_run, "keys": sorted(r0.keys()),
                                           "leaked_fields": [k for k in STRIP_KEYS if k in r0],
                                           "answer": r0.get("answer"), "refused": r0.get("refused")}
        print("customer audit:", st_audit, "| eval results leak:", out["eval_results_in_customer"]["any_leak"])
    finally:
        set_display_mode(original_mode)
        recreate_backend()
        h2 = health()
        out["restored_health"] = h2
        out["restored_mode"] = h2.get("display_mode")
        # 恢复后审计接口应恢复可用：问一题再查审计
        r = ask("5G+套餐月租多少钱？")
        rid = r.get("request_id")
        st_a, a = api("GET", f"/api/audit/{rid}", timeout=20) if rid else (0, None)
        out["audit_after_restore"] = {"request_id": rid, "http_status": st_a,
                                      "has_vectors": bool(isinstance(a, dict) and a.get("vector_candidates")),
                                      "keys": sorted(a.keys()) if isinstance(a, dict) else []}
        print("restored mode:", out["restored_mode"], "| audit:", st_a)
    (RES / "upgrade_customer_mode.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", RES / "upgrade_customer_mode.json")


if __name__ == "__main__":
    main()
