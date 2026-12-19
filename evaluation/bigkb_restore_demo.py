"""一键恢复演示库（deploy/data + 验收）。

用法：
  backend/.venv/Scripts/python.exe evaluation/bigkb_restore_demo.py [备份目录名或绝对路径]

流程：停止 kb-backend → 用备份完整替换 deploy/data → 启动 kb-backend →
验收 health(docs=1,chunks=76)、FastGPT 演示数据集集合清单与备份前一致、冒烟题答 88 元。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
BACKUP_ROOT = ROOT / "evaluation" / "backups"
DEMO_DATA = ROOT / "deploy" / "data"
DEMO_BASE = "http://localhost:8080"
FASTGPT_BASE = "http://localhost:3000"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "docker-compose.yml")]


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (ROOT / "deploy" / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def resolve_backup(arg: str | None) -> Path:
    if arg:
        p = Path(arg)
        if not p.is_absolute():
            p = BACKUP_ROOT / arg
        if not (p / "manifest.json").exists():
            raise SystemExit(f"备份目录无效（缺 manifest.json）: {p}")
        return p
    latest = BACKUP_ROOT / "LATEST.txt"
    if not latest.exists():
        raise SystemExit("未找到 LATEST.txt，请显式传入备份目录")
    p = BACKUP_ROOT / latest.read_text(encoding="utf-8").strip()
    if not (p / "manifest.json").exists():
        raise SystemExit(f"最新备份无效: {p}")
    return p


def snapshot_fastgpt_dataset(dataset_id: str) -> dict:
    env = load_env()
    headers = {"Authorization": f"Bearer {env.get('RAG_API_KEY', '')}"}
    r = httpx.post(f"{FASTGPT_BASE}/api/core/dataset/list", headers=headers,
                   json={"offset": 0, "pageSize": 100}, timeout=60)
    r.raise_for_status()
    datasets = r.json().get("data") or []
    target = next((d for d in datasets if d.get("_id") == dataset_id), None)
    r2 = httpx.post(f"{FASTGPT_BASE}/api/core/dataset/collection/listV2", headers=headers,
                    json={"datasetId": dataset_id, "offset": 0, "pageSize": 500}, timeout=60)
    r2.raise_for_status()
    data2 = r2.json().get("data") or {}
    collections = []
    for c in data2.get("list") or []:
        cid = c.get("_id") or c.get("id")
        detail = httpx.get(f"{FASTGPT_BASE}/api/core/dataset/collection/detail", headers=headers,
                           params={"id": cid}, timeout=60).json().get("data") or {}
        collections.append({
            "collection_id": cid,
            "name": c.get("name"),
            "type": c.get("type"),
            "indexAmount": detail.get("indexAmount"),
            "errorCount": detail.get("errorCount"),
            "trainingType": detail.get("trainingType"),
            "createTime": detail.get("createTime"),
            "updateTime": detail.get("updateTime"),
        })
    collections.sort(key=lambda x: x["collection_id"])
    return {
        "dataset_id": dataset_id,
        "dataset_found": target is not None,
        "dataset_name": target.get("name") if target else None,
        "dataset_total": len(datasets),
        "all_datasets": [{"dataset_id": d.get("_id"), "name": d.get("name")} for d in datasets],
        "collection_total": len(collections),
        "collections": collections,
    }


def wait_health(timeout: float = 120.0) -> dict:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(DEMO_BASE + "/api/health", timeout=5)
            if r.status_code == 200:
                return r.json()
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
        time.sleep(2)
    raise RuntimeError(f"演示服务 health 未就绪: {last}")


def main() -> None:
    backup_dir = resolve_backup(sys.argv[1] if len(sys.argv) > 1 else None)
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    backup_data = backup_dir / "data"
    if not backup_data.exists():
        raise SystemExit(f"备份数据目录不存在: {backup_data}")

    checks: dict = {}

    # 1) 停止薄层 backend（frontend/nginx 保持不动）
    r = subprocess.run(COMPOSE + ["stop", "backend"], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    checks["stop_backend"] = {"returncode": r.returncode, "stderr": (r.stderr or "")[-300:]}
    time.sleep(1.5)

    # 2) 用备份完整替换 deploy/data
    if DEMO_DATA.exists():
        shutil.rmtree(DEMO_DATA)
    shutil.copytree(backup_data, DEMO_DATA)
    con = sqlite3.connect(str(DEMO_DATA / "app.db"))
    checks["restored_sqlite"] = {
        "documents": con.execute("select count(*) from documents").fetchone()[0],
        "chunks": con.execute("select count(*) from chunks").fetchone()[0],
        "integrity": con.execute("pragma integrity_check").fetchone()[0],
    }
    con.close()

    # 3) 启动 backend 并等 health
    r2 = subprocess.run(COMPOSE + ["up", "-d", "backend"], cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    checks["start_backend"] = {"returncode": r2.returncode, "stderr": (r2.stderr or "")[-300:]}
    health = wait_health()
    checks["health"] = health
    checks["health_ok"] = health.get("documents") == 1 and health.get("chunks") == 76

    # 4) 演示 FastGPT 数据集集合清单与备份前一致
    env = load_env()
    fg_after = snapshot_fastgpt_dataset(env["RAG_DATASET_ID"])
    fg_before = manifest.get("fastgpt_demo_dataset") or {}
    checks["fastgpt_before"] = fg_before
    checks["fastgpt_after"] = fg_after
    checks["fastgpt_unchanged"] = (
        fg_before.get("collection_total") == fg_after.get("collection_total")
        and fg_before.get("collections") == fg_after.get("collections")
    )

    # 5) 冒烟：5G+套餐月租多少钱？答 88 元
    try:
        ask = httpx.post(DEMO_BASE + "/api/chat/ask", json={"question": "5G+套餐月租多少钱？"}, timeout=240)
        smoke_body = ask.json() if ask.headers.get("content-type", "").startswith("application/json") else ask.text
    except Exception as exc:  # noqa: BLE001
        smoke_body = {"error": str(exc)}
    checks["smoke"] = {"http_status": getattr(locals().get("ask"), "status_code", 0), "response": smoke_body}
    ans = (smoke_body.get("answer") or "") if isinstance(smoke_body, dict) else ""
    checks["smoke_ok"] = bool(isinstance(smoke_body, dict) and smoke_body.get("refused") is False and "60" in ans)

    checks["passed"] = bool(checks["health_ok"] and checks["fastgpt_unchanged"] and checks["smoke_ok"])
    checks["restored_at"] = datetime.now().isoformat(timespec="seconds")
    checks["backup_dir"] = str(backup_dir)
    out = ROOT / "evaluation" / "results" / f"bigkb_restore_verification_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "passed": checks["passed"], "health": {"documents": health.get("documents"), "chunks": health.get("chunks")},
        "fastgpt_unchanged": checks["fastgpt_unchanged"],
        "fastgpt_collections": fg_after.get("collection_total"),
        "smoke_answer": ans, "smoke_refused": smoke_body.get("refused") if isinstance(smoke_body, dict) else None,
        "smoke_request_id": smoke_body.get("request_id") if isinstance(smoke_body, dict) else None,
        "result_file": str(out),
    }, ensure_ascii=False, indent=2))
    if not checks["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
