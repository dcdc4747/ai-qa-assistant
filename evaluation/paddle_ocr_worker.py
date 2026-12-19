"""PaddleOCR 3.8.0 (PP-OCRv6 medium) + 图像预处理 worker。
用法：python paddle_ocr_worker.py <manifest.json> <out.json>
manifest: [{"id","path"}...]；预处理：放大(LANCZOS, 短边目标≥1000)、去噪(fastNlMeans)、CLAHE 对比度增强 + unsharp 锐化。
CPU 环境变量：FLAGS_use_mkldnn=0（本机 oneDNN 与 PIR 不兼容，关闭后 CPU 正常推理）。
"""
from __future__ import annotations

import json
import os
import sys
import time

os.environ.setdefault("FLAGS_use_mkldnn", "0")
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
os.environ.setdefault("GLOG_minloglevel", "2")

import cv2  # noqa: E402
import numpy as np  # noqa: E402


def preprocess(img: np.ndarray) -> tuple[np.ndarray, float]:
    t0 = time.perf_counter()
    h, w = img.shape[:2]
    short = min(h, w)
    scale = 1.0
    if short < 800:
        scale = min(3.0, max(2.0, 1000.0 / short))
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_LANCZOS4)
    # 去噪（彩色非局部均值，强度温和以免抹掉小字笔画）
    den = cv2.fastNlMeansDenoisingColored(img, None, 3, 3, 7, 21)
    # 对比度增强：LAB 的 L 通道 CLAHE
    lab = cv2.cvtColor(den, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l2 = clahe.apply(l)
    out = cv2.cvtColor(cv2.merge([l2, a, b]), cv2.COLOR_LAB2BGR)
    # 轻量 unsharp 锐化
    blur = cv2.GaussianBlur(out, (0, 0), 1.2)
    out = cv2.addWeighted(out, 1.5, blur, -0.5, 0)
    return out, round((time.perf_counter() - t0) * 1000, 1)


def main() -> None:
    manifest = json.load(open(sys.argv[1], encoding="utf-8"))
    out_path = sys.argv[2]
    from paddleocr import PaddleOCR

    t_init = time.perf_counter()
    ocr = PaddleOCR(
        lang="ch",
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_det_limit_side_len=1600,
        text_det_limit_type="max",
        enable_mkldnn=False,  # 本机 oneDNN 与 PIR 不兼容，显式关闭
    )
    init_ms = round((time.perf_counter() - t_init) * 1000, 1)
    results = []
    for i, item in enumerate(manifest, start=1):
        path = item["path"]
        raw = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if raw is None:
            results.append({"id": item["id"], "error": "无法读取图片"})
            continue
        proc, pre_ms = preprocess(raw)
        t0 = time.perf_counter()
        res = ocr.predict(proc)
        pred_ms = round((time.perf_counter() - t0) * 1000, 1)
        r = res[0] if res else {}
        texts = list(r.get("rec_texts", [])) if r else []
        scores = [round(float(s), 4) for s in (r.get("rec_scores", []) if r else [])]
        lines = [{"text": t, "score": s} for t, s in zip(texts, scores) if str(t).strip()]
        results.append({
            "id": item["id"], "path": path, "engine": "paddleocr-3.8.0/PP-OCRv6_medium(CPU, mkldnn off)",
            "preprocess": {"scale": "短边<800 时放大到≥1000(LANCZOS4)", "denoise": "fastNlMeansDenoisingColored(3,3,7,21)",
                           "contrast": "CLAHE(clip=2.0, 8x8) on L", "sharpen": "unsharp(1.5,-0.5,sigma1.2)"},
            "preprocess_ms": pre_ms, "predict_ms": pred_ms, "total_ms": round(pre_ms + pred_ms, 1),
            "image_size_after": [int(proc.shape[1]), int(proc.shape[0])],
            "lines": lines, "avg_conf": round(sum(l["score"] for l in lines) / len(lines), 4) if lines else 0.0,
            "min_conf": round(min((l["score"] for l in lines), default=0.0), 4), "text": "\n".join(l["text"] for l in lines),
        })
        print(f"[{i}/{len(manifest)}] {item['id']} pre={pre_ms}ms pred={pred_ms}ms lines={len(lines)}", flush=True)
    json.dump({"engine": "paddleocr-3.8.0 PP-OCRv6_medium", "init_ms": init_ms, "results": results},
              open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
