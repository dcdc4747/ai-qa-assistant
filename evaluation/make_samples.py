"""生成【合成的】演示测试文档（非客户真实资料），用于验证解析/OCR/表格/冲突等链路。

真实客户样本到位后应替换为真实 A 档文档重跑，本文件仅作自测样例。
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw, ImageFont
import pymupdf

OUT = Path(__file__).resolve().parent / "samples"
OUT.mkdir(parents=True, exist_ok=True)


def font(size: int):
    for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
        p = Path("C:/Windows/Fonts") / name
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def make_poster(path: Path, lines: list[str], size=(1000, 640), title: str = "") -> None:
    img = Image.new("RGB", size, (250, 246, 238))
    d = ImageDraw.Draw(img)
    d.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(210, 120, 40), width=6)
    y = 50
    if title:
        d.text((60, y), title, fill=(180, 80, 20), font=font(48))
        y += 90
    for ln in lines:
        d.text((60, y), ln, fill=(30, 30, 30), font=font(36))
        y += 62
    img.save(path)


def build_2024_main() -> Path:
    poster = OUT / "_poster_2024.png"
    make_poster(poster, [
        "暑期校园礼包加赠规则（2024 年版）",
        "1. 办理 59 元青春卡，首月加赠 20GB 国内流量",
        "2. 礼包有效期为 30 天，自办理次日起算",
        "3. 加赠流量当月有效，不结转、不可共享",
        "4. 活动截止日期：2024 年 9 月 30 日",
    ], title="")
    doc = Document()
    doc.add_heading("星海通信 2024 年校园套餐业务知识库（合成样例）", level=0)

    doc.add_heading("一、校园套餐资费", level=1)
    doc.add_paragraph("以下编号问题为一线常见咨询及标准口径（2024 年版）：")
    doc.add_paragraph("1. 青春卡月租多少钱？")
    doc.add_paragraph("青春卡月租 59 元，包含 30GB 国内通用流量和 200 分钟国内通话。")
    doc.add_paragraph("2. 青春卡套餐内的流量当月用不完可以结转吗？")
    doc.add_paragraph("套内剩余流量可结转至次月，结转流量仅限次月使用，次月底未用完自动失效。")
    doc.add_paragraph("3. 青春卡合约期是多久？提前解约怎么收费？")
    doc.add_paragraph("青春卡合约期为 12 个月。合约期内提前销户需支付违约金，违约金为剩余合约月份数乘以 20 元。")
    doc.add_paragraph("问：青春卡可以办理副卡吗？")
    doc.add_paragraph("答：可以。每张青春卡最多办理 2 张副卡，每张副卡月功能费 10 元，副卡共享主卡套内流量。")

    doc.add_paragraph("4. 星耀卡月租多少钱？")
    doc.add_paragraph("星耀卡月租 99 元，包含 60GB 国内通用流量和 500 分钟国内通话。")

    doc.add_heading("二、客户异议应对话术", level=1)
    doc.add_paragraph("客户说：你们这个套餐比隔壁运营商贵太多了：")
    doc.add_paragraph("您别只看月租，青春卡 59 元包含 30GB 通用流量和 200 分钟通话，还支持两张副卡共享，折算下来每张卡不到 20 元，性价比其实更高。")
    doc.add_paragraph("客户说：合约期太长了，我不想被绑定：")
    doc.add_paragraph("我理解您的顾虑，合约期内如果确实需要销户，违约金按剩余月份每月 20 元计算，用满一年就自动到期，不会自动续约。")

    doc.add_heading("三、2024 年青春卡与星耀卡资费对比表", level=1)
    doc.add_paragraph("各套餐月租与包含资源如下表所示：")
    table = doc.add_table(rows=3, cols=5)
    data = [
        ["套餐名称", "月租", "国内通用流量", "国内通话", "合约期"],
        ["青春卡", "59元", "30GB", "200分钟", "12个月"],
        ["星耀卡", "99元", "60GB", "650分钟", "12个月"],
    ]
    for i, row in enumerate(data):
        for j, val in enumerate(row):
            table.cell(i, j).text = val
    doc.add_paragraph("")

    doc.add_heading("四、暑期校园礼包加赠规则（海报）", level=1)
    doc.add_paragraph("活动规则详见下方海报：")
    doc.add_picture(str(poster), width=Inches(5.6))

    doc.add_heading("五、宽带与融合套餐", level=1)
    doc.add_paragraph("青春卡用户可加装校园宽带，100M 宽带月费 30 元，200M 宽带月费 50 元。宽带安装调测费一次性收取 100 元。")
    doc.add_paragraph("融合套餐用户同时办理青春卡与 200M 宽带，可享受月租合计 139 元的优惠价。")

    out = OUT / "星海通信2024年校园套餐知识库.docx"
    doc.save(str(out))
    return out


def build_2024_benefits_pdf() -> Path:
    """扫描版 PDF：整页为图片，验证PDF渲染 + OCR。"""
    img_path = OUT / "_benefits_scan.png"
    make_poster(img_path, [
        "星海通信 2024 年会员权益清单",
        "1. 青春卡用户每月可领取视频会员月卡 1 张",
        "2. 星耀卡用户每月可领取视频会员月卡 2 张及云盘 200GB",
        "3. 会员权益需在每月 5 日前手动领取，逾期不补",
        "4. 权益有效期为领取当日 起 30 天",
    ], size=(1000, 520), title="")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=420)
    page.insert_image(pymupdf.Rect(20, 20, 575, 400), filename=str(img_path))
    out = OUT / "星海通信2024年会员权益清单（扫描件）.pdf"
    doc.save(str(out))
    doc.close()
    return out


def build_old_2018() -> Path:
    img_path = OUT / "_poster_2018.png"
    make_poster(img_path, [
        "暑期校园礼包加赠规则（2018 年旧版）",
        "1. 办理 59 元青春卡，首月加赠 10GB 国内流量",
        "2. 礼包有效期为 15 天",
        "3. 活动截止日期：2018 年 9 月 30 日",
    ], title="")
    doc = Document()
    doc.add_heading("星海通信 2018 年校园套餐旧版资费", level=0)
    doc.add_paragraph("1. 青春卡月租多少钱？")
    doc.add_paragraph("青春卡月租 59 元，包含 20GB 国内通用流量和 150 分钟国内通话。")
    doc.add_paragraph("本资料为 2018 年旧版口径，仅供历史对比。")
    doc.add_paragraph("2018 年活动海报：")
    doc.add_picture(str(img_path), width=Inches(5.2))
    doc.save(str(OUT / "星海通信2018年校园套餐旧版资费.docx"))
    return OUT / "星海通信2018年校园套餐旧版资费.docx"


def build_new_variant() -> Path:
    """未见过的新文档（换品牌/换价格），验证泛化。"""
    doc = Document()
    doc.add_heading("蓝鲸通信 2025 年家庭宽带业务手册（合成样例）", level=0)
    doc.add_paragraph("1. 蓝鲸宽带 300M 套餐多少钱一年？")
    doc.add_paragraph("蓝鲸宽带 300M 套餐年费 688 元，折合每月 55 元，免收安装调测费。")
    doc.add_paragraph("2. 蓝鲸宽带 300M 套餐的合约期是多久？")
    doc.add_paragraph("蓝鲸宽带 300M 套餐合约期为 24 个月，合约期内提前退网需补交剩余月份月费。")
    doc.add_paragraph("问：蓝鲸宽带可以办理移机吗？")
    doc.add_paragraph("答：可以。同城移机费为 50 元一次，移机后原线路合约继续有效。")
    doc.add_paragraph("客户说：你们宽带比别家贵：")
    doc.add_paragraph("蓝鲸 300M 年费 688 元含免费上门安装，算下来每月只要 55 元，而且网络稳定不掉线。")
    doc.save(str(OUT / "蓝鲸通信2025年家庭宽带业务手册.docx"))
    return OUT / "蓝鲸通信2025年家庭宽带业务手册.docx"


if __name__ == "__main__":
    for fn in (build_2024_main, build_2024_benefits_pdf, build_old_2018, build_new_variant):
        print("生成:", fn())
