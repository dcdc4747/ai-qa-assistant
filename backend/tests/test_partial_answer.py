"""P0-4 部分回答：模型同时返回 answerable=true 与 insufficient=true 时仍按部分回答走完整校验。"""
import json

from app.config import get_settings
from app.services.qa import QAEngine

TABLE_TEXT = ("| 套餐 | 月租 | 月流量 | 月通话 | 网内通话 | 合约期 | 宽带权益 |\n"
              "| --- | --- | --- | --- | --- | --- | --- |\n"
              "| 5G 68元 | 68元/月 | 120G/月 | 650分钟/月 | 700分钟 | 12个月 | 免费使用 |\n"
              "| 5G+ 88元 | 88元/月 | 200G/月 | 800分钟/月 | 700分钟 | 12个月 | 免费使用 |")


def _evidence():
    return [{"evidence_id": "E1", "chunk_id": "c1", "doc_id": "d1", "doc_name": "材料.docx", "page": 3,
             "section": "资费", "year": "2024", "version": "", "type": "table", "text": TABLE_TEXT,
             "ocr_conf": None, "scores": {"rerank": 0.5}}]


def test_partial_answer_with_insufficient_flag_still_validated(temp_app, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://fake.local/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    get_settings.cache_clear()
    engine = QAEngine()
    payload = {"answerable": True, "insufficient": True, "answer": "5G+套餐月租为88元。",
               "claims": [{"text": "5G+套餐月租为88元。", "evidence_ids": ["E1"]}],
               "refusal_reason": "", "missing_facts": ["5G+套餐的合约期"]}
    calls = []

    def fake_llm(question, evidence, ev_for_prompt, feedback):
        calls.append(feedback)
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(engine, "_call_llm", fake_llm)
    res = engine.ask("5G+套餐的月租是多少？另外它的合约期是多久？", evidence_override=_evidence())
    assert res["refused"] is False and res["partial"] is True
    assert res["evidence_status"] == "VERIFIED"
    assert res["missing_facts"] == ["5G+套餐的合约期"]
    assert res["claims"] == [{"text": "5G+套餐月租为88元。", "evidence_ids": ["E1"]}]
    assert res["validation"]["passed"] is True
    assert len(calls) == 1  # 一次通过，无需重写


def test_partial_answer_with_fabricated_number_is_rejected(temp_app, monkeypatch):
    """忽略 insufficient 标记不等于放松校验：编造数字必须被数字绑定拦截并最终拒答。"""
    monkeypatch.setenv("LLM_BASE_URL", "http://fake.local/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    get_settings.cache_clear()
    engine = QAEngine()
    bad = {"answerable": True, "insufficient": True, "answer": "5G+套餐月租为99元。",
           "claims": [{"text": "5G+套餐月租为99元。", "evidence_ids": ["E1"]}],
           "refusal_reason": "", "missing_facts": ["5G+套餐的合约期"]}
    monkeypatch.setattr(engine, "_call_llm", lambda *a, **k: json.dumps(bad, ensure_ascii=False))
    res = engine.ask("5G+套餐的月租是多少？另外它的合约期是多久？", evidence_override=_evidence())
    assert res["refused"] is True
    assert res["evidence_status"] == "VALIDATION_FAILED"
    assert res["attempts"] == 2


def test_insufficient_without_answer_still_refuses(temp_app, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://fake.local/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    get_settings.cache_clear()
    engine = QAEngine()
    refuse = {"answerable": True, "insufficient": True, "answer": "", "claims": [],
              "refusal_reason": "关键事实缺失：证据不足", "missing_facts": []}
    monkeypatch.setattr(engine, "_call_llm", lambda *a, **k: json.dumps(refuse, ensure_ascii=False))
    res = engine.ask("5G+套餐的月租是多少？另外它的合约期是多久？", evidence_override=_evidence())
    assert res["refused"] is True
    assert res["evidence_status"] == "EVIDENCE_INCOMPLETE"


def test_single_fact_question_cannot_be_answered_partially(temp_app, monkeypatch):
    """非多子问题（如“宽带怎么装？”）缺所问事实时必须拒答，不得拿相邻事实做部分回答（T03 回归）。"""
    monkeypatch.setenv("LLM_BASE_URL", "http://fake.local/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    get_settings.cache_clear()
    engine = QAEngine()
    ev = [{"evidence_id": "E1", "chunk_id": "c1", "doc_id": "d1", "doc_name": "材料.docx", "page": 2,
           "section": "校园通信卡", "year": "2024", "version": "", "type": "text",
           "text": "申请激活校园通信卡后可获得校园网账号。校园宽带账号可同时供手机、电脑、平板等3台终端登录使用。",
           "ocr_conf": None, "scores": {"rerank": 0.5}}]
    partial = {"answerable": True, "insufficient": False, "answer": "申请激活校园通信卡后可获得校园网账号。",
               "claims": [{"text": "申请激活校园通信卡后可获得校园网账号。", "evidence_ids": ["E1"]}],
               "refusal_reason": "", "missing_facts": ["校园宽带的具体安装或开通步骤"]}
    monkeypatch.setattr(engine, "_call_llm", lambda *a, **k: json.dumps(partial, ensure_ascii=False))
    res = engine.ask("宽带怎么装？", evidence_override=ev)
    assert res["refused"] is True
    assert res["evidence_status"] == "EVIDENCE_INCOMPLETE"
    assert res["refusal_category"] == "key_fact_missing"
    assert "安装或开通步骤" in (res["refusal_reason"] or "")
    assert res["attempts"] == 2


def test_looks_multi_part_detection():
    assert QAEngine._looks_multi_part("5G+套餐的月租是多少？另外它的合约期是多久？") is True
    assert QAEngine._looks_multi_part("介绍一下5G+套餐的月租和是否支持国际漫游") is True
    assert QAEngine._looks_multi_part("5G+套餐月租多少钱、合约期多久、是否支持国际漫游？") is True
    assert QAEngine._looks_multi_part("5G+套餐包含多少全国流量、多少省内流量和多少定向流量？") is True
    assert QAEngine._looks_multi_part("5G套餐和5G+套餐的月租分别是多少？") is True
    assert QAEngine._looks_multi_part("宽带怎么装？") is False
    assert QAEngine._looks_multi_part("校园卡怎么办？") is False
    assert QAEngine._looks_multi_part("5G+套餐月租多少钱？") is False


def test_insufficient_category_uses_evidence_overlap_not_only_model_prefix():
    ev_card = [{"text": "校园通信卡产品说明：某职业学院校园卡（5G与5G+套餐）"}]
    ev_none = [{"text": "奖励办法：综合奖一等奖一名 800元"}]
    # 模型把“有相关内容但缺流程”写成“库中无相关内容”，应按证据重叠纠正为关键事实缺失
    assert QAEngine._classify_insufficient(
        "校园卡怎么办？", "库中无相关内容：未说明校园卡的办理、申请或开通步骤。", ev_card) == "key_fact_missing"
    # 库外问题（无字面重叠）仍判库中无相关内容
    assert QAEngine._classify_insufficient(
        "知识库没有的业务优惠是多少？", "库中无相关内容：未说明所指的业务优惠。", ev_none) == "no_relevant_content"
    assert QAEngine._classify_insufficient(
        "学校游泳馆的开放时间是？", "库中无相关内容：未提及学校游泳馆的开放时间。", ev_card) == "no_relevant_content"
    # 与证据零字面重叠的库外问题：即使模型写了“关键事实缺失”前缀，也判库中无相关内容（T05 回归）
    assert QAEngine._classify_insufficient(
        "知识库没有的业务优惠是多少？", "关键事实缺失：证据未说明用户所指的业务优惠及其金额。", ev_none) == "no_relevant_content"
    # 问题对象（学生公寓）在证据中有覆盖，只是缺“几点关门” → 关键事实缺失（sel_14 回归）
    ev_dorm = [{"text": "某职业学院一共有8个学生公寓，其中女生公寓5个、男生公寓4个。"}]
    assert QAEngine._classify_insufficient(
        "学生公寓几点关门？", "库中无相关内容：未提及学生公寓几点关门。", ev_dorm) == "key_fact_missing"
    # 问题对象（游泳馆）不在证据中，仅“学校/开放/时间”等通用词命中 → 库中无相关内容（sel_24）
    ev_open = [{"text": "新生服务系统问题汇总 开放时间（2025-07-01 00:00至2025-09-10 23:59）"}]
    assert QAEngine._classify_insufficient(
        "学校游泳馆的开放时间是？", "库中无相关内容：学校游泳馆的开放时间", ev_open) == "no_relevant_content"
    # 问题对象是“量子纠缠通信套餐”，仅“套餐/通信”通用词命中 → 库中无相关内容（sel_25）
    ev_pkg = [{"text": "校园通信卡产品说明：某职业学院校园卡（5G与5G+套餐）"}]
    assert QAEngine._classify_insufficient(
        "量子纠缠通信套餐多少钱？", "库中无相关内容：证据未提及量子纠缠通信套餐及其价格。", ev_pkg) == "no_relevant_content"
