"""优化版小样本冒烟：上传指定语料文件到 8011，轮询到终态并打印逐文档指标。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
CORPUS = Path(r"D:\BaiduNetdiskDownload\水导文字版启发\SCI论文写作保姆级指导资料")
BASE = "http://127.0.0.1:8011"


def main() -> None:
    rels = sys.argv[1:]
    batch = f"smoke_{int(time.time())}"
    ids = []
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
        for rel in rels:
            p = CORPUS / rel
            t0 = time.time()
            with p.open("rb") as fh:
                r = client.post(BASE + "/api/documents/upload",
                                files={"files": (p.name, fh, "application/octet-stream")},
                                data={"batch_id": batch, "source_path": rel})
            print("UPLOAD", rel[:60], r.status_code, f"{time.time()-t0:.2f}s", flush=True)
            if r.status_code != 200:
                print(r.text[:300])
                continue
            for d in r.json().get("documents", []):
                if d.get("id"):
                    ids.append((d["id"], rel))
        t_start = time.time()
        while time.time() - t_start < 600:
            states = []
            for did, rel in ids:
                d = client.get(f"{BASE}/api/documents/{did}").json()
                states.append(d)
            done = all(d.get("status") in ("ready", "failed") for d in states)
            if done:
                break
            time.sleep(1)
        for d in states:
            print(json.dumps({"id": d["id"], "filename": d["filename"], "status": d["status"],
                              "chunks": d.get("chunk_count"), "error": (d.get("error") or "")[:200],
                              "timings": d.get("timings"), "meta": {k: (d.get("meta") or {}).get(k) for k in
                                                                    ("page_count", "triage_summary", "fastgpt_index_info")}},
                             ensure_ascii=False))
        print("total wall", round(time.time() - t_start, 2), "s")
        st = client.get(BASE + "/api/ingest/status").json()
        print("pipeline:", json.dumps({k: st.get(k) for k in ("doc_workers", "index_queue", "counters", "ocr", "embed", "push")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
