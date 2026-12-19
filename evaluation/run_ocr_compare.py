"""OCR 引擎对比：RapidOCR 1.2.3（PP-OCRv3 ONNX，当前默认） vs PaddleOCR 3.8.0（PP-OCRv6 medium CPU，带预处理）。
样本：真实文档 5 张图 + B 档 6 张海报图；逐图记录识别文本、置信度、关键数字/信息命中率、耗时。
原始结果：evaluation/results/ocr_compare.json
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
OUT = ROOT / "evaluation/results/ocr_compare.json"
TMP_MANIFEST = ROOT / "evaluation/results/_paddle_manifest.json"
TMP_OUT = ROOT / "evaluation/results/_paddle_out.json"

IMG_DIR = ROOT / "backend/data/images"
B_DIR = ROOT / "evaluation/b_variants"
GT = json.loads((ROOT / "evaluation/b_variants_ground_truth.json").read_text(encoding="utf-8"))

FW = {ord(c): ord(d) for c, d in zip("０１２３４５６７８９＋－．，％：；（）＊／", "0123456789+-.,%:;()*/")}


def norm(s: str) -> str:
    s = (s or "").translate(FW)
    return re.sub(r"\s+", "", s).lower()


samples = [
    {"id": "real_img1_入学纪念礼包", "path": str(IMG_DIR / "doc_76242f3ea53249fb_1.jpeg"),
     "keys": ["手绘公交地铁卡", "时之韵", "100元", "350元"], "note": "真实文档内嵌海报（高置信 0.783）"},
    {"id": "real_img2_会员权益logo墙", "path": str(IMG_DIR / "doc_76242f3ea53249fb_2.png"),
     "keys": ["bilibili", "知乎", "美团", "京东"], "note": "真实文档内嵌 logo 墙（低置信 0.662）"},
    {"id": "real_img3_2018公寓用品配置表", "path": str(IMG_DIR / "doc_76242f3ea53249fb_3.png"),
     "keys": ["200*150GM", "195*85CM", "200*150CM", "2.0公斤", "2.5Kg/条"], "note": "真实文档内嵌表格图（小字规格重点；原图本身印的就是 200*150GM）"},
    {"id": "real_img4_教学机构学院名单", "path": str(IMG_DIR / "doc_76242f3ea53249fb_4.png"),
     "keys": ["数字商务学院", "会计与审计学院", "体育学院", "物联网与智能工程学院"], "note": "真实文档内嵌院系名单（0.808）"},
    {"id": "real_img5_示例曲目简谱", "path": str(IMG_DIR / "doc_76242f3ea53249fb_5.jpeg"),
     "keys": ["示例示例曲目", "李孝侯"], "note": "真实文档内嵌示例曲目简谱（低置信 0.644）"},
]
for gt in GT:
    f = gt["fields"]
    if gt["format"] == "docx_poster":
        # DOCX 内嵌海报：只含「新生礼包规则」三要素
        fp = B_DIR / f"_poster_{gt['school']}_{gt['year']}.png"
        samples.append({"id": f"B内嵌海报_{gt['school']}_{gt['year']}", "path": str(fp),
                        "keys": [f["gift_gb"], f["gift_days"], f["deadline"]],
                        "note": f"B 档 DOCX 内嵌海报（{gt['school']} {gt['year']}，合成图）"})
    elif gt["format"] == "image_poster":
        fp = B_DIR / gt["file"]
        samples.append({"id": f"B资费海报_{gt['school']}_{gt['year']}", "path": str(fp),
                        "keys": [f["fee_5g"], f["fee_5gplus"], f["gift_gb"], f["gift_days"], f["minutes"], f["deadline"]],
                        "note": f"B 档独立资费海报（{gt['school']} {gt['year']}，合成图）"})

keys_total = sum(len(s["keys"]) for s in samples)

# ---------------- A) RapidOCR（当前默认，无预处理） ----------------
from app.services.ocr import ocr_image_bytes  # noqa: E402

# 预热
try:
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (60, 30), "white").save(buf, format="PNG")
    ocr_image_bytes(buf.getvalue())
except Exception as e:
    print("warmup warn", e)
rapid_rows = []
for s in samples:
    raw = Path(s["path"]).read_bytes()
    t0 = time.perf_counter()
    res = ocr_image_bytes(raw)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    text = res.text
    ntext = norm(text)
    hits = [k for k in s["keys"] if norm(k) in ntext]
    miss = [k for k in s["keys"] if norm(k) not in ntext]
    rapid_rows.append({"id": s["id"], "path": s["path"], "engine": "rapidocr-onnxruntime 1.2.3 (PP-OCRv3 det/rec ONNX, 无预处理)",
                       "ms": ms, "lines": len(res.lines), "avg_conf": res.avg_conf, "min_conf": res.min_conf,
                       "key_hits": hits, "key_miss": miss, "keys_ok": len(hits), "keys_total": len(s["keys"]),
                       "text": text, "lines_detail": [{"text": l.text, "score": round(l.score, 4)} for l in res.lines]})
    print(f"[rapid] {s['id']} {ms}ms keys {len(hits)}/{len(s['keys'])} miss={miss}")

# ---------------- B) PaddleOCR 3.8.0 PP-OCRv6 medium + 预处理 ----------------
TMP_MANIFEST.write_text(json.dumps([{"id": s["id"], "path": s["path"]} for s in samples], ensure_ascii=False), encoding="utf-8")
env = dict(os.environ)
env.update({"FLAGS_use_mkldnn": "0", "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True", "GLOG_minloglevel": "2"})
t0 = time.perf_counter()
with open(ROOT / "evaluation/results/_paddle_worker.log", "w", encoding="utf-8") as logf:
    p = subprocess.run([str(ROOT / "backend/.venv-paddle/Scripts/python.exe"), str(ROOT / "evaluation/paddle_ocr_worker.py"),
                        str(TMP_MANIFEST), str(TMP_OUT)], stdout=logf, stderr=subprocess.STDOUT, env=env, timeout=1500)
worker_wall = round(time.perf_counter() - t0, 1)
print("paddle worker exit", p.returncode, "wall", worker_wall)
paddle_data = json.loads(TMP_OUT.read_text(encoding="utf-8")) if TMP_OUT.exists() else {"results": []}
paddle_rows = []
for s, r in zip(samples, paddle_data.get("results", [])):
    if r.get("error"):
        paddle_rows.append({"id": s["id"], "error": r["error"]})
        continue
    ntext = norm(r.get("text", ""))
    hits = [k for k in s["keys"] if norm(k) in ntext]
    miss = [k for k in s["keys"] if norm(k) not in ntext]
    paddle_rows.append({"id": s["id"], "path": s["path"], "engine": r.get("engine"), "preprocess_ms": r.get("preprocess_ms"),
                        "predict_ms": r.get("predict_ms"), "ms": r.get("total_ms"), "lines": len(r.get("lines", [])),
                        "avg_conf": r.get("avg_conf"), "min_conf": r.get("min_conf"), "key_hits": hits, "key_miss": miss,
                        "keys_ok": len(hits), "keys_total": len(s["keys"]), "text": r.get("text"), "lines_detail": r.get("lines", [])})

# ---------------- 汇总 ----------------
def total(rows, field):
    return sum((r.get(field) or 0) for r in rows if "keys_ok" in r)

summary = {
    "rapid": {"keys_ok": total(rapid_rows, "keys_ok"), "keys_total": keys_total,
              "avg_ms": round(sum(r["ms"] for r in rapid_rows) / len(rapid_rows), 1),
              "avg_conf": round(sum(r["avg_conf"] for r in rapid_rows) / len(rapid_rows), 4)},
    "paddle": {"keys_ok": total(paddle_rows, "keys_ok"), "keys_total": keys_total,
               "avg_ms": round(sum(r["ms"] for r in paddle_rows if "ms" in r) / max(1, len([r for r in paddle_rows if "ms" in r])), 1),
               "avg_predict_ms": round(sum(r["predict_ms"] for r in paddle_rows if "predict_ms" in r) / max(1, len([r for r in paddle_rows if "predict_ms" in r])), 1),
               "avg_preprocess_ms": round(sum(r["preprocess_ms"] for r in paddle_rows if "preprocess_ms" in r) / max(1, len([r for r in paddle_rows if "preprocess_ms" in r])), 1),
               "avg_conf": round(sum(r["avg_conf"] for r in paddle_rows if "avg_conf" in r) / max(1, len([r for r in paddle_rows if "avg_conf" in r])), 4),
               "init_ms": paddle_data.get("init_ms"), "worker_wall_s": worker_wall, "worker_exit": p.returncode},
}
comp = []
for s, a, b in zip(samples, rapid_rows, paddle_rows):
    comp.append({"id": s["id"], "note": s["note"], "keys": s["keys"],
                 "rapid": {"keys_ok": a["keys_ok"], "key_miss": a["key_miss"], "ms": a["ms"], "avg_conf": a["avg_conf"], "lines": a["lines"]},
                 "paddle": {"keys_ok": b.get("keys_ok"), "key_miss": b.get("key_miss"), "ms": b.get("ms"), "predict_ms": b.get("predict_ms"),
                            "preprocess_ms": b.get("preprocess_ms"), "avg_conf": b.get("avg_conf"), "lines": b.get("lines"), "error": b.get("error")}})
OUT.write_text(json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"),
                           "samples": [{"id": s["id"], "path": s["path"], "keys": s["keys"], "note": s["note"]} for s in samples],
                           "summary": summary, "comparison": comp,
                           "rapid_results": rapid_rows, "paddle_results": paddle_rows}, ensure_ascii=False, indent=1), encoding="utf-8")
print("SUMMARY", json.dumps(summary, ensure_ascii=False))
for c in comp:
    print(c["id"], "| rapid", c["rapid"]["keys_ok"], "/", len(c["keys"]), c["rapid"]["ms"], "ms", c["rapid"]["avg_conf"],
          "| paddle", c["paddle"]["keys_ok"], "/", len(c["keys"]), c["paddle"].get("ms"), "ms", c["paddle"].get("avg_conf"))
