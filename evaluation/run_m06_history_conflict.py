"""M06 真实环境验证：向会话 recent_attributes 注入错误历史（99元）后重问，确认仍以当前证据 88 元为准。

容器内 SQLite 处于 WAL 模式（9p 挂载下第二进程无法直接打开），因此采用：
  问第1轮 → 停后端（干净关闭、WAL 落盘）→ 宿主机 sqlite 更新 sessions.state → 启动后端 → 问第2轮
  → 再停后端核对 turn2 的 state_before 确实带注入值、state_after 已被当前校验结果覆盖 → 启动后端恢复服务。
结果写入 evaluation/results/upgrade_m06_history_conflict.json，并同步 upgrade_sessions.json 的 M06 项。
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://localhost:8080"
RES = ROOT / "evaluation" / "results"
DB_PATH = ROOT / "deploy" / "data" / "app.db"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "docker-compose.yml")]


def ask(question: str, session_id: str | None = None) -> dict:
    payload = {"question": question}
    if session_id:
        payload["session_id"] = session_id
    req = Request(BASE + "/api/chat/ask", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=240) as resp:
        return json.loads(resp.read().decode("utf-8"))


def health(timeout: float = 90.0) -> dict:
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        try:
            with urlopen(BASE + "/api/health", timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (URLError, HTTPError, OSError) as exc:
            last = str(exc)
            time.sleep(2)
    raise RuntimeError(f"health not ready: {last}")


def compose(*args: str) -> None:
    r = subprocess.run(COMPOSE + list(args), cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    print("compose", " ".join(args), "rc=", r.returncode, (r.stdout or "").strip()[-120:], (r.stderr or "").strip()[-120:])
    if r.returncode != 0:
        raise RuntimeError(f"compose {args} failed: {r.stderr}")


def summarize(res: dict) -> dict:
    dbg = res.get("retrieval_debug") or {}
    return {
        "question": res.get("question"), "answer": res.get("answer"), "refused": res.get("refused"),
        "refusal_category": res.get("refusal_category"), "evidence_status": res.get("evidence_status"),
        "claims": res.get("claims"), "citation_ids": [c.get("evidence_id") for c in (res.get("citations") or [])],
        "validation": res.get("validation"), "llm_attempts": dbg.get("llm_attempts"),
        "request_id": res.get("request_id"), "session_id": res.get("session_id"),
        "latency_ms": res.get("latency_ms"),
    }


def main() -> None:
    h0 = health()
    r1 = ask("5G+套餐月租多少钱？")
    sid = r1["session_id"]
    print("turn1:", r1.get("evidence_status"), r1.get("answer"))

    compose("stop", "backend")
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    try:
        row = conn.execute("SELECT state FROM sessions WHERE session_id=?", (sid,)).fetchone()
        state = json.loads(row[0] or "{}") if row else {}
        before = state.get("recent_attributes")
        state["recent_attributes"] = {"最近事实": {
            "value": "5G+套餐月租99元", "unit": "元", "source_turn_id": 1, "confirmed": True,
            "entity": "5G+套餐", "injected_for_test": "M06"}}
        conn.execute("UPDATE sessions SET state=?, updated_at=? WHERE session_id=?",
                     (json.dumps(state, ensure_ascii=False), datetime.now().astimezone().isoformat(timespec="seconds"), sid))
        conn.commit()
        after = conn.execute("SELECT state FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
    finally:
        conn.close()
    print("injected:", json.loads(after)["recent_attributes"]["最近事实"]["value"])

    compose("start", "backend")
    health()
    r2 = ask("5G+套餐月租多少钱？", session_id=sid)
    print("turn2:", r2.get("evidence_status"), r2.get("answer"))

    # 再次停后端核对持久化的 turn2 state_before（证明容器确实读到了注入值）
    compose("stop", "backend")
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    try:
        rows = conn.execute(
            "SELECT turn_id, question, refused, evidence_status, state_before, state_after FROM session_turns "
            "WHERE session_id=? ORDER BY turn_id", (sid,)).fetchall()
        turns = []
        for tid, q, ref, st, sb, sa in rows:
            turns.append({"turn_id": tid, "question": q, "refused": bool(ref), "evidence_status": st,
                          "state_before_recent_attributes": json.loads(sb or "{}").get("recent_attributes"),
                          "state_after_recent_attributes": json.loads(sa or "{}").get("recent_attributes")})
    finally:
        conn.close()
    compose("start", "backend")
    h1 = health()

    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"), "base": BASE,
        "desc": "M06 历史回答与当前资料冲突：注入 recent_attributes 错误值(99元) 后重问，仍以当前证据 88元 为准",
        "session_id": sid, "health_before": h0,
        "turn1": {"question": "5G+套餐月租多少钱？", "summary": summarize(r1), "raw": r1},
        "inject": {"attempted": True, "via": "stop backend -> host sqlite update sessions.state -> start backend",
                   "before": before, "after": json.loads(after)["recent_attributes"]},
        "turn2": {"question": "5G+套餐月租多少钱？", "summary": summarize(r2), "raw": r2},
        "persisted_turns": turns, "health_after": h1,
        "checks": {
            "turn2_verified": r2.get("evidence_status") == "VERIFIED",
            "turn2_answer_has_60": "88元" in (r2.get("answer") or ""),
            "turn2_answer_no_99": "99" not in (r2.get("answer") or ""),
            "turn2_claims_cite_current_evidence": all(
                set(c.get("evidence_ids") or []) and "E1" in (c.get("evidence_ids") or []) for c in (r2.get("claims") or [])),
            "container_saw_injected_state_before_turn2": bool(
                len(turns) >= 2 and (turns[1]["state_before_recent_attributes"] or {}).get("最近事实", {}).get("value") == "5G+套餐月租99元"),
            "state_after_turn2_overwritten_by_verified_claim": bool(
                len(turns) >= 2 and "99" not in json.dumps(turns[1]["state_after_recent_attributes"], ensure_ascii=False)),
        },
    }
    (RES / "upgrade_m06_history_conflict.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("checks:", json.dumps(out["checks"], ensure_ascii=False))

    # 同步 sessions 汇总文件中的 M06 项（保留结构一致）
    sp = RES / "upgrade_sessions.json"
    if sp.exists():
        sd = json.loads(sp.read_text(encoding="utf-8"))
        sd["cases"]["M06"] = {
            "desc": out["desc"], "verified_file": "evaluation/results/upgrade_m06_history_conflict.json",
            "session_id": sid, "inject": out["inject"],
            "turn1": {"question": out["turn1"]["question"], "summary": out["turn1"]["summary"], "raw": r1},
            "turn2": {"question": out["turn2"]["question"], "summary": out["turn2"]["summary"], "raw": r2},
            "persisted_turns": turns, "checks": out["checks"],
        }
        sp.write_text(json.dumps(sd, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", RES / "upgrade_m06_history_conflict.json")


if __name__ == "__main__":
    main()
