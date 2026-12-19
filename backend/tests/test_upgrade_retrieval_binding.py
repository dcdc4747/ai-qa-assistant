"""P0-5 实体/属性/周期绑定、P1-1/P1-2 意图与改写、P1-4 指代消解的回归测试（纯函数，不触网）。"""
from app.services.query_understanding import classify_intent, generate_rewrites, resolve_reference, build_rewrite_plan, normalize_question


def test_intent_routes_purpose_procedure_materials():
    assert classify_intent("为什么办理校园卡？")["intent"] == "PURPOSE"
    assert classify_intent("校园卡怎么办理？")["intent"] == "PROCEDURE"
    assert classify_intent("办理校园卡需要什么材料？")["intent"] == "MATERIALS"
    assert classify_intent("5G+套餐月租多少钱？")["intent"] == "PRICE"
    assert classify_intent("5G套餐和5G+套餐的区别")["intent"] == "COMPARISON"
    assert classify_intent("宽带连不上怎么办")["intent"] == "TROUBLESHOOTING"
    assert classify_intent("新生礼包包含什么？")["intent"] == "MATERIALS"


def test_rewrites_keep_original_and_intent():
    plan = build_rewrite_plan("新生礼包包含什么？", "MATERIALS")
    assert plan[0] == normalize_question("新生礼包包含什么？")
    assert 2 <= len(plan) <= 3
    joined = " ".join(plan[1:])
    assert ("礼盒" in joined) or ("礼品" in joined)
    plan2 = build_rewrite_plan("校园卡怎么办？", "PROCEDURE")
    assert len(plan2) >= 2 and "办理" in " ".join(plan2[1:]) and "流程" in " ".join(plan2[1:])
    # 为什么办理 ≠ 如何办理：改写不能把 PURPOSE 改成流程
    rw = generate_rewrites("为什么办理校园卡？", "PURPOSE")
    assert all("流程" not in x and "怎么办理" not in x for x in rw)


def test_coreference_resolution_and_clarification():
    st_one = {"active_entities": ["5G+套餐"], "last_entity_confidence": 0.95}
    r = resolve_reference("那个套餐一个月多少钱？", st_one)
    assert r["is_reference"] and not r["clarify"] and r["resolved_question"].startswith("5G+套餐")
    # 多个候选 → 必须澄清
    st_two = {"active_entities": ["5G套餐", "5G+套餐"], "last_entity_confidence": 0.72}
    r2 = resolve_reference("那个多少钱？", st_two)
    assert r2["clarify"] and set(r2["candidates"]) == {"5G套餐", "5G+套餐"}
    # 无先行词 → 澄清，不乱猜
    r3 = resolve_reference("那个套餐多少钱？", {})
    assert r3["clarify"]
    # “那 59 元的呢” → 价格指代
    r4 = resolve_reference("那59元的呢？", st_one)
    assert r4["resolution_type"] == "price_offer" and "59" in r4["resolved_question"]


def test_entity_binding_blocks_cross_package_and_wrong_fee():
    from app.services.validators import validate_entity_attribute_binding
    table = "| 套餐名称 | 月租 |\n| --- | --- |\n| 5G套餐 | 68元/月 |\n| 5G+套餐 | 88元/月 |"
    ev = {"E1": table}
    bad = validate_entity_attribute_binding([{"text": "5G套餐月租88元", "evidence_ids": ["E1"]}], ev)
    assert bad and "串套餐" in bad[0]
    good = validate_entity_attribute_binding([{"text": "5G+套餐月租88元", "evidence_ids": ["E1"]}], ev)
    assert good == []
    good2 = validate_entity_attribute_binding([{"text": "5G套餐月租68元", "evidence_ids": ["E1"]}], ev)
    assert good2 == []
    # 月租不能匹配安装调测费
    ev2 = {"E1": "校园宽带安装调测费一次性收取 100 元。"}
    bad2 = validate_entity_attribute_binding([{"text": "校园宽带月租100元", "evidence_ids": ["E1"]}], ev2)
    assert bad2
    # 年费 ≠ 月租
    ev3 = {"E1": "蓝鲸宽带 500M 套餐年费 688 元。"}
    bad3 = validate_entity_attribute_binding([{"text": "蓝鲸宽带500M套餐月租688元", "evidence_ids": ["E1"]}], ev3)
    assert bad3


def test_period_unit_whitelist():
    from app.services.validators import validate_numbers
    ev = {"E1": "蓝鲸宽带 300M 套餐年费 688 元，折合每月 55 元。"}
    # 每年 660 表述可匹配年费
    errs, _ = validate_numbers("年费688元/年", [{"text": "年费688元/年", "evidence_ids": ["E1"]}], ev)
    assert errs == []
    # 把年费当元/月 或 把折算月费当 688元/月 → 拒绝
    errs2, _ = validate_numbers("月租688元/月", [{"text": "月租688元/月", "evidence_ids": ["E1"]}], ev)
    assert errs2
    ev2 = {"E1": "青春卡月租 59 元。"}
    ok, _ = validate_numbers("月租59元/月", [{"text": "月租59元/月", "evidence_ids": ["E1"]}], ev2)
    assert ok == []
