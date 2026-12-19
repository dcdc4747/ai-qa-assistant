"""大库压测资源采样：测试后端进程 RSS + LibreOffice 临时容器 + FastGPT 容器（docker stats）。

每 interval 秒采样一次，写 JSONL；收到 stop 文件后汇总峰值写 summary JSON。
用法：backend/.venv/Scripts/python.exe evaluation/bigkb_monitor.py --port 8011
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "evaluation" / "results"
STOP_FILE = RES / ".bigkb_monitor_stop"


def find_pid_by_port(port: int) -> int | None:
    try:
        for c in psutil.net_connections(kind="inet"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                return c.pid
    except Exception:
        pass
    return None


def parse_mem_mib(text: str) -> float:
    s = (text or "").strip().split("/")[0].strip()
    m = re.match(r"([\d.]+)\s*([A-Za-z]+)", s)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("gib") or unit == "gb":
        return val * 1024.0
    if unit.startswith("mib") or unit == "mb":
        return val
    if unit.startswith("kib") or unit == "kb":
        return val / 1024.0
    if unit.startswith("b"):
        return val / (1024.0 * 1024.0)
    return val


def docker_snapshot() -> tuple[float, float, int, list[str]]:
    """返回 (fastgpt_mib, lo_mib, lo_count, lo_names)。"""
    try:
        ps = subprocess.run(["docker", "ps", "--format", "{{.Names}}|{{.Image}}"], capture_output=True, text=True, timeout=20)
        name_image = {}
        for line in (ps.stdout or "").splitlines():
            if "|" in line:
                n, img = line.split("|", 1)
                name_image[n.strip()] = img.strip()
        st = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}"],
                            capture_output=True, text=True, timeout=40)
        fg = lo = 0.0
        lo_names = []
        for line in (st.stdout or "").splitlines():
            if "|" not in line:
                continue
            name, mem = line.split("|", 1)
            name = name.strip()
            mib = parse_mem_mib(mem)
            img = name_image.get(name, "")
            if name.startswith("fastgpt-"):
                fg += mib
            elif "kb-lo-convert" in img:
                lo += mib
                lo_names.append(name)
        return round(fg, 2), round(lo, 2), len(lo_names), lo_names
    except Exception as exc:  # noqa: BLE001
        return -1.0, -1.0, 0, [f"docker_error:{str(exc)[:80]}"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8011)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--out", default=str(RES / "bigkb_stress_resource_samples.jsonl"))
    ap.add_argument("--summary", default=str(RES / "bigkb_stress_resource_summary.json"))
    ap.add_argument("--max-seconds", type=float, default=6 * 3600)
    args = ap.parse_args()
    STOP_FILE.unlink(missing_ok=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("", encoding="utf-8")
    t0 = time.time()
    samples = []
    peak = {"total_mib": 0.0, "backend_rss_mib": 0.0, "lo_mib": 0.0, "fastgpt_mib": 0.0, "lo_containers": 0}
    peak_sample = None
    pid = find_pid_by_port(args.port)
    while time.time() - t0 < args.max_seconds:
        if STOP_FILE.exists():
            break
        if pid is None or not psutil.pid_exists(pid):
            pid = find_pid_by_port(args.port)
        backend_rss = 0.0
        if pid:
            try:
                backend_rss = round(psutil.Process(pid).memory_info().rss / (1024 * 1024), 2)
            except Exception:
                backend_rss = 0.0
        fg, lo, lo_cnt, lo_names = docker_snapshot()
        if fg < 0:
            fg = 0.0
        if lo < 0:
            lo = 0.0
        total = round(backend_rss + lo + fg, 2)
        s = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "elapsed_s": round(time.time() - t0, 1),
            "backend_pid": pid,
            "backend_rss_mib": backend_rss,
            "lo_mib": lo,
            "lo_containers": lo_cnt,
            "lo_names": lo_names,
            "fastgpt_mib": fg,
            "total_mib": total,
        }
        samples.append(s)
        with out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
        if total > peak["total_mib"]:
            peak["total_mib"] = total
            peak_sample = s
        peak["backend_rss_mib"] = max(peak["backend_rss_mib"], backend_rss)
        peak["lo_mib"] = max(peak["lo_mib"], lo)
        peak["lo_containers"] = max(peak["lo_containers"], lo_cnt)
        peak["fastgpt_mib"] = max(peak["fastgpt_mib"], fg)
        time.sleep(max(0.0, args.interval - 1.0))

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "sampling_interval_s": args.interval,
        "samples_count": len(samples),
        "started_at": samples[0]["ts"] if samples else None,
        "ended_at": samples[-1]["ts"] if samples else None,
        "definition": "total = 测试后端进程 RSS + LibreOffice 临时容器内存 + 所有 fastgpt-* 容器内存（docker stats 采样）",
        "peaks": peak,
        "peak_sample": peak_sample,
        "last_sample": samples[-1] if samples else None,
    }
    Path(args.summary).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
