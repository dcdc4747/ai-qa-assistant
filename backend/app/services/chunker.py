"""切片策略：问答对整条切分、表格保留表头与行、OCR 文本独立成片、普通文本按语义长度聚合。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .parser import Block

QUESTION_WORDS = ("什么", "怎么", "怎样", "多少", "多久", "哪些", "哪个", "哪里", "哪家", "吗", "呢",
                  "能否", "如何", "是否", "为什么", "可否", "几", "谁", "什么时候", "能不能", "可不可以")
Q_PREFIX = re.compile(r"^\s*(?:问|Q|问题)\s*\d*\s*[：:.、]\s*(.+)$", re.I)
A_PREFIX = re.compile(r"^\s*(?:答|A|回答)\s*\d*\s*[：:.、]\s*(.*)$", re.I)
NUMBERED = re.compile(r"^\s*(\d{1,3})\s*[、.．)）]\s*(.+)$")
CIRCLED = re.compile(r"^\s*([①-⑳])\s*(.+)$")


@dataclass
class ChunkDraft:
    type: str
    text: str
    question: str = ""
    answer: str = ""
    page: int = 0
    section: str = ""
    ocr_conf: float | None = None
    meta: dict = field(default_factory=dict)


def _is_question_like(s: str, max_len: int = 90) -> bool:
    s = s.strip()
    if not s or len(s) > max_len:
        return False
    if s.endswith("？") or s.endswith("?"):
        return True
    return any(w in s for w in QUESTION_WORDS)


def _is_colon_header(s: str) -> bool:
    s = s.strip()
    if not s.endswith("：") and not s.endswith(":"):
        return False
    return 3 <= len(s) <= 100


@dataclass
class Line:
    text: str
    page: int = 0
    section: str = ""
    heading: bool = False
    meta: dict = field(default_factory=dict)


def _blocks_to_lines(blocks: list[Block]) -> list[tuple[str, object]]:
    """把 text 块拆成行；table/ocr 保持为独立事件。"""
    events: list[tuple[str, object]] = []
    for b in blocks:
        if b.kind == "table":
            events.append(("table", b))
        elif b.kind == "ocr":
            events.append(("ocr", b))
        else:
            for raw in b.text.splitlines():
                t = raw.strip()
                if not t:
                    continue
                is_head = bool(b.meta.get("heading")) and t == b.section
                events.append(("line", Line(text=t, page=b.page, section=b.section, heading=is_head,
                                            meta=dict(b.meta))))
    return events


def chunk_blocks(blocks: list[Block], warnings: list[str] | None = None) -> list[ChunkDraft]:
    warnings = warnings if warnings is not None else []
    events = _blocks_to_lines(blocks)
    chunks: list[ChunkDraft] = []

    # 仅文本行列表，方便 QA 识别；table/ocr 事件在顺序遍历时处理
    i = 0
    n = len(events)
    section = ""
    text_buffer: list[Line] = []
    last_short_text = ""  # 给后随表格/OCR 做上下文提示

    def flush_text() -> None:
        nonlocal text_buffer
        if not text_buffer:
            return
        cur: list[str] = []
        cur_len = 0
        cur_section = text_buffer[0].section
        cur_page = text_buffer[0].page
        for ln in text_buffer:
            if cur and cur_len + len(ln.text) > 450:
                body = "\n".join(cur)
                text = f"{cur_section}\n{body}" if cur_section and not body.startswith(cur_section) else body
                chunks.append(ChunkDraft(type="text", text=text, page=cur_page, section=cur_section))
                cur, cur_len = [], 0
                cur_section = ln.section
                cur_page = ln.page
            if not cur:
                cur_section = ln.section
                cur_page = ln.page
            cur.append(ln.text)
            cur_len += len(ln.text)
        if cur:
            body = "\n".join(cur)
            text = f"{cur_section}\n{body}" if cur_section and not body.startswith(cur_section) else body
            chunks.append(ChunkDraft(type="text", text=text, page=cur_page, section=cur_section))
        text_buffer = []

    while i < n:
        kind, obj = events[i]

        if kind == "table":
            b: Block = obj  # type: ignore
            flush_text()
            header_rows = 2  # markdown 表头 + 分隔行
            md = b.text
            if len(md) <= 1200:
                chunks.append(ChunkDraft(type="table", text=md, question=last_short_text, page=b.page,
                                         section=b.section, meta={"rows": b.meta.get("rows", 0),
                                                                  "cols": b.meta.get("cols", 0),
                                                                  "context": last_short_text}))
            else:
                # 大表按行拆，但每片都重复表头，保持表头-行对应
                lines = md.splitlines()
                header = "\n".join(lines[:header_rows])
                body_rows = lines[header_rows:]
                batch: list[str] = []
                blen = 0
                for r in body_rows:
                    if batch and blen + len(r) > 900:
                        chunks.append(ChunkDraft(type="table", text=header + "\n" + "\n".join(batch),
                                                 question=last_short_text, page=b.page, section=b.section,
                                                 meta={"rows": b.meta.get("rows", 0), "split": True,
                                                       "context": last_short_text}))
                        batch, blen = [], 0
                    batch.append(r)
                    blen += len(r)
                if batch:
                    chunks.append(ChunkDraft(type="table", text=header + "\n" + "\n".join(batch),
                                             question=last_short_text, page=b.page, section=b.section,
                                             meta={"rows": b.meta.get("rows", 0), "split": True,
                                                   "context": last_short_text}))
            i += 1
            continue

        if kind == "ocr":
            b = obj  # type: ignore
            flush_text()
            text = (b.text or "").strip()
            conf = b.ocr_conf if b.ocr_conf is not None else 0.0
            if not text:
                warnings.append(f"第 {b.page or '-'} 页/张图片未识别出文字（可能为无字图或图片过小）")
            else:
                low = conf < 0.75 or (b.ocr_min_conf is not None and b.ocr_min_conf < 0.5)
                chunks.append(ChunkDraft(
                    type="ocr", text=text, page=b.page, section=b.section, ocr_conf=conf,
                    meta={"image_path": b.image_path, "low_confidence": low, "min_conf": b.ocr_min_conf,
                          **b.meta},
                ))
                if low:
                    warnings.append(f"OCR 置信度偏低（avg={conf:.2f}），建议人工核验：{text[:30]}…")
                last_short_text = ""
            i += 1
            continue

        # ---------- 文本行 ----------
        ln: Line = obj  # type: ignore
        t = ln.text
        if ln.heading:
            flush_text()
            section = t
            ln.section = section
            text_buffer = [ln]
            last_short_text = ""
            i += 1
            continue

        # 1) Q/A 前缀型
        m = Q_PREFIX.match(t)
        if m:
            flush_text()
            q_text = m.group(1).strip()
            a_parts: list[str] = []
            inline = A_PREFIX.match(q_text)
            if inline and len(q_text.split("答", 1)[-1]) > 0:
                pass
            # 同一行内 "问：xxx 答：yyy"
            m_inline = re.match(r"^(.*?)[\s　]*(?:答|A)\s*\d*\s*[：:]\s*(.+)$", q_text, re.I)
            if m_inline:
                q_text, first_a = m_inline.group(1).strip(), m_inline.group(2).strip()
                a_parts.append(first_a)
            j = i + 1
            while j < n:
                k2, o2 = events[j]
                if k2 != "line":
                    break
                l2: Line = o2  # type: ignore
                if l2.heading:
                    break
                ma = A_PREFIX.match(l2.text)
                if ma:
                    a_parts.append(ma.group(1).strip())
                    j += 1
                    continue
                if Q_PREFIX.match(l2.text) or _numbered_question(l2.text):
                    break
                a_parts.append(l2.text)
                j += 1
            a_text = "\n".join(x for x in a_parts if x).strip()
            if a_text:
                chunks.append(ChunkDraft(type="qa", question=q_text, answer=a_text,
                                         text=f"问：{q_text}\n答：{a_text}", page=ln.page, section=ln.section,
                                         meta={"pattern": "q-prefix"}))
                last_short_text = q_text
                i = j
                continue
            # 没有答案则按普通文本走
            text_buffer.append(ln)
            i += 1
            continue

        # 2) 编号问题 + 直接跟答案（未必有“答：”）
        mq = _numbered_question(t)
        if mq:
            flush_text()
            q_text = mq
            a_parts = []
            j = i + 1
            while j < n:
                k2, o2 = events[j]
                if k2 != "line":
                    break
                l2 = o2  # type: ignore
                if l2.heading:
                    break
                if _numbered_question(l2.text) or Q_PREFIX.match(l2.text) or _is_colon_header(l2.text):
                    break
                a_parts.append(l2.text)
                j += 1
            # 去掉尾部空白行
            while a_parts and not a_parts[-1].strip():
                a_parts.pop()
            a_text = "\n".join(a_parts).strip()
            if a_text:
                chunks.append(ChunkDraft(type="qa", question=q_text, answer=a_text,
                                         text=f"问：{q_text}\n答：{a_text}", page=ln.page, section=ln.section,
                                         meta={"pattern": "numbered"}))
                last_short_text = q_text
                i = j
                continue
            text_buffer.append(ln)
            i += 1
            continue

        # 3) 冒号结尾的客户异议/问题陈述 + 应对话术
        if _is_colon_header(t) and not _is_question_like(t, 90):
            # 看下一行是否为非冒号内容
            j = i + 1
            if j < n and events[j][0] == "line":
                nxt: Line = events[j][1]  # type: ignore
                nxt_matches_qa = bool(_numbered_question(nxt.text) or Q_PREFIX.match(nxt.text))
                if not nxt.heading and not nxt_matches_qa:
                    flush_text()
                    a_parts = []
                    while j < n:
                        k2, o2 = events[j]
                        if k2 != "line":
                            break
                        l2 = o2  # type: ignore
                        if l2.heading or _numbered_question(l2.text) or Q_PREFIX.match(l2.text):
                            break
                        if _is_colon_header(l2.text) and len(" ".join(a_parts)) > 8:
                            break
                        a_parts.append(l2.text)
                        j += 1
                    a_text = "\n".join(a_parts).strip()
                    if len(a_text) >= 4:
                        q_text = t.rstrip("：:").strip()
                        chunks.append(ChunkDraft(type="qa", question=q_text, answer=a_text,
                                                 text=f"问：{q_text}\n答：{a_text}", page=ln.page,
                                                 section=ln.section, meta={"pattern": "colon-objection"}))
                        last_short_text = q_text
                        i = j
                        continue
            text_buffer.append(ln)
            last_short_text = t
            i += 1
            continue

        # 4) 普通叙述文本
        text_buffer.append(ln)
        if 3 <= len(t) <= 60:
            last_short_text = t
        i += 1

    flush_text()
    return chunks


def _numbered_question(line: str) -> str | None:
    m = NUMBERED.match(line)
    if m:
        body = m.group(2).strip()
        if _is_question_like(body):
            return body.rstrip("：:").strip() if not body.endswith(("？", "?")) else body
    m = CIRCLED.match(line)
    if m:
        body = m.group(2).strip()
        if _is_question_like(body):
            return body
    return None


YEAR_RE = re.compile(r"(20[12]\d)\s*年?")
VERSION_RE = re.compile(r"(?:版本|version|ver)?[\s：:]*([vV]\d+(?:\.\d+){1,3})", re.I)


def extract_year_version(full_text: str, filename: str) -> tuple[str, str]:
    """从文件名与正文提取年份口径、版本号（仅作元数据，不据此自动判定有效性）。"""
    year = ""
    for src in (filename, full_text[:3000]):
        years = YEAR_RE.findall(src)
        if years:
            # 取出现次数最多的年份（并列取最大年份）
            year = max(set(years), key=lambda y: (years.count(y), y))
            break
    version = ""
    mv = VERSION_RE.search(full_text[:3000]) or re.search(r"[vV](\d+(?:\.\d+){1,2})", filename)
    if mv:
        g = mv.group(1) if mv.lastindex else mv.group(0)
        version = g if g.lower().startswith("v") else "v" + g
    return year, version
