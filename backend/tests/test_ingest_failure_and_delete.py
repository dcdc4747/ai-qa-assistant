import io

from docx import Document


def _docx_bytes() -> bytes:
    d = Document()
    d.add_paragraph("1. 青春卡月租多少钱？")
    d.add_paragraph("青春卡月租 59 元，包含 30GB 国内流量。")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_embedding_failure_marks_failed_and_no_chunks(temp_app, monkeypatch):
    from app.services import ingest
    from app.services.embedding import EmbeddingError, EmbeddingService

    def boom(self, texts):
        raise EmbeddingError("模拟 Embedding 限流/失败")

    monkeypatch.setattr(EmbeddingService, "embed", boom)
    doc = ingest.save_upload("测试文档.docx", _docx_bytes())
    ingest.process_document(doc["id"])
    got = temp_app.get_document(doc["id"])
    # Embedding 失败绝不能标记为 ready，也不能留下可被检索的切片
    assert got["status"] == "failed"
    assert "Embedding" in got["error"]
    assert temp_app.count_chunks(doc["id"]) == 0


def test_success_then_delete_clears_index(temp_app, monkeypatch):
    from app.services import ingest
    from app.services.embedding import EmbeddingService

    monkeypatch.setattr(EmbeddingService, "embed", lambda self, texts: [[0.1] * 8 for _ in texts])
    doc = ingest.save_upload("测试文档.docx", _docx_bytes())
    ingest.process_document(doc["id"])
    got = temp_app.get_document(doc["id"])
    assert got["status"] == "ready"
    assert got["chunk_count"] >= 1
    assert got["year"] == "" or got["year"]  # 年份可为空或识别结果

    res = ingest.delete_document(doc["id"])
    assert res["deleted"] is True
    assert res["verified_not_retrievable"] is True
    assert temp_app.get_document(doc["id"]) is None
    assert temp_app.load_all_chunks_for_retrieval() == []


def test_unsupported_legacy_doc_is_rejected_not_faked(temp_app):
    from app.services import ingest

    doc = ingest.save_upload("旧版资料.doc", b"\xd0\xcf\x11\xe0legacy-binary")
    ingest.process_document(doc["id"])
    got = temp_app.get_document(doc["id"])
    assert got["status"] == "failed"
    # 假 .doc 字节会让 LibreOffice 转换失败（或缺少转换器/超时），错误信息必须明确且不留切片
    assert ("旧版" in got["error"]) or ("转换失败" in got["error"]) or ("docx" in got["error"])
    assert temp_app.count_chunks(doc["id"]) == 0
