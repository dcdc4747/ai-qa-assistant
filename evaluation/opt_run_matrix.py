"""调参矩阵 B-F 实测执行器：固定真实语料子集，逐组配置重启 8011 隔离实例并跑完整入库，落盘证据。

说明：A（原始基线，1 路串行）已由优化前代码的基线压测记录（evidence/baseline/）。
矩阵 B-F 关闭自适应（INGEST_ADAPTIVE_ENABLED=false）以测量固定配置；全量压测开启自适应。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"
PY = str(ROOT / "backend" / ".venv" / "Scripts" / "python.exe")
BACKEND = ROOT / "backend"
DATA_DIR_BASE = ROOT / "deploy"
DATASET_FILE = RES / "opt_dataset.json"

SUBSET = [
    "【8】写论文必备书籍/Writing In English, A Practical Handbook for Scientific and Technical Writers (2000).pdf",
    "【5】SCI 写作套路化模板：1000高大上句型汇总/SCI写作中避免使用的词汇.pdf",
    "【8】写论文必备书籍/Whitesides group-Writing a Paper.pdf",
    "【3】SCI写作/Twelve Steps to Developing an Effective First Draft of your Manuscript.pdf",
    "【5】SCI 写作套路化模板：1000高大上句型汇总/论文投稿前必须检查的28个细节.pdf",
    "【8】写论文必备书籍/How to Write and Publish a Scientific Paper.pdf",
    "【1】SCI修改助手/论文修改葵花宝典.doc",
    "【9】科技论文写作/科技论文的规范写作.doc",
    "【2】SCI投稿/SCI投稿技巧.doc",
    "【6】SCI写作模板/EndNoteTemplates/J Nursing Scholarship.doc",
]

CONFIGS = {
    "B": {"INGEST_WORKERS_START": "4", "INGEST_WORKERS_MIN": "4", "INGEST_WORKERS_MAX": "4",
          "INGEST_OCR_PROCESSES": "1", "INGEST_OCR_PROCESSES_MIN": "1", "INGEST_OCR_PROCESSES_MAX": "1",
          "INGEST_EMBED_CONCURRENCY": "4", "INGEST_PUSH_CONCURRENCY": "2"},
    "C": {"INGEST_WORKERS_START": "4", "INGEST_WORKERS_MIN": "4", "INGEST_WORKERS_MAX": "4",
          "INGEST_OCR_PROCESSES": "2", "INGEST_OCR_PROCESSES_MIN": "2", "INGEST_OCR_PROCESSES_MAX": "2",
          "INGEST_EMBED_CONCURRENCY": "4", "INGEST_PUSH_CONCURRENCY": "2"},
    "D": {"INGEST_WORKERS_START": "4", "INGEST_WORKERS_MIN": "4", "INGEST_WORKERS_MAX": "4",
          "INGEST_OCR_PROCESSES": "2", "INGEST_OCR_PROCESSES_MIN": "2", "INGEST_OCR_PROCESSES_MAX": "2",
          "INGEST_EMBED_CONCURRENCY": "6", "INGEST_PUSH_CONCURRENCY": "3"},
    "E": {"INGEST_WORKERS_START": "6", "INGEST_WORKERS_MIN": "6", "INGEST_WORKERS_MAX": "6",
          "INGEST_OCR_PROCESSES": "3", "INGEST_OCR_PROCESSES_MIN": "3", "INGEST_OCR_PROCESSES_MAX": "3",
          "INGEST_EMBED_CONCURRENCY": "8", "INGEST_PUSH_CONCURRENCY": "4"},
    "F": {"INGEST_WORKERS_START": "8", "INGEST_WORKERS_MIN": "8", "INGEST_WORKERS_MAX": "8",
          "INGEST_OCR_PROCESSES": "4", "INGEST_OCR_PROCESSES_MIN": "4", "INGEST_OCR_PROCESSES_MAX": "4",
          "INGEST_EMBED_CONCURRENCY": "8", "INGEST_PUSH_CONCURRENCY": "4"},
}


def kill_port(port: int = 8011) -> None:
    for c in psutil.net_connections(kind="inet"):
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
            try:
                p = psutil.Process(c.pid)
                p.terminate()
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    psutil.Process(c.pid).kill()
                except Exception:  # noqa: BLE001
                    pass


def clean_dataset() -> None:
    ds = json.loads(DATASET_FILE.read_text(encoding="utf-8"))["dataset_id"]
    subprocess.run([PY, str(ROOT / "evaluation" / "opt_fastgpt_admin.py"), "clean", "--dataset", ds],
                   check=True, capture_output=True, text=True, timeout=120)


def start_backend(cfg: dict, log_path: Path, data_dir: Path) -> subprocess.Popen:
    env = os.environ.copy()
    ds = json.loads(DATASET_FILE.read_text(encoding="utf-8"))["dataset_id"]
    env.update({
        "DATA_DIR": str(data_dir), "RAG_DATASET_ID": ds, "RAG_HYBRID_ENABLED": "true",
        "RAG_HYBRID_GC": "false", "RAG_URL": "http://localhost:3000", "DISPLAY_MODE": "demo",
        "INGEST_ADAPTIVE_ENABLED": "false", "INGEST_SAMPLE_INTERVAL": "5",
    })
    env.update(cfg)
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen([PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8011"],
                            cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT)
    t0 = time.time()
    while time.time() - t0 < 60:
        try:
            if httpx.get("http://127.0.0.1:8011/api/health", timeout=3).status_code == 200:
                return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    raise RuntimeError("backend 启动超时")


def main() -> None:
    groups = sys.argv[1:] or list(CONFIGS.keys())
    out_root = ROOT / "evidence" / "optimization"
    summary = {}
    for g in groups:
        cfg = CONFIGS[g]
        out_dir = out_root / f"matrix_{g}"
        print(f"===== matrix {g}: {cfg} =====", flush=True)
        kill_port(8011)
        time.sleep(1)
        clean_dataset()
        data_dir = DATA_DIR_BASE / f"data_opt_matrix_{g}"
        if data_dir.exists():
            data_dir = DATA_DIR_BASE / f"data_opt_matrix_{g}_{int(time.time())}"
        log_path = ROOT / "logs" / f"opt_matrix_{g}.log"
        proc = start_backend(cfg, log_path, data_dir)
        try:
            time.sleep(2)
            cmd = [PY, str(ROOT / "evaluation" / "opt_ingest_run.py"), "--base", "http://127.0.0.1:8011",
                   "--batch", f"matrix_{g}", "--out-dir", str(out_dir), "--only", "||".join(SUBSET),
                   "--poll-interval", "1", "--metrics-dir", str(data_dir / "metrics")]
            r = subprocess.run(cmd, cwd=str(ROOT), timeout=900)
            print("runner rc", r.returncode, flush=True)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                proc.kill()
        run_summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
        (out_dir / "config.json").write_text(json.dumps({**cfg, "adaptive": False, "subset": SUBSET,
                                                         "batch": f"matrix_{g}"}, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
        summary[g] = {"config": cfg, "summary": run_summary.get("summary")}
        (out_root / "matrix_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
    print("DONE", list(summary.keys()), flush=True)


if __name__ == "__main__":
    main()
