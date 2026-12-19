"""大库/小库逐题实测：读取 gold 题库，逐题 POST /api/chat/ask，记录原始响应与审计。

逐题落盘、支持断点续跑（同一 out 文件已有终态题跳过）。
用法：
  backend/.venv/Scripts/python.exe evaluation/bigkb_ask_eval.py --base http://127.0.0.1:8011 --out evaluation/results/bigkb_stress_big_run.json --label big_kb
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"


def atomic_write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8011")
    ap.add_argument("--gold", default=str(RES / "bigkb_stress_questions_gold.json"))
    ap.add_argument("--out", default=str(RES / "bigkb_stress_big_run.json"))
    ap.add_argument("--label", default="big_kb")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--only", default="", help="逗号分隔题号，仅跑指定题")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    out_path = Path(args.out)
    if out_path.exists():
        out = json.loads(out_path.read_text(encoding="utf-8"))
    else:
        out = {"label": args.label, "base": base, "started_at": datetime.now().isoformat(timespec="seconds"),
               "gold_file": str(args.gold), "health_before": None, "results": []}
    try:
        out["health_before"] = httpx.get(base + "/api/health", timeout=15).json()
    except Exception as exc:  # noqa: BLE001
        out["health_before"] = {"error": str(exc)}
    out["label"] = args.label
    out["base"] = base
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    done_ids = {r["id"] for r in out["results"] if r.get("raw_response") is not None or r.get("error")}
    with httpx.Client(timeout=httpx.Timeout(args.timeout, connect=15.0)) as client:
        for idx, q in enumerate(gold["questions"], start=1):
            qid = q["id"]
            if only and qid not in only:
                continue
            if qid in done_ids:
                continue
            t0 = time.time()
            started = datetime.now().isoformat(timespec="seconds")
            rec = {"id": qid, "type": q["type"], "category": q.get("category"), "question": q["question"],
                   "started_at": started, "http_status": None, "raw_response": None, "audit": None, "error": None}
            try:
                r = client.post(base + "/api/chat/ask", json={"question": q["question"]})
                rec["http_status"] = r.status_code
                try:
                    rec["raw_response"] = r.json()
                except Exception:  # noqa: BLE001
                    rec["raw_response"] = {"non_json_body": r.text[:2000]}
                if r.status_code != 200:
                    rec["error"] = f"HTTP {r.status_code}: {r.text[:500]}"
                rid = rec["raw_response"].get("request_id") if isinstance(rec["raw_response"], dict) else None
                if rid:
                    try:
                        ar = client.get(f"{base}/api/audit/{rid}", timeout=30)
                        rec["audit_http_status"] = ar.status_code
                        rec["audit"] = ar.json() if ar.status_code == 200 else {"body": ar.text[:1000]}
                    except Exception as exc:  # noqa: BLE001
                        rec["audit_error"] = str(exc)
                resp = rec["raw_response"] if isinstance(rec["raw_response"], dict) else {}
                print(f"[{idx}/{len(gold['questions'])}] {qid} http={rec['http_status']} "
                      f"refused={resp.get('refused')} cat={resp.get('refusal_category')} "
                      f"lat={resp.get('latency_ms')}ms wall={round(time.time()-t0,1)}s "
                      f"ans={str(resp.get('answer',''))[:80]!r}", flush=True)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
                print(f"[{idx}/{len(gold['questions'])}] {qid} ERROR {rec['error']}", flush=True)
            rec["finished_at"] = datetime.now().isoformat(timespec="seconds")
            rec["wall_seconds"] = round(time.time() - t0, 2)
            # 覆盖同 id 的旧记录
            out["results"] = [x for x in out["results"] if x.get("id") != qid] + [rec]
            out["last_updated_at"] = datetime.now().isoformat(timespec="seconds")
            atomic_write(out_path, out)
    try:
        out["health_after"] = httpx.get(base + "/api/health", timeout=15).json()
    except Exception as exc:  # noqa: BLE001
        out["health_after"] = {"error": str(exc)}
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    out["results"].sort(key=lambda r: [q["id"] for q in gold["questions"]].index(r["id"]) if r["id"] in [q["id"] for q in gold["questions"]] else 999)
    atomic_write(out_path, out)
    print("saved", out_path, "results", len(out["results"]), flush=True)


if __name__ == "__main__":
    main()
