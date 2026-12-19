"""P2 异常项（Mock 单测，不触达真实底座/真实模型）：FastGPT 超时降级、空检索、模型超时/格式错误。"""
import json

from app.config import get_settings
from app.services.qa import LLMCallError, QAEngine
from app.services.retrieval_pipeline import RetrievalPipeline

TABLE_EV = {
    "evidence_id": "E1", "chunk_id": "c1", "doc_id": "d1", "doc_name": "材料.docx", "page": 3, "section": "资费",
    "year": "2024", "version": "", "type": "table", "ocr_conf": None, "scores": {"rerank": 0.5},
    "text": "| 套餐资费 | 流量 |\n| --- | --- |\n| 5G+ 88元 | 200G/月 |",
}


def _fake_llm_env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://fake.local/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    get_settings.cache_clear()


def test_fastgpt_timeout_falls_back_to_local_with_explicit_warning(temp_app, monkeypatch):
    """FastGPT 检索异常 → 显式降级本地检索（retrieval_mode 含 fallback_local，warnings 明示），不静默冒充分层检索。"""
    monkeypatch.setenv("RAG_HYBRID_ENABLED", "true")
    monkeypatch.setenv("RAG_API_KEY", "test-rag-key")
    monkeypatch.setenv("RAG_DATASET_ID", "ds_test")
    get_settings.cache_clear()

    import app.services.retrieval_pipeline as rp
    import app.services.retriever as retriever_mod

    def boom(*a, **k):
        raise RuntimeError("ReadTimeout: fastgpt search timed out")

    monkeypatch.setattr(rp.fastgpt_sync, "search_raw", boom)
    monkeypatch.setattr(retriever_mod.Retriever, "search", lambda self, q, top_n=None: {
        "evidence": [dict(TABLE_EV)], "retrieval_mode": "bm25+dense", "warnings": [], "candidates": []})
    res = RetrievalPipeline().search("5G+套餐月租多少钱？")
    assert res["retrieval_mode"].startswith("fallback_local(")
    assert any("降级" in w or "失败" in w for w in res["warnings"])
    assert res["evidence"] and res["evidence"][0]["evidence_id"] == "E1"


def test_empty_retrieval_refuses_as_retrieval_miss(temp_app, monkeypatch):
    _fake_llm_env(monkeypatch)
    engine = QAEngine()
    res = engine.ask("知识库里没有的问题？", evidence_override=[])
    assert res["refused"] is True
    assert res["evidence_status"] == "RETRIEVAL_MISS"
    assert res["refusal_category"] == "no_relevant_content"
    assert res["claims"] == [] and res["citations"] == []
    assert "没有找到足够可靠" in res["answer"]


def test_model_timeout_retries_once_then_safe_refusal(temp_app, monkeypatch):
    _fake_llm_env(monkeypatch)
    engine = QAEngine()
    calls = []

    def timeout(*a, **k):
        calls.append(1)
        raise LLMCallError("ReadTimeout: model timed out")

    monkeypatch.setattr(engine, "_call_llm", timeout)
    res = engine.ask("5G+套餐月租多少钱？", evidence_override=[dict(TABLE_EV)])
    assert len(calls) == 2  # 失败重写一次
    assert res["refused"] is True
    assert res["evidence_status"] == "VALIDATION_FAILED"
    assert res["claims"] == [] and res["citations"] == []
    assert "模型调用失败" in res["refusal_reason"]
    # 异常时不返回任何未校验事实
    assert "60" not in res["answer"]


def test_model_garbage_output_retries_once_then_safe_refusal(temp_app, monkeypatch):
    _fake_llm_env(monkeypatch)
    engine = QAEngine()
    calls = []

    def garbage(*a, **k):
        calls.append(1)
        return "这不是 JSON，只是一段闲聊"

    monkeypatch.setattr(engine, "_call_llm", garbage)
    res = engine.ask("5G+套餐月租多少钱？", evidence_override=[dict(TABLE_EV)])
    assert len(calls) == 2
    assert res["refused"] is True
    assert res["evidence_status"] == "VALIDATION_FAILED"
    assert res["claims"] == [] and res["citations"] == []
    assert "不是合法 JSON" in res["refusal_reason"]


def test_invalid_evidence_id_in_claims_is_rejected(temp_app, monkeypatch):
    """模型编造不存在的证据编号 E99 → 引用查真拦截 → 重写后仍编造 → 安全拒答。"""
    _fake_llm_env(monkeypatch)
    engine = QAEngine()
    bad = {"answerable": True, "insufficient": False, "answer": "5G+套餐月租为88元。",
           "claims": [{"text": "5G+套餐月租为88元。", "evidence_ids": ["E99"]}],
           "refusal_reason": "", "missing_facts": []}
    monkeypatch.setattr(engine, "_call_llm", lambda *a, **k: json.dumps(bad, ensure_ascii=False))
    res = engine.ask("5G+套餐月租多少钱？", evidence_override=[dict(TABLE_EV)])
    assert res["refused"] is True
    assert res["evidence_status"] == "VALIDATION_FAILED"
    assert any("E99" in e for e in res["validation"]["errors"])
