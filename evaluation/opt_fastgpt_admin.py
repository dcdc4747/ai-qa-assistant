"""优化压测的 FastGPT 管理辅助：创建测试专用数据集 / 清空测试数据集集合 / 列集合（仅操作指定测试数据集）。"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
FG = "http://localhost:3000"


def load_env() -> dict[str, str]:
    out = {}
    for line in (ROOT / "deploy" / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def headers() -> dict:
    return {"Authorization": f"Bearer {load_env()['RAG_API_KEY']}", "Content-Type": "application/json"}


def list_collections(ds_id: str) -> list[dict]:
    cols = []
    off = 0
    while True:
        r = httpx.post(FG + "/api/core/dataset/collection/listV2", headers=headers(),
                       json={"datasetId": ds_id, "offset": off, "pageSize": 100}, timeout=60)
        data = (r.json().get("data") or {}) if r.status_code == 200 else {}
        lst = data.get("list") or []
        cols.extend(lst)
        if len(lst) < 100:
            break
        off += len(lst)
    return cols


def clean_dataset(ds_id: str, demo_ds: str = "6b257488f8651c104b16160d") -> dict:
    if ds_id == demo_ds:
        raise SystemExit("拒绝对演示数据集执行清理")
    cols = list_collections(ds_id)
    deleted, failed = 0, []
    for c in cols:
        cid = c.get("_id") or c.get("id")
        r = httpx.post(FG + "/api/core/dataset/collection/delete", headers=headers(),
                       json={"collectionIds": [cid]}, timeout=60)
        if r.status_code == 200 and r.json().get("code") == 200:
            deleted += 1
        else:
            failed.append({"cid": cid, "resp": r.text[:160]})
    return {"dataset_id": ds_id, "found": len(cols), "deleted": deleted, "failed": failed}


def create_dataset(name: str, intro: str = "入库性能优化压测专用（隔离，不触碰演示库）") -> dict:
    r = httpx.post(FG + "/api/core/dataset/create", headers=headers(),
                   json={"name": name, "intro": intro, "type": "dataset"}, timeout=30)
    r.raise_for_status()
    ds_id = r.json().get("data")
    return {"dataset_id": ds_id, "name": name, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["list", "clean", "create", "list-datasets"])
    ap.add_argument("--dataset", default="")
    ap.add_argument("--name", default="")
    args = ap.parse_args()
    if args.action == "list":
        cols = list_collections(args.dataset)
        print(json.dumps({"count": len(cols), "collections": [
            {"id": c.get("_id"), "name": c.get("name")} for c in cols]}, ensure_ascii=False, indent=1))
    elif args.action == "clean":
        print(json.dumps(clean_dataset(args.dataset), ensure_ascii=False, indent=1))
    elif args.action == "create":
        res = create_dataset(args.name)
        print(json.dumps(res, ensure_ascii=False))
    elif args.action == "list-datasets":
        r = httpx.post(FG + "/api/core/dataset/list", headers=headers(), json={"offset": 0, "pageSize": 100}, timeout=30)
        print(json.dumps([{"id": d.get("_id"), "name": d.get("name")} for d in (r.json().get("data") or [])],
                         ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
