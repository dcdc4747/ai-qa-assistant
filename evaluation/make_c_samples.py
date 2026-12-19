"""C 档抽样（拟真替代，非客户原 SCI 文件夹）：
原任务书中的 SCI 论文写作资料文件夹（440 项/约 14GB）在本机未找到，按「自行生成/抽取」：
- 12 份合成文本型 PDF（SCI 论文写作指导主题，中英混合，每份 2 页）
- 6 份真实旧版 .doc 文件副本（来自本机 Downloads，仅用于测旧版 Office 解析兼容性）
- 2 份合成海报 PNG（OCR 路径）
共 20 份，记录 manifest，用于批量入库耗时/失败率/类型统计。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evaluation" / "c_samples"
OUT.mkdir(parents=True, exist_ok=True)

TOPICS = [
    ("Title and Abstract", "A strong title states the contribution, not the method. The abstract follows the IMRaD logic: background, gap, method, key results with numbers, conclusion."),
    ("Introduction Funnel", "Start broad, narrow to the gap, end with a clear contribution list. Cite the closest prior work and state explicitly what remains unsolved."),
    ("Methods Reproducibility", "Report reagents, software versions, sample sizes and statistics. A reader should be able to repeat every step without contacting the authors."),
    ("Results Ordering", "Present results in the same order as the research questions. Each paragraph starts with the finding, then the evidence, then the comparison with prior work."),
    ("Figures and Tables", "A figure must be understandable without the main text. Captions state what is shown, sample size and error bars. Avoid redundant tables."),
    ("Discussion Boundaries", "Interpret, do not repeat results. State limitations honestly: sample size, confounders, generalisation scope. Propose concrete future work."),
    ("Reference Management", "Use a reference manager and a consistent citation style. Verify every DOI. Never cite a paper you have only read the abstract of."),
    ("Academic English", "Prefer short sentences and active verbs. Hedge claims with may, suggest, indicate. Avoid subjective adjectives without evidence."),
    ("Cover Letter", "Address the editor, name the journal, summarise the novelty in three sentences, suggest reviewers and declare conflicts of interest."),
    ("Response to Reviewers", "Answer every comment point by point. Quote the reviewer comment, describe the change, give the page and line number in the revised manuscript."),
    ("Data Availability", "Deposit raw data and code in a public repository and cite the DOI. State the licence and any access restrictions."),
    ("Submission Checklist", "Check word limits, figure resolution (300 dpi), supplementary files, ORCID links and author contributions before clicking submit."),
]


def main() -> None:
    manifest = []
    for i, (topic, body) in enumerate(TOPICS, start=1):
        doc = pymupdf.open()
        for pno in range(2):
            page = doc.new_page(width=595, height=842)
            title = f"SCI Writing Notes {i:02d}: {topic} (Page {pno + 1}/2)"
            page.insert_textbox(pymupdf.Rect(50, 60, 545, 110), title, fontsize=15, fontname="helv")
            text = (body + "\n") * 3
            if pno == 1:
                text = f"Checklist for {topic}:\n- Plan before drafting\n- Keep claims aligned with evidence\n- Revise after co-author feedback\n\n" + text
            page.insert_textbox(pymupdf.Rect(50, 130, 545, 800), text[:2200], fontsize=11, fontname="helv")
        fp = OUT / f"sci_notes_{i:02d}_{topic.replace(' ', '_')}.pdf"
        doc.save(str(fp))
        doc.close()
        manifest.append({"name": fp.name, "kind": "pdf_text", "expected": "ok"})

    src_docs = [
        Path("C:/Users/31954/Desktop/20240805341邹州.doc"),
        Path("C:/Users/31954/Downloads/navicat16破解全过程.doc"),
        Path("C:/Users/31954/Downloads/学号_姓名_期末结课报告.doc"),
        Path("C:/Users/31954/Downloads/附2-1：双创项目申报书（创新类）（数智筑校：基于3DGS的校园建筑数字孪生与智慧运维平台（邹州））(2).doc"),
        Path("C:/Users/31954/Downloads/附件5：《南京传媒学院毕业论文(设计)撰写规范及模板》.doc"),
        Path("C:/Users/31954/Downloads/20240805341邹州.sql") if False else Path("C:/Users/31954/Downloads/20240805341邹州.doc"),
    ]
    used = set()
    n_doc = 0
    for src in src_docs:
        if n_doc >= 6 or not src.exists() or str(src) in used:
            continue
        used.add(str(src))
        n_doc += 1
        dst = OUT / f"legacy_{n_doc:02d}.doc"
        shutil.copyfile(src, dst)
        manifest.append({"name": dst.name, "kind": "legacy_doc", "source_name": src.name, "expected": "unsupported_clean_fail"})

    for j, caption in enumerate(["SCI 投稿流程图：选题定位 → 文献检索 → 实验设计 → 数据整理 → 写作 → 同行评议 → 返修接收",
                                 "论文结构比例建议：摘要 5%、引言 15%、方法 25%、结果 30%、讨论 25%"], start=1):
        img = Image.new("RGB", (1000, 360), (248, 250, 255))
        d = ImageDraw.Draw(img)
        d.rectangle([15, 15, 985, 345], outline=(45, 95, 200), width=5)
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 34)
        except Exception:
            f = ImageFont.load_default()
        d.text((46, 120), caption.split("：")[0], fill=(20, 30, 60), font=f)
        d.text((46, 190), caption.split("：")[-1][:28], fill=(60, 70, 90), font=f)
        fp = OUT / f"sci_poster_{j}.png"
        img.save(fp)
        manifest.append({"name": fp.name, "kind": "image_poster", "expected": "ok"})

    (ROOT / "evaluation" / "c_samples_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("C samples:", len(manifest), manifest[0]["kind"], manifest[-1]["kind"])


if __name__ == "__main__":
    main()
