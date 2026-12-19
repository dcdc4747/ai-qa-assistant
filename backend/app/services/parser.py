"""文档解析：DOCX / PDF / 图片 / TXT / MD → 结构化块（文本、表格、OCR 文本）。

优化要点（2026-12-20）：
- PDF 自适应页面分诊（A 可靠文本 / B 文本+表格 / C 扫描 / D 混合图文 / E 低信息 / U 不确定）：
  先低成本扫描（文本层、异常字符、图片覆盖率、矢量绘图、分栏/列对齐信号），再决定是否进入
  find_tables 深度表格解析、是否整页/区域 OCR；每页记录分诊日志；不因 len(text) 小就直接 OCR。
- DOCX 内嵌图片：先收集图片与位置，再经 OCR 进程池有界并发推理，最后按原始顺序回填，保留上下文。
- 旧版 .doc：优先使用常驻 LibreOffice 转换容器（每份独立工作目录 + 独立 UserInstallation profile），
  失败回退独立 docker run；转换产物做存在性/可读性校验，失败明确报错不假解析。
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


class UnsupportedFormatError(Exception):
    pass


@dataclass
class Block:
    kind: str  # text | table | ocr
    text: str = ""
    rows: list[list[str]] = field(default_factory=list)
    page: int = 0
    section: str = ""
    image_path: str = ""
    ocr_conf: float | None = None
    ocr_min_conf: float | None = None
    meta: dict = field(default_factory=dict)


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
TEXT_EXTS = {".txt", ".md", ".markdown", ".csv"}
UNSUPPORTED_EXTS = {".doc", ".ppt", ".xls", ".wps", ".et", ".dps"}
SUPPORTED_EXTS = {".docx", ".pdf"} | IMAGE_EXTS | TEXT_EXTS


def rows_to_markdown(rows: list[list[str]]) -> str:
    """把二维表转成 markdown 表格；首行作表头。"""
    cleaned: list[list[str]] = []
    for r in rows:
        cells = [" ".join(str(c or "").split()) for c in r]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return ""
    ncol = max(len(r) for r in cleaned)
    cleaned = [r + [""] * (ncol - len(r)) for r in cleaned]
    header = cleaned[0]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * ncol) + " |"]
    for r in cleaned[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


# ------------------------------ 解析上下文与 OCR 调用 ------------------------------
def new_ctx(**kw) -> dict:
    ctx = {
        "conversion_ms": 0.0, "triage_ms": 0.0, "parsing_ms": 0.0, "table_ms": 0.0, "ocr_ms": 0.0,
        "page_count": 0, "ocr_page_count": 0, "table_page_count": 0, "ocr_image_count": 0,
        "triage_pages": [], "conversion_detail": {}, "triage_summary": {},
        "find_tables_calls": 0, "pdf_renders": 0,
    }
    ctx.update(kw)
    return ctx


def _ctx_add(ctx: dict | None, key: str, value) -> None:
    if ctx is None:
        return
    if isinstance(value, (int, float)) and isinstance(ctx.get(key), (int, float)):
        ctx[key] = ctx.get(key, 0) + value
    else:
        ctx[key] = value


def _ocr_bytes_with_ctx(image_bytes: bytes, ctx: dict | None = None, meta: dict | None = None):
    """调用 OCR：优先使用有界 OCR 进程池；失败显式抛出。返回 (text, avg_conf, min_conf, elapsed_ms)。"""
    from . import ocr as ocr_mod

    t0 = time.time()
    s = None
    try:
        from ..config import get_settings

        s = get_settings()
    except Exception:  # noqa: BLE001
        pass
    use_pool = bool(s.ingest_pipeline_enabled) if s is not None else False
    if use_pool:
        pool = ocr_mod.get_ocr_pool()
        fut = pool.submit(image_bytes, meta=meta or {})
        res = fut.result(timeout=900)
        if not res.get("ok"):
            raise RuntimeError(f"OCR 失败: {res.get('error')}")
        lines = res.get("lines") or []
        text = "\n".join(str(t) for t, _ in lines if str(t).strip())
        scores = [float(sc) for t, sc in lines if str(t).strip()]
        avg = round(sum(scores) / len(scores), 4) if scores else 0.0
        mn = round(min(scores), 4) if scores else 0.0
        infer_ms = float(res.get("elapsed_ms") or 0.0)
        wall_ms = (time.time() - t0) * 1000
        _ctx_add(ctx, "ocr_ms", infer_ms)
        if ctx is not None:
            ctx["ocr_queue_wait_ms"] = float(ctx.get("ocr_queue_wait_ms") or 0) + max(0.0, wall_ms - infer_ms)
            ctx["ocr_image_count"] = int(ctx.get("ocr_image_count") or 0) + 1
        return text, avg, mn, infer_ms
    res = ocr_mod.ocr_image_bytes(image_bytes)
    elapsed = (time.time() - t0) * 1000
    _ctx_add(ctx, "ocr_ms", elapsed)
    if ctx is not None:
        ctx["ocr_image_count"] = int(ctx.get("ocr_image_count") or 0) + 1
    return res.text, res.avg_conf, res.min_conf, elapsed


# ------------------------------ DOCX ------------------------------
def parse_docx(path: Path, images_dir: Path, doc_id: str, ctx: dict | None = None) -> list[Block]:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    t_start = time.time()
    images_dir.mkdir(parents=True, exist_ok=True)
    doc = Document(str(path))
    items: list[tuple] = []  # ("block", Block) | ("image", fut, out_path, section, img_seq)
    section = ""
    img_seq = 0
    seen_rids: set[str] = set()

    def collect_images(par_el) -> None:
        nonlocal img_seq
        blips = par_el.findall(".//" + qn("a:blip"))
        for blip in blips:
            rid = blip.get(qn("r:embed"))
            if not rid or rid in seen_rids:
                continue
            seen_rids.add(rid)
            part = doc.part.related_parts.get(rid)
            if part is None or not hasattr(part, "blob"):
                continue
            ext = Path(str(part.partname)).suffix.lower() or ".png"
            img_seq += 1
            out = images_dir / f"{doc_id}_{img_seq}{ext}"
            out.write_bytes(part.blob)
            fut = None
            try:
                from . import ocr as ocr_mod

                s = None
                try:
                    from ..config import get_settings

                    s = get_settings()
                except Exception:  # noqa: BLE001
                    pass
                if s is not None and s.ingest_pipeline_enabled:
                    fut = ocr_mod.get_ocr_pool().submit(part.blob, meta={"doc_id": doc_id, "image_index": img_seq})
                else:
                    fut = None
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"DOCX 内嵌图片 OCR 提交失败: {exc}") from exc
            items.append(("image", fut, out, section, img_seq, part.blob))

    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            txt = p.text.strip()
            style = (p.style.name if p.style is not None else "") or ""
            if txt and style.lower().startswith("heading"):
                section = txt
                items.append(("block", Block(kind="text", text=txt, section=section, meta={"heading": True})))
            elif txt:
                items.append(("block", Block(kind="text", text=txt, section=section)))
            collect_images(child)
        elif tag == "tbl":
            t = Table(child, doc)
            rows = [[cell.text.strip() for cell in row.cells] for row in t.rows]
            md = rows_to_markdown(rows)
            if md:
                items.append(("block", Block(kind="table", text=md, rows=rows, page=0, section=section,
                                             meta={"rows": len(rows), "cols": max(len(r) for r in rows)})))
    blocks: list[Block] = []
    for it in items:
        if it[0] == "block":
            blocks.append(it[1])
            continue
        _, fut, out, sec, seq, blob = it
        t0 = time.time()
        try:
            if fut is not None:
                res = fut.result(timeout=900)
                if not res.get("ok"):
                    raise RuntimeError(f"OCR 失败: {res.get('error')}")
                lines = res.get("lines") or []
                text = "\n".join(str(t) for t, _ in lines if str(t).strip())
                scores = [float(sc) for t, sc in lines if str(t).strip()]
                avg = round(sum(scores) / len(scores), 4) if scores else 0.0
                mn = round(min(scores), 4) if scores else 0.0
            else:
                from . import ocr as ocr_mod

                r = ocr_mod.ocr_image_bytes(blob)
                text, avg, mn = r.text, r.avg_conf, r.min_conf
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"DOCX 内嵌图片 OCR 失败: {exc}") from exc
        elapsed = (time.time() - t0) * 1000
        _ctx_add(ctx, "ocr_ms", elapsed)
        if ctx is not None:
            ctx["ocr_image_count"] = int(ctx.get("ocr_image_count") or 0) + 1
        if text.strip():
            blocks.append(Block(kind="ocr", text=text, page=0, section=sec, image_path=str(out),
                                ocr_conf=avg, ocr_min_conf=mn,
                                meta={"source": "docx-inline-image", "image_index": seq}))
    if ctx is not None:
        ctx["parsing_ms"] = max(0.0, (time.time() - t_start) * 1000 - float(ctx.get("ocr_ms", 0)))
    return blocks


# ------------------------------ PDF 页面分诊 ------------------------------
_BAD_CHARS = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _text_quality(text: str) -> dict:
    compact = re.sub(r"\s+", "", text or "")
    n = len(compact)
    if n == 0:
        return {"chars": 0, "bad_ratio": 0.0, "valid_ratio": 0.0}
    bad = len(_BAD_CHARS.findall(compact))
    valid = sum(1 for ch in compact if ch.isalnum() or "\u4e00" <= ch <= "\u9fff" or ch in "，。、；：（）《》“”‘’！？—…·.,;:()[]%+-/&@#")
    return {"chars": n, "bad_ratio": round(bad / n, 4), "valid_ratio": round(valid / n, 4)}


def _image_region_has_text(png_bytes: bytes) -> tuple[bool, dict]:
    """低成本判断图片区域是否可能含文字（连通域尺寸/数量特征），避免对纯照片/装饰图做昂贵 OCR。

    保守策略：看起来像文字（大量高度相近的小连通域）→ 返回 True 走 OCR；不确定/异常 → 返回 True（宁可多 OCR 不漏文字）。
    """
    try:
        import cv2
        import numpy as np
        from PIL import Image

        img = Image.open(io.BytesIO(png_bytes)).convert("L")
        max_dim = 900
        if max(img.size) > max_dim:
            scale = max_dim / max(img.size)
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
        arr = np.array(img)
        if arr.size == 0:
            return False, {"reason": "empty"}
        thr, bw = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        # 轻微膨胀使字符笔画连通
        kernel = np.ones((3, 3), np.uint8)
        bw = cv2.dilate(bw, kernel, iterations=1)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(bw, 8)
        H, W = arr.shape[:2]
        text_like = 0
        heights = []
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if area < 6 or h < 5 or h > max(40, int(H * 0.12)) or w < 3 or w > int(W * 0.9):
                continue
            aspect = w / max(1.0, h)
            if 0.08 <= aspect <= 15 and area / max(1.0, w * h) > 0.08:
                text_like += 1
                heights.append(h)
        dark_ratio = float((arr < 128).mean())
        sig = {"components": int(n - 1), "text_like": text_like, "dark_ratio": round(dark_ratio, 4),
               "thr": float(thr)}
        if dark_ratio < 0.005:
            return False, {**sig, "reason": "nearly_blank"}
        # 仅对"文字组件数量较多"的图片区域执行 OCR（大段文字截图/表格图片）；图表标注/照片等少量文字组件跳过并记录
        if text_like >= 32:
            return True, {**sig, "reason": "strong_text_components"}
        if text_like >= 18 and dark_ratio < 0.12:
            return True, {**sig, "reason": "moderate_text_components"}
        return False, {**sig, "reason": "few_text_components_skipped"}
    except Exception as exc:  # noqa: BLE001
        return True, {"reason": f"heuristic_error:{str(exc)[:80]}", "uncertain": True}


def _table_candidate(page, text: str, drawings: list | None = None) -> tuple[bool, list[str]]:
    """表格候选判定（低成本，尽量不漏真实表格、尽量少误触发 find_tables）：

    信号：① 矢量绘图里的细横线+细竖线网格（真实表格边框）；② 文本列对齐（词坐标 gap 跨行复现，无边框表格）；
    ③ markdown/制表符痕迹。仅对候选页调用 find_tables 深度解析。
    """
    from ..config import get_settings

    s = get_settings()
    reasons: list[str] = []
    if any(k in (text or "") for k in ("|---", "| ---", "|:--", "──")):
        reasons.append("table_artifacts")
    dr = drawings or []
    thin_h = thin_v = 0
    for x in dr:
        for it in x.get("items", []) or []:
            try:
                k = it[0]
                if k == "l":
                    p1, p2 = it[1], it[2]
                    dx = abs(p2.x - p1.x)
                    dy = abs(p2.y - p1.y)
                    if dy <= 1.2 and dx >= 20:
                        thin_h += 1
                    elif dx <= 1.2 and dy >= 8:
                        thin_v += 1
                # 注：'re' 矩形多为文本框/底纹/装饰框（如整行高亮框），不作为表格网格信号，避免误触发 find_tables
            except Exception:  # noqa: BLE001
                continue
    if thin_h >= 2 and thin_v >= 2:
        reasons.append(f"grid_lines(h={thin_h},v={thin_v})")
    if not reasons:
        try:
            words = page.get_text("words") or []
            by_line: dict[tuple, list] = {}
            for w in words:
                if len(w) < 8:
                    continue
                if not str(w[4]).strip():
                    continue
                by_line.setdefault((w[5], w[6]), []).append((float(w[0]), float(w[2])))
            multi_gap_lines = 0
            gap_lines = 0
            anchors: dict[int, int] = {}
            for _, ws in by_line.items():
                ws.sort()
                if len(ws) < 3:
                    continue
                gaps = []
                for i in range(1, len(ws)):
                    gap = ws[i][0] - ws[i - 1][1]
                    if gap > 24:
                        gaps.append(ws[i][0])
                if len(gaps) >= 2:
                    multi_gap_lines += 1
                if gaps:
                    gap_lines += 1
                    for g in gaps:
                        key = int(round(g / 20.0))
                        anchors[key] = anchors.get(key, 0) + 1
            recurring = [k for k, v in anchors.items() if v >= 2]
            if (multi_gap_lines >= 2 and len(recurring) >= 1) or (gap_lines >= 3 and len(recurring) >= 2):
                reasons.append(f"aligned_columns(multi={multi_gap_lines},gaps={gap_lines},anchors={len(recurring)})")
        except Exception:  # noqa: BLE001
            pass
    return bool(reasons), reasons


def _pixmap_blank(png_bytes: bytes) -> bool:
    """快速判断渲染图是否近似空白页（避免对空白扫描页做昂贵 OCR）。"""
    try:
        from PIL import Image, ImageStat

        img = Image.open(io.BytesIO(png_bytes)).convert("L")
        img.thumbnail((96, 96))
        stat = ImageStat.Stat(img)
        mean, std = stat.mean[0], stat.stddev[0]
        return std < 3.0 and (mean > 245 or mean < 10)
    except Exception:  # noqa: BLE001
        return False


def _render_png(page, dpi: int, bbox=None) -> bytes:
    import pymupdf

    try:
        if bbox is not None:
            clip = pymupdf.Rect(bbox)
            prect = page.rect
            clip = clip & prect  # 裁剪到页面范围内，避免越界尺寸导致渲染异常
            if clip.is_empty or clip.width < 8 or clip.height < 8:
                return b""
            pix = page.get_pixmap(dpi=dpi, clip=clip)
        else:
            pix = page.get_pixmap(dpi=dpi)
        return pix.tobytes("png")
    except Exception as exc:  # noqa: BLE001
        log.warning("PDF 区域渲染失败（已跳过该区域）: %s", exc)
        return b""


def _ocr_png_blocks(png: bytes, pno: int, images_dir: Path, doc_id: str, ctx: dict | None,
                    img_seq_box: list[int], source: str) -> list[Block]:
    img_seq_box[0] += 1
    out = images_dir / f"{doc_id}_p{pno}_{img_seq_box[0]}.png"
    out.write_bytes(png)
    if _pixmap_blank(png):
        return []
    text, avg, mn, elapsed = _ocr_bytes_with_ctx(png, ctx, meta={"doc_id": doc_id, "page": pno, "source": source})
    if ctx is not None:
        ctx["ocr_page_count"] = int(ctx.get("ocr_page_count") or 0) + 1
    if not text.strip():
        return []
    return [Block(kind="ocr", text=text, page=pno, image_path=str(out), ocr_conf=avg, ocr_min_conf=mn,
                  meta={"source": source, "page": pno, "ocr_ms": round(elapsed, 1)})]


def _ocr_page_blocks(page, pno: int, images_dir: Path, doc_id: str, ctx: dict | None,
                     dpi: int, img_seq_box: list[int], source: str = "pdf-page-render",
                     bbox=None) -> list[Block]:
    if ctx is not None:
        ctx["pdf_renders"] = int(ctx.get("pdf_renders") or 0) + 1
    if bbox is not None:
        import pymupdf

        clip = pymupdf.Rect(bbox)
        if clip.is_empty or clip.width < 20 or clip.height < 20:
            return []
    png = _render_png(page, dpi, bbox)
    if not png:
        return []
    return _ocr_png_blocks(png, pno, images_dir, doc_id, ctx, img_seq_box, source)


def parse_pdf(path: Path, images_dir: Path, doc_id: str, ocr_text_threshold: int | None = None,
              ctx: dict | None = None) -> list[Block]:
    import pymupdf

    from ..config import get_settings

    s = get_settings()
    t_start = time.time()
    images_dir.mkdir(parents=True, exist_ok=True)
    blocks: list[Block] = []
    doc = pymupdf.open(str(path))
    img_seq_box = [0]
    scan_layer_verified: bool | None = None  # 整页扫描图 + 文本层：抽样 OCR 验证文本层是否覆盖图片文字
    images_skipped_nontext = 0
    try:
        page_total = len(doc)
        if ctx is not None:
            ctx["page_count"] = page_total
        triage_ms_total = 0.0
        table_ms_total = 0.0
        parsing_ms_total = 0.0
        route_counts: dict[str, int] = {}
        page_blocks_map: dict[int, list[Block]] = {}
        triage_by_page: dict[int, dict] = {}
        pending_c: list[dict] = []
        c_window = max(2, int(getattr(s, "ingest_ocr_processes", 4)))
        from .ocr import get_ocr_pool as _get_pool

        def _drain_c_page() -> None:
            ent = pending_c.pop(0)
            pno_i = ent["pno"]
            tri = ent["triage"]
            fut = ent["fut"]
            res = fut.result(timeout=1500)
            if not res.get("ok"):
                raise RuntimeError(f"OCR 失败: {res.get('error')}")
            lines = res.get("lines") or []
            text_i = "\n".join(str(t) for t, _ in lines if str(t).strip())
            scores = [float(sc) for t, sc in lines if str(t).strip()]
            avg = round(sum(scores) / len(scores), 4) if scores else 0.0
            mn = round(min(scores), 4) if scores else 0.0
            infer = float(res.get("elapsed_ms") or 0)
            wall = (time.time() - ent["t0"]) * 1000
            if ctx is not None:
                ctx["ocr_ms"] = float(ctx.get("ocr_ms") or 0) + infer
                ctx["ocr_queue_wait_ms"] = float(ctx.get("ocr_queue_wait_ms") or 0) + max(0.0, wall - infer)
                ctx["ocr_image_count"] = int(ctx.get("ocr_image_count") or 0) + 1
                ctx["ocr_page_count"] = int(ctx.get("ocr_page_count") or 0) + 1
            bl: list[Block] = []
            if text_i.strip():
                bl = [Block(kind="ocr", text=text_i, page=pno_i, image_path=ent["out"], ocr_conf=avg,
                            ocr_min_conf=mn, meta={"source": "pdf-page-render", "page": pno_i,
                                                   "ocr_ms": round(infer, 1)})]
            tri["ocr_executed"] = True
            tri["result"] = f"blocks={len(bl)}"
            tri["elapsed_ms"] = round((time.time() - tri.pop("_t_start", time.time())) * 1000, 1)
            tri["ocr_ms"] = round(infer, 1)
            tri.pop("_t_start", None)
            page_blocks_map[pno_i] = bl
            triage_by_page[pno_i] = tri

        for pno, page in enumerate(doc, start=1):
            while len(pending_c) >= c_window:
                _drain_c_page()
            # ---------- 低成本预扫描与分诊 ----------
            t_tr = time.time()
            try:
                text = (page.get_text("text") or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            q = _text_quality(text)
            chars, bad_ratio, valid_ratio = q["chars"], q["bad_ratio"], q["valid_ratio"]
            try:
                drawings = page.get_drawings() or []
            except Exception:  # noqa: BLE001
                drawings = []
            drawings_count = len(drawings)
            image_boxes: list[tuple] = []
            image_area = 0.0
            page_area = 1.0
            try:
                prect = page.rect
                page_area = max(1.0, float(prect.width * prect.height))
                for info in page.get_image_info() or []:
                    bbox = info.get("bbox")
                    if not bbox:
                        continue
                    w = max(0.0, bbox[2] - bbox[0])
                    h = max(0.0, bbox[3] - bbox[1])
                    if w * h <= 0:
                        continue
                    image_boxes.append(bbox)
                    image_area += w * h
                image_area_ratio = min(1.0, image_area / page_area)
            except Exception:  # noqa: BLE001
                image_area_ratio = 0.0
            table_cand, table_reasons = (False, [])
            if s.triage_enabled:
                table_cand, table_reasons = _table_candidate(page, text, drawings)

            signals = {"chars": chars, "bad_ratio": bad_ratio, "valid_ratio": valid_ratio,
                       "drawings": drawings_count, "image_count": len(image_boxes),
                       "image_area_ratio": round(image_area_ratio, 3),
                       "table_candidate": table_cand, "table_reasons": table_reasons}
            score = 0.5
            reason = ""
            fullpage_scan = bool(image_boxes and image_area_ratio >= 0.85)
            reliable_text = chars >= s.triage_text_min_chars and bad_ratio <= s.triage_bad_ratio_max and valid_ratio >= 0.5
            if not s.triage_enabled:
                route = "A" if chars >= (ocr_text_threshold or s.triage_text_min_chars) else "C"
                reason = "triage disabled"
                score = 0.9
            elif reliable_text:
                if fullpage_scan and chars >= 100 and valid_ratio >= 0.8:
                    # 整页扫描图 + 可靠文本层（常见于扫描件带 OCR 文本层）：抽样验证一次，避免每页重复 OCR
                    if scan_layer_verified is True:
                        route = "B" if table_cand else "A"
                        reason = "整页扫描图+可靠文本层（已抽样验证文本层覆盖图片文字，免重复 OCR）"
                        score = 0.95
                        signals["scan_layer_verified"] = "skip_ocr"
                    elif scan_layer_verified is False:
                        route = "D"
                        reason = "整页扫描图+文本层，但抽样显示文本层不足（整页 OCR）"
                        score = 0.85
                        signals["scan_layer_verified"] = "needs_ocr"
                    else:
                        route = "D"
                        reason = "整页扫描图+可靠文本层，首次抽样 OCR 验证文本层覆盖度"
                        score = 0.85
                        signals["scan_layer_verified"] = "sample_check"
                elif image_boxes and image_area_ratio >= (0.005 if pno <= 2 else s.triage_image_area_min):
                    route = "D"
                    reason = "可靠文本层 + 存在含文字风险图片区域（文本+图片 OCR）"
                    score = 0.88
                elif table_cand:
                    route = "B"
                    reason = "可靠文本层 + 表格候选（文本+表格深解析）"
                    score = 0.95
                else:
                    route = "A"
                    reason = "可靠文本层，无图片文字风险与表格候选（免整页 OCR/免表格深解析）"
                    score = 0.99
            elif chars >= 15 and bad_ratio <= 0.1 and valid_ratio >= 0.4 and not image_boxes:
                route = "B" if table_cand else "A"
                reason = "短文本但编码正常、无图片区域（不因 len(text)<40 误判扫描页）"
                score = 0.92
            elif chars < 15 and not image_boxes and drawings_count == 0:
                route = "E"
                reason = "无文本层、无图片、无矢量绘图（空白/装饰页候选，保留页面记录）"
                score = 0.95
            else:
                route = "C" if chars < 15 else "U"
                reason = "缺少可靠文本层（扫描页）或信号冲突（不确定页）→ 渲染/OCR fallback"
                score = 0.9 if route == "C" else 0.6
            triage_ms_total += (time.time() - t_tr) * 1000
            triage_executed = {"page": pno, "route": route, "score": score, "signals": signals, "reason": reason,
                               "ocr_executed": False, "table_executed": False, "fallback": False,
                               "result": "", "manual_review": "", "elapsed_ms": round((time.time() - t_tr) * 1000, 1),
                               "_t_start": t_tr}

            # ---------- 按分诊路由执行解析 ----------
            t_p = time.time()
            page_blocks: list[Block] = []
            try:
                if route in ("A", "B", "D", "U"):
                    table_texts: set[str] = set()
                    if route == "B" or (route in ("D", "U") and table_cand):
                        t_tb = time.time()
                        if ctx is not None:
                            ctx["find_tables_calls"] = int(ctx.get("find_tables_calls") or 0) + 1
                        try:
                            finder = page.find_tables()
                            tables_found = list(getattr(finder, "tables", []) or [])
                        except Exception as exc:  # noqa: BLE001
                            log.warning("PDF 第 %s 页表格识别失败: %s", pno, exc)
                            tables_found = []
                        for tb in tables_found:
                            try:
                                rows = tb.extract() or []
                                rows = [[("" if c is None else str(c)) for c in r] for r in rows]
                                md = rows_to_markdown(rows)
                                if md and len(rows) >= 2:
                                    page_blocks.append(Block(kind="table", text=md, rows=rows, page=pno,
                                                             meta={"rows": len(rows), "cols": max(len(r) for r in rows)}))
                                    for r in rows:
                                        for c in r:
                                            if c.strip():
                                                table_texts.add(c.strip())
                            except Exception as exc:  # noqa: BLE001
                                log.warning("PDF 第 %s 页表格解析失败: %s", pno, exc)
                        if any(b.kind == "table" for b in page_blocks):
                            triage_executed["table_executed"] = True
                            if ctx is not None:
                                ctx["table_page_count"] = int(ctx.get("table_page_count") or 0) + 1
                        table_ms_total += (time.time() - t_tb) * 1000
                    if text:
                        keep_lines = [ln for ln in text.splitlines() if ln.strip() not in table_texts]
                        body = "\n".join(keep_lines).strip()
                        if body:
                            page_blocks.append(Block(kind="text", text=body, page=pno))
                    if route == "D":
                        if fullpage_scan:
                            # 整页扫描图（+文本层）：整页 OCR；首次用于抽样验证文本层覆盖度
                            ob = _ocr_page_blocks(page, pno, images_dir, doc_id, ctx, s.triage_dpi,
                                                  img_seq_box, source="pdf-mixed-fullpage")
                            check_state = signals.get("scan_layer_verified")
                            if check_state == "sample_check":
                                ocr_chars = sum(len(b.text) for b in ob)
                                if ob and ocr_chars > max(chars * 1.35, chars + 80):
                                    scan_layer_verified = False
                                    triage_executed["ocr_executed"] = True
                                    triage_executed["fallback"] = True
                                    triage_executed["reason"] += f"；抽样 OCR {ocr_chars} 字 > 文本层 {chars} 字，判定文本层不足，保留 OCR"
                                    page_blocks.extend(ob)
                                else:
                                    scan_layer_verified = True
                                    triage_executed["ocr_executed"] = True
                                    triage_executed["ocr_purpose"] = "sample_verify"
                                    triage_executed["reason"] += f"；抽样 OCR {ocr_chars} 字 vs 文本层 {chars} 字，判定文本层已覆盖图片文字，后续同类页免 OCR"
                                    # 文本层已足够：不重复加入 OCR 文本块
                                if ctx is not None:
                                    ctx["scan_layer_sample_verified"] = scan_layer_verified
                            elif ob:
                                triage_executed["ocr_executed"] = True
                                triage_executed["fallback"] = True
                                page_blocks.extend(ob)
                        else:
                            ocr_any = False
                            for bbox in image_boxes:
                                w = max(0.0, bbox[2] - bbox[0])
                                h = max(0.0, bbox[3] - bbox[1])
                                min_area = 0.005 if pno <= 2 else s.triage_image_area_min
                                if w * h / page_area < min_area:
                                    continue
                                if ctx is not None:
                                    ctx["pdf_renders"] = int(ctx.get("pdf_renders") or 0) + 1
                                png = _render_png(page, s.triage_dpi, bbox)
                                if not png:
                                    continue
                                if pno <= 2:
                                    looks_text, img_sig = True, {"reason": "cover_page_image_ocr"}
                                else:
                                    looks_text, img_sig = _image_region_has_text(png)
                                if not looks_text:
                                    images_skipped_nontext += 1
                                    if ctx is not None:
                                        ctx["images_skipped_nontext"] = images_skipped_nontext
                                    continue
                                ob = _ocr_png_blocks(png, pno, images_dir, doc_id, ctx, img_seq_box,
                                                     source="pdf-mixed-image")
                                if ob:
                                    ocr_any = True
                                    page_blocks.extend(ob)
                            triage_executed["ocr_executed"] = ocr_any
                    elif route == "U":
                        ob = _ocr_page_blocks(page, pno, images_dir, doc_id, ctx, s.triage_dpi,
                                              img_seq_box, source="pdf-uncertain-ocr")
                        if ob:
                            triage_executed["ocr_executed"] = True
                            triage_executed["fallback"] = True
                            page_blocks.extend(ob)
                elif route == "C":
                    # 扫描页：提交到 OCR 进程池并按窗口并发流水（同一文档多页 OCR 并行，显著缩短大扫描件耗时）
                    if ctx is not None:
                        ctx["pdf_renders"] = int(ctx.get("pdf_renders") or 0) + 1
                    png = _render_png(page, s.triage_dpi)
                    img_seq_box[0] += 1
                    out = images_dir / f"{doc_id}_p{pno}_{img_seq_box[0]}.png"
                    if not png or _pixmap_blank(png):
                        triage_executed["reason"] += "；渲染图近似空白，按 E 低信息页处理"
                        route = "E"
                        triage_executed["route"] = route
                    else:
                        out.write_bytes(png)
                        fut = _get_pool().submit(png, meta={"doc_id": doc_id, "page": pno,
                                                             "source": "pdf-page-render"})
                        pending_c.append({"pno": pno, "triage": triage_executed, "fut": fut,
                                          "out": str(out), "t0": time.time()})
                # route == "E": 不产出块，但保留页面记录与判定依据
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("PDF 第 %s 页解析异常（%s）: %s", pno, route, exc)
                triage_executed["fallback"] = True
                triage_executed["result"] = f"error:{str(exc)[:120]}"
            parsing_ms_total += (time.time() - t_p) * 1000
            route_counts[route] = route_counts.get(route, 0) + 1
            triage_executed["result"] = triage_executed["result"] or f"blocks={len(page_blocks)}"
            if route != "C" or "_t_start" in triage_executed:
                triage_executed["elapsed_ms"] = round((time.time() - triage_executed.pop("_t_start", time.time())) * 1000, 1)
                page_blocks_map[pno] = page_blocks
                triage_by_page[pno] = triage_executed
        while pending_c:
            _drain_c_page()
        blocks = [b for pg in sorted(page_blocks_map) for b in page_blocks_map[pg]]
        if ctx is not None:
            ctx["triage_pages"] = [triage_by_page[k] for k in sorted(triage_by_page)]
            ctx["triage_ms"] = triage_ms_total
            ctx["table_ms"] = table_ms_total
            ctx["parsing_ms"] = max(0.0, (time.time() - t_start) * 1000 - triage_ms_total
                                    - table_ms_total - float(ctx.get("ocr_ms", 0))
                                    - float(ctx.get("ocr_queue_wait_ms", 0)))
            ctx["triage_summary"] = {"pages": page_total, "routes": route_counts,
                                     "ocr_pages": ctx.get("ocr_page_count", 0),
                                     "table_pages": ctx.get("table_page_count", 0),
                                     "find_tables_calls": ctx.get("find_tables_calls", 0),
                                     "pdf_renders": ctx.get("pdf_renders", 0),
                                     "images_skipped_nontext": images_skipped_nontext,
                                     "scan_layer_sample_verified": scan_layer_verified}
    finally:
        doc.close()
    return blocks


# ------------------------------ 图片 ------------------------------
def parse_image(path: Path, images_dir: Path, doc_id: str, ctx: dict | None = None) -> list[Block]:
    images_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    text, avg, mn, elapsed = _ocr_bytes_with_ctx(path.read_bytes(), ctx,
                                                  meta={"doc_id": doc_id, "source": "standalone-image"})
    if ctx is not None:
        ctx["page_count"] = 1
        ctx["ocr_page_count"] = int(ctx.get("ocr_page_count") or 0) + 1
        ctx["parsing_ms"] = (time.time() - t0) * 1000
    if not text.strip():
        return [Block(kind="ocr", text="", page=1, image_path=str(path), ocr_conf=0.0, ocr_min_conf=0.0,
                      meta={"source": "standalone-image", "empty_ocr": True})]
    return [Block(kind="ocr", text=text, page=1, image_path=str(path), ocr_conf=avg,
                  ocr_min_conf=mn, meta={"source": "standalone-image"})]


def parse_text(path: Path, ctx: dict | None = None) -> list[Block]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if ctx is not None:
        ctx["page_count"] = 1
    return [Block(kind="text", text=raw, page=1)] if raw.strip() else []


# ------------------------------ 旧版 .doc → .docx ------------------------------
def _lo_container_name(base: str, root: Path) -> str:
    """常驻转换容器名：按挂载根目录哈希隔离，不同 DATA_DIR（含单测临时目录）互不干扰。"""
    import hashlib

    h = hashlib.md5(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:6]
    return f"{base}-{h}"


def _ensure_resident_lo(s) -> tuple[bool, str]:
    """确保常驻 LibreOffice 容器运行，并把 data_path/lo_work 挂到容器 /work。返回 (ok, detail)。"""
    name = _lo_container_name(s.libreoffice_container, s.data_path / "lo_work")
    root = (s.data_path / "lo_work")
    root.mkdir(parents=True, exist_ok=True)
    root_win = str(root.resolve()).replace("\\", "/")
    insp = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}|{{range .Mounts}}{{.Source}}=>{{.Destination}};{{end}}",
                           name], capture_output=True, text=True, timeout=20)
    if insp.returncode == 0:
        out = (insp.stdout or "").strip()
        running = out.startswith("true")
        if f"{root_win}=>/work" in out or f"{root_win.lower()}=>/work" in out.lower():
            if running:
                return True, f"resident_running:{name}"
            r = subprocess.run(["docker", "start", name], capture_output=True, text=True, timeout=60)
            return (r.returncode == 0), f"docker_start_rc={r.returncode}:{name}"
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=30)
    r = subprocess.run(["docker", "run", "-d", "--name", name, "--entrypoint", "sleep",
                        "-v", f"{root_win}:/work", s.libreoffice_image, "infinity"],
                       capture_output=True, text=True, timeout=90)
    return (r.returncode == 0), (f"{name}:{(r.stderr or r.stdout or '')[:160]}")


_convert_gate = None
_convert_gate_lock = __import__("threading").Lock()


def _get_convert_gate():
    global _convert_gate
    if _convert_gate is None:
        with _convert_gate_lock:
            if _convert_gate is None:
                from ..config import get_settings

                class _Gate:
                    def __init__(self, limit: int) -> None:
                        import threading as _th

                        self._limit = max(1, int(limit))
                        self._active = 0
                        self._cond = _th.Condition()

                    @property
                    def limit(self) -> int:
                        return self._limit

                    @property
                    def active(self) -> int:
                        with self._cond:
                            return self._active

                    def set_limit(self, n: int) -> None:
                        with self._cond:
                            self._limit = max(1, int(n))
                            self._cond.notify_all()

                    def acquire(self) -> None:
                        with self._cond:
                            while self._active >= self._limit:
                                self._cond.wait(timeout=1.0)
                            self._active += 1

                    def release(self) -> None:
                        with self._cond:
                            self._active = max(0, self._active - 1)
                            self._cond.notify()

                _convert_gate = _Gate(get_settings().ingest_convert_concurrency)
    return _convert_gate


def convert_doc_with_libreoffice(doc_path: Path, doc_id: str, ctx: dict | None = None) -> Path:
    gate = _get_convert_gate()
    gate.acquire()
    try:
        return _convert_doc_impl(doc_path, doc_id, ctx)
    finally:
        gate.release()


def _convert_doc_impl(doc_path: Path, doc_id: str, ctx: dict | None = None) -> Path:
    """用 LibreOffice headless 把旧版 .doc 转为 .docx。

    优先常驻容器 docker exec（每份独立工作目录 + 独立 UserInstallation profile），失败回退独立 docker run。
    转换产物做存在性与可读性校验，失败抛出 UnsupportedFormatError（不假转换）。
    """
    from ..config import get_settings

    s = get_settings()
    t_all = time.time()
    detail: dict = {"mode": "", "docker_ready_ms": 0.0, "convert_ms": 0.0, "fallback": False}
    if not s.libreoffice_enabled:
        raise UnsupportedFormatError("旧版 .doc 需要 LibreOffice headless 转换，但 LIBREOFFICE_ENABLED=false")
    with open(doc_path, "rb") as fh:
        head = fh.read(16)
    if not (head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") or head.lstrip().startswith(b"{\\rtf")
            or head.startswith(b"PK") or b"<html" in head.lower() or head.startswith(b"\xef\xbb\xbf")):
        raise UnsupportedFormatError(
            "旧版 .doc 转换失败：文件头不是有效的 OLE/RTF/HTML/docx 结构（可能已损坏或并非 .doc 文件），已拒绝转换")

    work_root = s.data_path / "lo_work"
    # 每次转换使用独立工作目录（不删除历史目录，避免在受限环境下触发批量删除拦截；磁盘占用很小）
    job_name = f"{doc_id}_{int(time.time() * 1000) % 100000000}"
    job = work_root / job_name
    in_dir = job / "in"
    out_dir = job / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    src_name = f"{doc_id}.doc"
    shutil.copyfile(doc_path, in_dir / src_name)
    target = out_dir / f"{doc_id}.docx"
    msg_tail = ""
    rc = -1
    resident_ok = False
    if s.libreoffice_resident:
        t_ready = time.time()
        try:
            resident_ok, detail_ready = _ensure_resident_lo(s)
        except Exception as exc:  # noqa: BLE001
            resident_ok, detail_ready = False, str(exc)[:160]
        detail["docker_ready_ms"] = round((time.time() - t_ready) * 1000, 1)
        if resident_ok:
            detail["mode"] = "resident_exec"
            profile = f"file:///tmp/lo_{doc_id}_{int(time.time() * 1000) % 100000}"
            cname = _lo_container_name(s.libreoffice_container, work_root)
            cmd = ["docker", "exec", cname, "soffice", "--headless", "--norestore",
                   f"-env:UserInstallation={profile}", "--convert-to", "docx",
                   "--outdir", f"/work/{job_name}/out", f"/work/{job_name}/in/{src_name}"]
            try:
                t_c = time.time()
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=s.libreoffice_timeout,
                                      encoding="utf-8", errors="replace")
                detail["convert_ms"] = round((time.time() - t_c) * 1000, 1)
                rc = proc.returncode
                msg_tail = " | ".join(((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()[-3:])[:400]
            except subprocess.TimeoutExpired as exc:
                raise UnsupportedFormatError(f"旧版 .doc 转换失败：LibreOffice 转换超时（>{s.libreoffice_timeout}s）") from exc
            except FileNotFoundError as exc:
                raise UnsupportedFormatError(f"旧版 .doc 转换失败：未找到 docker 命令（{exc}）") from exc
            except Exception as exc:  # noqa: BLE001
                detail["resident_error"] = str(exc)[:160]
                rc = -1
    if not resident_ok or rc != 0 or not target.exists() or target.stat().st_size == 0:
        # 回退：独立 docker run（兼容旧行为）
        detail["fallback"] = True
        detail["mode"] = "docker_run_fallback" if resident_ok else "docker_run"
        in_mount = str(in_dir.resolve()).replace("\\", "/")
        out_mount = str(out_dir.resolve()).replace("\\", "/")
        cmd = ["docker", "run", "--rm", "-v", f"{in_mount}:/in:ro", "-v", f"{out_mount}:/out",
               s.libreoffice_image, src_name]
        try:
            t_c = time.time()
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=s.libreoffice_timeout,
                                  encoding="utf-8", errors="replace")
            detail["convert_ms"] = round((time.time() - t_c) * 1000, 1)
            rc = proc.returncode
            msg_tail = " | ".join(((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()[-3:])[:400]
        except FileNotFoundError as exc:
            raise UnsupportedFormatError(f"旧版 .doc 转换失败：未找到 docker 命令（{exc}）") from exc
        except subprocess.TimeoutExpired as exc:
            raise UnsupportedFormatError(f"旧版 .doc 转换失败：LibreOffice 转换超时（>{s.libreoffice_timeout}s）") from exc
    detail["total_ms"] = round((time.time() - t_all) * 1000, 1)
    if ctx is not None:
        ctx["conversion_ms"] = detail["total_ms"]
        ctx["conversion_detail"] = detail
    if rc != 0 or not target.exists() or target.stat().st_size == 0:
        raise UnsupportedFormatError(f"旧版 .doc 转换失败（exit={rc}）：{msg_tail or '未生成 docx 文件'}")
    # 转换产物可读性校验：拦截 LibreOffice 对损坏文件导出的乱码 docx
    try:
        from docx import Document as _Doc

        _d = _Doc(str(target))
        _txt = "\n".join(p.text for p in _d.paragraphs)
        for _t in _d.tables:
            for _r in _t.rows:
                for _c in _r.cells:
                    _txt += _c.text
    except Exception as exc:  # noqa: BLE001
        raise UnsupportedFormatError(f"旧版 .doc 转换失败：产物无法作为 docx 打开（{exc}）") from exc
    _compact = "".join(ch for ch in _txt if not ch.isspace())
    if _compact:
        _good = sum(1 for ch in _compact if ch.isascii() or "\u4e00" <= ch <= "\u9fff" or ch in "，。、；：（）《》“”‘’！？—…·【】")
        ratio = _good / len(_compact)
        if ratio < 0.6:
            raise UnsupportedFormatError(
                f"旧版 .doc 转换失败：LibreOffice 输出疑似乱码或文件已损坏（可读字符占比 {ratio:.2f} < 0.60），请确认文件未损坏")
    # 保留输入副本与输出供审计（不做批量删除，避免受限环境删除拦截）
    return target


def parse_file(path: Path, doc_id: str, images_dir: Path, ctx: dict | None = None) -> list[Block]:
    ext = path.suffix.lower()
    if ctx is None:
        ctx = new_ctx()
    if ext == ".doc":
        t0 = time.time()
        converted = convert_doc_with_libreoffice(path, doc_id, ctx)
        blocks = parse_docx(converted, images_dir, doc_id, ctx)
        if not ctx.get("conversion_ms"):
            ctx["conversion_ms"] = round((time.time() - t0) * 1000, 1)
        return blocks
    if ext in UNSUPPORTED_EXTS:
        raise UnsupportedFormatError(
            f"暂不支持旧版 Office 格式 {ext}（老式二进制文档），请另存为 .docx 或 .pdf 后重新上传"
        )
    if ext == ".docx":
        return parse_docx(path, images_dir, doc_id, ctx)
    if ext == ".pdf":
        return parse_pdf(path, images_dir, doc_id, ctx=ctx)
    if ext in IMAGE_EXTS:
        return parse_image(path, images_dir, doc_id, ctx)
    if ext in TEXT_EXTS:
        return parse_text(path, ctx)
    raise UnsupportedFormatError(f"不支持的文件类型: {ext or '未知'}")
