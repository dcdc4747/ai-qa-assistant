"""B 档变体实测暴露的两个缺陷的回归测试。"""


def test_index_text_includes_doc_name_for_variant_schools():
    from app.services.retriever import Retriever

    c = {"doc_name": "金陵商贸职业学院_2025_手册.docx", "type": "qa", "question": "校园卡5G套餐月租多少元？",
         "answer": "校园卡5G套餐月租 68元。", "text": "问：校园卡5G套餐月租多少元？\n答：校园卡5G套餐月租 68元。"}
    idx = Retriever._index_text(c)
    assert "金陵商贸职业学院" in idx and "2025" in idx


def test_conflict_ignores_other_years_when_question_pins_year():
    from app.services.validators import conflict_years

    ev = [
        {"evidence_id": "E1", "doc_id": "d24", "doc_name": "金陵商贸_2024", "year": "2024", "text": "月租 38元", "scores": {"rerank": 0.99}},
        {"evidence_id": "E2", "doc_id": "d25", "doc_name": "金陵商贸_2025", "year": "2025", "text": "月租 68元", "scores": {"rerank": 0.98}},
    ]
    claims = [{"text": "2025年月租 68元", "evidence_ids": ["E2"]}]
    # 问题明确写 2025 年：只在该年份口径内判断，不因存在 2024 年证据而报冲突
    assert conflict_years(ev, ["E2"], claims, question="金陵商贸职业学院2025年校园卡5G套餐月租多少元？") == []
    # 问题未写年份：跨年份且数字不一致 → 冲突
    conf = conflict_years(ev, ["E2"], claims, question="金陵商贸职业学院校园卡5G套餐月租多少元？")
    assert len(conf) == 1 and conf[0]["year"] == "2024"


def test_question_year_premise_allowed_in_claims():
    from app.services.validators import validate_numbers

    ev = {"E5": "问：校园卡5G套餐月租多少元？ 答：校园卡5G套餐月租 68元。"}
    claims = [{"text": "2025年校园卡5G套餐月租为68元", "evidence_ids": ["E5"]}]
    errs, _ = validate_numbers("2025年校园卡5G套餐月租为68元", claims, ev, question="金陵商贸职业学院2025年校园卡5G套餐月租多少元？")
    assert errs == []
    # 非问题前提的年份不能凭空出现
    errs2, _ = validate_numbers("2023年校园卡5G套餐月租为68元", [{"text": "2023年月租68元", "evidence_ids": ["E5"]}], ev,
                                question="金陵商贸职业学院2025年校园卡5G套餐月租多少元？")
    assert errs2
