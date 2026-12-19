"""小库对照实例（隔离克隆的演示库数据 + 只读检索演示 FastGPT 数据集，GC 关闭）。

流程：启动独立端口 8012 的薄层后端（DATA_DIR=deploy/data_bigkb_smallctl，RAG_DATASET_ID=演示数据集，
RAG_HYBRID_GC=false）→ 校验 health(1/76) → 用同一份 40 题 gold 跑 bigkb_ask_eval.py →
结果写 evaluation/results/bigkb_stress_smallctl_run.json → 停止实例。
不写演示 deploy/data、不写演示 FastGPT 数据集（只做 dataset/search 检索，GC 关闭）。

用法：
  backend/.venv/Scripts/python.exe evaluation/bigkb_smallctl_run.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"
BACKEND = ROOT / "backend"
VENV_PY = str(BACKEND / ".venv" / "Scripts" / "python.exe")
PORT = 8012
BASE = f"http://127.0.0.1:{PORT}"
DEMO_DATASET = "6b257488f8651c104b16160d"


def main() -> None:
    env = os.environ.copy()
    env.update({
        "DATA_DIR": str(ROOT / "deploy" / "data_bigkb_smallctl"),
        "RAG_DATASET_ID": DEMO_DATASET,
        "RAG_HYBRID_ENABLED": "true",
        "RAG_HYBRID_GC": "false",
        "RAG_URL": "http://localhost:3000",
        "DISPLAY_MODE": "demo",
    })
    log = (ROOT / "logs" / "bigkb_smallctl_backend.log").open("a", encoding="utf-8")
    proc = subprocess.Popen(
        [VENV_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    print("started pid", proc.pid, flush=True)
    try:
        health = None
        t0 = time.time()
        while time.time() - t0 < 90:
            if proc.poll() is not None:
                raise RuntimeError(f"小库实例提前退出 code={proc.returncode}")
            try:
                r = httpx.get(BASE + "/api/health", timeout=5)
                if r.status_code == 200:
                    health = r.json()
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
        if not health:
            raise RuntimeError("小库实例 health 未就绪")
        print("health:", json.dumps(health, ensure_ascii=False), flush=True)
        if health.get("documents") != 1 or health.get("chunks") != 76:
            raise RuntimeError(f"小库克隆数据异常: {health}")
        out = RES / "bigkb_stress_smallctl_run.json"
        cmd = [VENV_PY, str(ROOT / "evaluation" / "bigkb_ask_eval.py"),
               "--base", BASE, "--out", str(out), "--label", "small_kb_control", "--timeout", "300"]
        print("running:", " ".join(cmd), flush=True)
        rc = subprocess.run(cmd, cwd=str(ROOT)).returncode
        print("ask_eval rc:", rc, flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()
        log.close()
        print("stopped smallctl at", datetime.now().isoformat(timespec="seconds"), flush=True)


if __name__ == "__main__":
    main()
