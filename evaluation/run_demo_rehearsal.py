"""演示彩排（全流程真实执行，经 nginx 8080 入口）：
上传新文档 → 提问看出处 → 库外拒答（带分类原因）→ 内部矛盾题（列双方出处）→ 低置信 OCR 拒答 → 删文档后同题不命中 → 恢复演示数据。
结果写 evaluation/results/demo_rehearsal.json；每一步记录耗时与原始回答/引用/冲突。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080") + "/api"
OUT = ROOT / "evaluation/results/demo_rehearsal.json"
SAMPLE = ROOT / "evaluation/customer_samples/示例院校培训材料.docx"
DOC_NAME = SAMPLE.name

steps = []
t_all = time.time()


def rec(name, detail, ms=None):
    steps.append({"step": name, "ms": ms, **detail})
    print(f"[{name}] {ms} ms | {json.dumps(detail, ensure_ascii=False)[:220]}", flush=True)


def wait_health(timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(f"{API}/health", timeout=5)
            if r.status_code == 200 and r.json().get("status") == "ok":
                return r.json(), round((time.time() - t0) * 1000)
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError("健康检查超时")


def poll_ready(name, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        docs = httpx.get(f"{API}/documents", timeout=10).json()["documents"]
        d = next((x for x in docs if x["filename"] == name), None)
        if d and d["status"] in ("ready", "failed"):
            return d, round((time.time() - t0) * 1000)
        time.sleep(2)
    raise RuntimeError("入库等待超时")


def ask(q):
    t0 = time.time()
    r = httpx.post(f"{API}/chat/ask", json={"question": q}, timeout=180).json()
    ms = round((time.time() - t0) * 1000)
    return r, ms


def main():
    h, ms = wait_health()
    rec("0_健康检查", {"health": h}, ms)
    docs0 = httpx.get(f"{API}/documents", timeout=10).json()["documents"]
    rec("0_初始知识库状态", {"documents": [(d["filename"], d["status"], d["chunk_count"]) for d in docs0]})

    # 1) 上传新文档
    t0 = time.time()
    with SAMPLE.open("rb") as fh:
        r = httpx.post(f"{API}/documents/upload", files={"files": (SAMPLE.name, fh)}, data={"year": "2024"}, timeout=120)
    up_ms = round((time.time() - t0) * 1000)
    up = r.json()["documents"][0]
    d, ready_ms = poll_ready(DOC_NAME)
    rec("1_上传新文档并入库", {
        "upload_ms": up_ms, "ready_ms": ready_ms, "doc_id": d["id"], "filename": d["filename"],
        "status": d["status"], "chunk_count": d["chunk_count"], "year": d["year"],
        "chunk_types": d["meta"].get("chunk_types"), "vector_model": d["meta"].get("vector_model"),
        "fastgpt_pushed": d["meta"].get("fastgpt_pushed"), "fastgpt_indexed_verified": d["meta"].get("fastgpt_indexed_verified"),
        "warnings": d["meta"].get("warnings"),
    }, up_ms + ready_ms)

    # 2) 精确提问 + 出处
    q1 = "5G+套餐月租多少钱？"
    a1, ms1 = ask(q1)
    rec("2_提问并查看出处", {
        "question": q1, "refused": a1.get("refused"), "answer": a1.get("answer"),
        "retrieval_mode": a1.get("retrieval_mode"), "claims": a1.get("claims"),
        "citations": [{"evidence_id": c["evidence_id"], "doc_name": c["doc_name"], "page": c["page"],
                       "type": c["type"], "snippet": c["snippet"][:160]} for c in a1.get("citations", [])],
        "validation_passed": (a1.get("validation") or {}).get("passed"),
    }, ms1)

    # 3) 库外拒答（带分类原因）
    q2 = "量子纠缠通信套餐多少钱？"
    a2, ms2 = ask(q2)
    rec("3_库外拒答", {
        "question": q2, "refused": a2.get("refused"), "refusal_category": a2.get("refusal_category"),
        "refusal_code": a2.get("refusal_code"), "refusal_reason": a2.get("refusal_reason"),
        "answer": a2.get("answer"),
    }, ms2)

    # 4) 内部矛盾题（确定性算术校验，列出双方出处）
    q3 = "公寓一共有几栋楼，男生公寓几栋？"
    a3, ms3 = ask(q3)
    rec("4_内部矛盾题", {
        "question": q3, "refused": a3.get("refused"), "refusal_category": a3.get("refusal_category"),
        "refusal_code": a3.get("refusal_code"), "refusal_reason": a3.get("refusal_reason"),
        "answer": a3.get("answer"),
        "conflicts": [{"subject": c.get("subject"), "stated_total": c.get("stated_total"), "parts_sum": c.get("parts_sum"),
                       "note": c.get("note"), "sources": c.get("sources")} for c in a3.get("conflicts", [])],
    }, ms3)

    # 4b) 低置信度 OCR 拒答（需核对原图）
    q4 = "2022级学生公寓床上用品配置表中棉絮盖胎的规格是多少？"
    a4, ms4 = ask(q4)
    rec("5_低置信OCR拒答", {
        "question": q4, "refused": a4.get("refused"), "refusal_category": a4.get("refusal_category"),
        "refusal_reason": a4.get("refusal_reason"),
        "ocr_sources": [{"doc_name": c.get("doc_name"), "evidence_id": c.get("evidence_id"),
                         "ocr_conf": c.get("ocr_conf"), "image_path": c.get("image_path"),
                         "snippet": (c.get("snippet") or "")[:120]} for c in a4.get("conflicts", [])],
    }, ms4)

    # 5) 删除文档并验证不再命中
    t0 = time.time()
    delr = httpx.delete(f"{API}/documents/{d['id']}", timeout=120).json()
    del_ms = round((time.time() - t0) * 1000)
    a5, ms5 = ask(q1)
    rec("6_删除文档后同题不命中", {
        "delete": {"deleted": delr.get("deleted"), "chunks_removed": delr.get("chunks_removed"),
                   "remaining_chunks_in_store": delr.get("remaining_chunks_in_store"),
                   "fastgpt": delr.get("fastgpt"), "verified_not_retrievable": delr.get("verified_not_retrievable")},
        "after_delete_ask": {"question": q1, "refused": a5.get("refused"), "refusal_category": a5.get("refusal_category"),
                             "refusal_reason": a5.get("refusal_reason"), "answer": a5.get("answer"),
                             "evidence_count": len(a5.get("evidence") or [])},
    }, del_ms + ms5)

    # 6) 恢复演示数据（重新入库真实文档，供现场演示直接使用）
    t0 = time.time()
    with SAMPLE.open("rb") as fh:
        r2 = httpx.post(f"{API}/documents/upload", files={"files": (SAMPLE.name, fh)}, data={"year": "2024"}, timeout=120)
    d2, ready_ms2 = poll_ready(DOC_NAME)
    a6, ms6 = ask(q1)
    rec("7_恢复演示数据", {
        "doc_id": d2["id"], "status": d2["status"], "chunk_count": d2["chunk_count"],
        "fastgpt_pushed": d2["meta"].get("fastgpt_pushed"), "ready_ms": ready_ms2,
        "recheck_question": q1, "recheck_refused": a6.get("refused"), "recheck_answer": a6.get("answer"),
        "recheck_citations": len(a6.get("citations") or []),
    }, round((time.time() - t0) * 1000))

    total_s = round(time.time() - t_all, 1)
    OUT.write_text(json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"), "api_base": API,
                               "total_secs": total_s, "steps": steps}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE total", total_s, "s ->", OUT)


if __name__ == "__main__":
    main()
