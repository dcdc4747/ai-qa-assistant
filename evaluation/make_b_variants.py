"""B 档变体：生成 36 份代表性变体文档（18 所虚构院校 × 2024/2025 两个年份口径），
覆盖 DOCX（含表/含内嵌海报/纯文本）、文本型 PDF、扫描型 PDF（整页图片）、独立图片海报，
并输出标准字段 ground truth（b_variants_ground_truth.json），用于测相似对象张冠李戴与 OCR 口径。
合成数据，仅用于评测，非客户真实资料。
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import pymupdf
from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "b_variants"
OUT.mkdir(parents=True, exist_ok=True)
rnd = random.Random(20261219)


def font(size: int):
    for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
        p = Path("C:/Windows/Fonts") / name
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def make_poster(path: Path, lines: list[str], size=(1000, 560)) -> None:
    img = Image.new("RGB", size, (245, 248, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([18, 18, size[0] - 18, size[1] - 18], outline=(40, 90, 200), width=6)
    y = 44
    for ln in lines:
        d.text((52, y), ln, fill=(25, 30, 45), font=font(34))
        y += 58
    img.save(path)


SCHOOLS = [
    ("金陵商贸职业学院", "南京", "联通"), ("太湖信息职业技术学院", "无锡", "移动"),
    ("云龙交通职业学院", "徐州", "电信"), ("龙城机电职业学院", "常州", "联通"),
    ("姑苏旅游职业学院", "苏州", "电信"), ("濠河纺织职业学院", "南通", "移动"),
    ("苍梧医药职业学院", "连云港", "联通"), ("淮上财经职业学院", "淮安", "电信"),
    ("盐渎海洋职业学院", "盐城", "移动"), ("广陵文旅职业学院", "扬州", "联通"),
    ("京口船舶职业学院", "镇江", "电信"), ("凤城畜牧职业学院", "泰州", "移动"),
    ("西楚电商职业学院", "宿迁", "联通"), ("钟山软件职业学院", "南京", "电信"),
    ("锡惠物联网职业学院", "无锡", "移动"), ("彭城轨道职业学院", "徐州", "联通"),
    ("虞山服装职业学院", "苏州", "移动"), ("紫琅能源职业学院", "南通", "电信"),
]
FORMATS = (
    ["docx_table"] * 10 + ["docx_poster"] * 6 + ["pdf_text"] * 4 + ["pdf_scan"] * 4 + ["image_poster"] * 4 + ["docx_table"] * 6 + ["pdf_text"] * 2
)


def build_fields(school_i: int, year: int) -> dict:
    fee5 = 38 + school_i % 5 * 3 + (2 if year == 2025 else 0)
    data5 = 60 + school_i % 4 * 10 + (10 if year == 2025 else 0)
    fee5p = fee5 + 20
    data5p = data5 + 50
    minutes = 300 + school_i % 3 * 100
    contract = 12 if year == 2024 else 24
    gift_gb = 10 + school_i % 4 * 5 + (5 if year == 2025 else 0)
    gift_days = 15 + school_i % 3 * 15
    month = 9
    day = 15 + school_i % 5
    return {
        "fee_5g": f"{fee5}元", "data_5g": f"{data5}GB", "fee_5gplus": f"{fee5p}元", "data_5gplus": f"{data5p}GB",
        "minutes": f"{minutes}分钟", "contract": f"{contract}个月", "gift_gb": f"{gift_gb}GB", "gift_days": f"{gift_days}天",
        "deadline": f"{year}年{month}月{day}日",
    }


def docx_table_build(path: Path, school: str, operator: str, year: int, f: dict) -> None:
    doc = Document()
    doc.add_heading(f"{school} {year} 年校园通信卡业务手册（合成变体）", level=1)
    doc.add_paragraph(f"本校与{operator}合作开展校园通信卡业务，{year} 年版口径如下。")
    doc.add_paragraph("1. 校园卡5G套餐月租多少元？")
    doc.add_paragraph(f"校园卡5G套餐月租 {f['fee_5g']}，包含 {f['data_5g']} 国内通用流量。")
    doc.add_paragraph("2. 校园卡5G+套餐月租多少元？")
    doc.add_paragraph(f"校园卡5G+套餐月租 {f['fee_5gplus']}，包含 {f['data_5gplus']} 国内通用流量和 {f['minutes']} 国内通话。")
    doc.add_paragraph("校园卡资费对比表如下：")
    t = doc.add_table(rows=3, cols=4)
    rows = [["套餐名称", "月租", "国内通用流量", "合约期"],
            ["5G套餐", f["fee_5g"], f["data_5g"], f["contract"]],
            ["5G+套餐", f["fee_5gplus"], f["data_5gplus"], f["contract"]]]
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            t.cell(i, j).text = v
    doc.add_paragraph(f"校园卡合约期为 {f['contract']}。")
    doc.save(str(path))


def docx_poster_build(path: Path, school: str, operator: str, year: int, f: dict) -> None:
    poster = OUT / f"_poster_{school}_{year}.png"
    make_poster(poster, [f"{school} {year} 年新生礼包规则", f"1. 办理5G+套餐，首月加赠 {f['gift_gb']} 国内流量",
                         f"2. 礼包有效期为 {f['gift_days']}", f"3. 活动截止日期：{f['deadline']}"])
    doc = Document()
    doc.add_heading(f"{school} {year} 年校园通信卡业务手册（合成变体）", level=1)
    doc.add_paragraph(f"本校与{operator}合作，{year} 年版口径。")
    doc.add_paragraph("1. 校园卡5G套餐月租多少元？")
    doc.add_paragraph(f"校园卡5G套餐月租 {f['fee_5g']}。")
    doc.add_paragraph("新生礼包活动规则详见海报：")
    doc.add_picture(str(poster), width=Inches(5.4))
    doc.save(str(path))


def pdf_text_build(path: Path, school: str, operator: str, year: int, f: dict) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = [f"{school} {year} 年校园通信卡业务手册（合成变体）", f"本校与{operator}合作开展校园通信卡业务。",
             f"5G套餐：月租 {f['fee_5g']}，包含 {f['data_5g']} 国内通用流量。",
             f"5G+套餐：月租 {f['fee_5gplus']}，包含 {f['data_5gplus']} 国内通用流量和 {f['minutes']} 通话。",
             f"校园卡合约期为 {f['contract']}。",
             f"新生礼包：首月加赠 {f['gift_gb']} 国内流量，有效期 {f['gift_days']}，活动截止 {f['deadline']}。"]
    y = 70
    for ln in lines:
        page.insert_textbox(pymupdf.Rect(50, y, 545, y + 46), ln, fontsize=13, fontname="china-s")
        y += 56
    doc.save(str(path))
    doc.close()


def pdf_scan_build(path: Path, school: str, operator: str, year: int, f: dict) -> None:
    img_path = OUT / f"_scan_{school}_{year}.png"
    make_poster(img_path, [f"{school} {year} 年校园通信卡业务手册", f"5G套餐月租 {f['fee_5g']}，含 {f['data_5g']} 流量",
                           f"5G+套餐月租 {f['fee_5gplus']}，含 {f['data_5gplus']} 流量和 {f['minutes']} 通话",
                           f"合约期 {f['contract']}", f"新生礼包首月加赠 {f['gift_gb']}，有效期 {f['gift_days']}",
                           f"活动截止 {f['deadline']}"], size=(1000, 600))
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=400)
    page.insert_image(pymupdf.Rect(15, 15, 580, 385), filename=str(img_path))
    doc.save(str(path))
    doc.close()


def image_poster_build(path: Path, school: str, operator: str, year: int, f: dict) -> None:
    make_poster(path, [f"{school} {year} 年校园通信卡资费海报", f"5G套餐月租 {f['fee_5g']}，含 {f['data_5g']} 流量",
                       f"5G+套餐月租 {f['fee_5gplus']}，含 {f['data_5gplus']} 流量和 {f['minutes']} 通话",
                       f"合约期 {f['contract']}", f"新生礼包首月加赠 {f['gift_gb']}，有效期 {f['gift_days']}，截止 {f['deadline']}",
                       f"合作运营商：{operator}"], size=(1000, 620))


def main() -> None:
    gt = []
    idx = 0
    for si, (school, city, operator) in enumerate(SCHOOLS):
        for year in (2024, 2025):
            fmt = FORMATS[idx]
            idx += 1
            f = build_fields(si, year)
            if fmt == "docx_table":
                fp = OUT / f"{school}_{year}_手册.docx"
                docx_table_build(fp, school, operator, year, f)
            elif fmt == "docx_poster":
                fp = OUT / f"{school}_{year}_手册.docx"
                docx_poster_build(fp, school, operator, year, f)
            elif fmt == "pdf_text":
                fp = OUT / f"{school}_{year}_手册.pdf"
                pdf_text_build(fp, school, operator, year, f)
            elif fmt == "pdf_scan":
                fp = OUT / f"{school}_{year}_手册（扫描件）.pdf"
                pdf_scan_build(fp, school, operator, year, f)
            else:
                fp = OUT / f"{school}_{year}_资费海报.png"
                image_poster_build(fp, school, operator, year, f)
            gt.append({"id": f"b_{idx:02d}", "school": school, "city": city, "operator": operator, "year": year,
                       "format": fmt, "file": fp.name, "fields": f})
    (OUT.parent / "b_variants_ground_truth.json").write_text(json.dumps(gt, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print("generated", len(gt), dict(Counter(x["format"] for x in gt)))


if __name__ == "__main__":
    main()
