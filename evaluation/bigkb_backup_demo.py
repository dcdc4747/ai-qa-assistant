"""大库压测前置：完整备份演示库 deploy/data + 记录演示 FastGPT 数据集集合清单。

只读演示服务与演示数据集，不修改业务代码/演示数据。
输出：evaluation/backups/demo_data_<timestamp>/{data/, manifest.json}
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

import httpx

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / "deploy" / ".env"
DEMO_DATA = ROOT / "deploy" / "data"
BACKUP_ROOT = ROOT / "evaluation" / "backups"
DEMO_BASE = "http://localhost:8080"
FASTGPT_BASE = "http://localhost:3000"


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def http_json(method: str, url: str, payload: dict | None = None, headers: dict | None = None, timeout: float = 60.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    h = dict(headers or {})
    if payload is not None:
        h.setdefault("Content-Type", "application/json")
    req = Request(url, data=data, headers=h, method=method)
    with urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def snapshot_fastgpt_dataset(dataset_id: str) -> dict:
    env = load_env()
    headers = {"Authorization": f"Bearer {env.get('RAG_API_KEY', '')}"}
    st, ds = http_json("GET", f"{FASTGPT_BASE}/api/core/dataset/list", headers=headers)
    # 该接口使用 POST（兼容旧版用 GET 时返回 405）
    if st != 200:
        raise RuntimeError("dataset/list failed")
    # 上面的 GET 可能 405，改走 POST
    return _snapshot_fastgpt_dataset_post(dataset_id, headers)


def _snapshot_fastgpt_dataset_post(dataset_id: str, headers: dict) -> dict:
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


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = BACKUP_ROOT / f"demo_data_{ts}"
    data_out = backup_dir / "data"
    backup_dir.mkdir(parents=True, exist_ok=True)
    data_out.mkdir(parents=True, exist_ok=True)

    env = load_env()
    dataset_id = env["RAG_DATASET_ID"]
    _, health = http_json("GET", f"{DEMO_BASE}/api/health")
    fg_snapshot = _snapshot_fastgpt_dataset_post(dataset_id, {"Authorization": f"Bearer {env.get('RAG_API_KEY', '')}"})

    # 一致性备份 SQLite（sqlite backup API），再复制 uploads/images 等其余文件
    src_db = DEMO_DATA / "app.db"
    dst_db = data_out / "app.db"
    src_con = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro", uri=True)
    dst_con = sqlite3.connect(str(dst_db))
    src_con.backup(dst_con)
    dst_con.close()
    src_con.close()
    for item in DEMO_DATA.iterdir():
        if item.name == "app.db":
            continue
        target = data_out / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)

    # 校验备份库内容
    con = sqlite3.connect(str(dst_db))
    docs = con.execute("select count(*) from documents").fetchone()[0]
    chunks = con.execute("select count(*) from chunks").fetchone()[0]
    doc_rows = [dict(zip(["id", "filename", "status", "chunk_count"], r)) for r in
                con.execute("select id,filename,status,chunk_count from documents order by id")]
    integrity = con.execute("pragma integrity_check").fetchone()[0]
    con.close()

    files = []
    for p in sorted(data_out.rglob("*")):
        if p.is_file():
            files.append({"path": str(p.relative_to(data_out)).replace("\\", "/"),
                          "size": p.stat().st_size, "sha256": sha256_file(p)})

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "backup_dir": str(backup_dir),
        "source_data_dir": str(DEMO_DATA),
        "backup_data_dir": str(data_out),
        "demo_health": health,
        "sqlite": {"documents": docs, "chunks": chunks, "integrity_check": integrity, "documents_rows": doc_rows},
        "fastgpt_demo_dataset": fg_snapshot,
        "files": files,
        "restore_script": "evaluation/bigkb_restore_demo.py",
    }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # 便于一键恢复默认找到最新备份
    (BACKUP_ROOT / "LATEST.txt").write_text(backup_dir.name + "\n", encoding="utf-8")
    print(json.dumps({
        "backup_dir": str(backup_dir),
        "health_docs": health.get("documents"), "health_chunks": health.get("chunks"),
        "sqlite_docs": docs, "sqlite_chunks": chunks, "integrity": integrity,
        "fastgpt_collections": fg_snapshot["collection_total"],
        "files": len(files), "bytes": sum(f["size"] for f in files),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
