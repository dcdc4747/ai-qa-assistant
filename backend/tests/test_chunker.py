from app.services.chunker import chunk_blocks, extract_year_version
from app.services.parser import Block


def test_numbered_question_without_answer_prefix():
    blocks = [Block(kind="text", text="1. 青春卡月租多少钱？\n青春卡月租 59 元，包含 30GB 流量。\n2. 可以办副卡吗？\n最多办理 2 张副卡。")]
    chunks = chunk_blocks(blocks)
    qa = [c for c in chunks if c.type == "qa"]
    assert len(qa) == 2
    assert qa[0].question == "青春卡月租多少钱？"
    assert "59 元" in qa[0].answer
    assert qa[1].question == "可以办副卡吗？"
    # 整条切分：问答在同一片里
    assert qa[0].answer.strip().endswith("流量。")


def test_colon_objection_with_script():
    blocks = [Block(kind="text", text="客户说：你们太贵了：\n您别只看月租，我们的套餐包含更多流量。\n\n下一段普通正文。")]
    chunks = chunk_blocks(blocks)
    qa = [c for c in chunks if c.type == "qa"]
    assert len(qa) == 1
    assert qa[0].question == "客户说：你们太贵了"
    assert "别只看月租" in qa[0].answer


def test_q_prefix_pair():
    blocks = [Block(kind="text", text="问：可以办副卡吗？\n答：可以，最多 2 张。")]
    chunks = chunk_blocks(blocks)
    assert len(chunks) == 1 and chunks[0].type == "qa"
    assert chunks[0].question == "可以办副卡吗？"
    assert chunks[0].answer == "可以，最多 2 张。"


def test_table_keeps_header_and_rows_and_splits_large_tables():
    header = "| 套餐名称 | 月租 |\n| --- | --- |"
    rows = [f"| 套餐{i} | {i}元 |" for i in range(120)]
    md = header + "\n" + "\n".join(rows)
    chunks = chunk_blocks([Block(kind="table", text=md, rows=[], meta={"rows": 121, "cols": 2})])
    assert len(chunks) > 1
    assert all(c.type == "table" for c in chunks)
    for c in chunks:
        # 每个分片都重复表头，保持表头-行对应
        assert c.text.splitlines()[0] == "| 套餐名称 | 月租 |"
        assert "| --- | --- |" in c.text


def test_ocr_chunk_low_confidence_warning():
    warnings: list[str] = []
    chunks = chunk_blocks([Block(kind="ocr", text="礼包首月加赠 20GB", page=3, ocr_conf=0.5, ocr_min_conf=0.4)], warnings)
    assert chunks[0].type == "ocr" and chunks[0].ocr_conf == 0.5
    assert chunks[0].meta["low_confidence"] is True
    assert warnings


def test_extract_year_version():
    y, v = extract_year_version("2024 年版 资费 v2.1 说明", "套餐手册.docx")
    assert y == "2024"
    assert v == "v2.1"
