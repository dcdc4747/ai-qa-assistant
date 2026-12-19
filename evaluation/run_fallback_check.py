"""异常降级实测：临时 RAG_HYBRID_ENABLED=false 重建后端 → 提问确认 retrieval_mode 含 fallback_local 且 warnings 明示 → 恢复 true。"""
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


def set_env(key: str, value: str) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines()
    out, replaced = [], False
    for ln in lines:
        if ln.strip().startswith(key + "="):
            out.append(f"{key}={value}")
            replaced = True
        else:
            out.append(ln)
    if not replaced:
        out.append(f"{key}={value}")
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


def summarize(res: dict) -> dict:
    dbg = res.get("retrieval_debug") or {}
    return {
        "question": res.get("question"), "answer": res.get("answer"), "refused": res.get("refused"),
        "refusal_category": res.get("refusal_category"), "evidence_status": res.get("evidence_status"),
        "retrieval_mode": res.get("retrieval_mode"), "warnings": res.get("warnings"),
        "claims": res.get("claims"), "citation_ids": [c.get("evidence_id") for c in (res.get("citations") or [])],
        "validation": res.get("validation"), "latency_ms": res.get("latency_ms"),
        "request_id": res.get("request_id"), "retrieval_debug_keys": sorted(dbg.keys()),
    }


def main() -> None:
    out: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"), "base": BASE}
    orig = "true"
    for ln in ENV.read_text(encoding="utf-8").splitlines():
        if ln.strip().startswith("RAG_HYBRID_ENABLED="):
            orig = ln.split("=", 1)[1].strip() or "true"
    out["original_rag_hybrid_enabled"] = orig
    try:
        set_env("RAG_HYBRID_ENABLED", "false")
        recreate_backend()
        out["fallback_health"] = health()
        r1 = ask("5G+套餐月租多少钱？")
        out["fallback_case"] = {"summary": summarize(r1), "raw": r1}
        print("fallback:", r1.get("evidence_status"), "| mode:", r1.get("retrieval_mode"), "| warnings:", r1.get("warnings"))
        out["checks"] = {
            "mode_has_fallback_local": "fallback_local" in (r1.get("retrieval_mode") or ""),
            "warnings_explicit": any("本地" in w or "降级" in w for w in (r1.get("warnings") or [])),
            "answer_ok": (not r1.get("refused")) and "88元" in (r1.get("answer") or ""),
        }
        # 再问一个应拒答题，确认降级时校验仍生效
        r2 = ask("学校食堂几点开门？")
        out["fallback_refusal_case"] = {"summary": summarize(r2), "raw": r2}
        out["checks"]["refusal_still_works"] = bool(r2.get("refused"))
        print("fallback refusal:", r2.get("refused"), r2.get("refusal_category"), "| mode:", r2.get("retrieval_mode"))
    finally:
        set_env("RAG_HYBRID_ENABLED", orig)
        recreate_backend()
        h = health()
        out["restored_health"] = h
        r3 = ask("5G+套餐月租多少钱？")
        out["restored_case"] = {"summary": summarize(r3), "raw": r3}
        out["restored_checks"] = {
            "mode_is_layered": "fastgpt_layered" in (r3.get("retrieval_mode") or ""),
            "answer_ok": (not r3.get("refused")) and "88元" in (r3.get("answer") or ""),
        }
        print("restored:", r3.get("evidence_status"), "| mode:", r3.get("retrieval_mode"), "| answer:", (r3.get("answer") or "")[:40])
    (RES / "upgrade_fallback.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", RES / "upgrade_fallback.json")


if __name__ == "__main__":
    main()
