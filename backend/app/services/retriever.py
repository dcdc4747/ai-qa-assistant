"""混合检索：BM25 关键词 + 向量（bge-m3）余弦 + RRF 融合 + 可选 bge-reranker 重排。"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

import numpy as np

from .. import db
from ..config import get_settings
from .embedding import EmbeddingError, EmbeddingService

log = logging.getLogger(__name__)

_retr_lock = threading.Lock()
_cache: dict[str, Any] = {"version": -1}

_PUNCT_RE = re.compile(r"[\s\u3000]+")
_KEEP_RE = re.compile(r"^[\w\u4e00-\u9fff]+$", re.UNICODE)


def tokenize(text: str) -> list[str]:
    import jieba

    text = text.lower()
    toks = [t.strip() for t in jieba.lcut_for_search(text) if t.strip() and _KEEP_RE.match(t.strip())]
    # 单字权重低，但保留数字与英文
    return toks or [c for c in text if not c.isspace()]


class Retriever:
    def __init__(self) -> None:
        self.s = get_settings()

    def _load_index(self) -> dict[str, Any] | None:
        with _retr_lock:
            if _cache["version"] == db.STORE_VERSION and "chunks" in _cache:
                return _cache if _cache["chunks"] else None
            chunks = db.load_all_chunks_for_retrieval()
            if not chunks:
                _cache.clear()
                _cache["version"] = db.STORE_VERSION
                _cache["chunks"] = []
                return None
            from rank_bm25 import BM25Okapi

            texts = [self._index_text(c) for c in chunks]
            corpus = [tokenize(t) for t in texts]
            bm25 = BM25Okapi(corpus)
            vecs, vec_idx = [], []
            for idx, c in enumerate(chunks):
                if c.get("embed") and c.get("dim"):
                    vecs.append(np.frombuffer(c["embed"], dtype=np.float32))
                    vec_idx.append(idx)
            matrix = np.vstack(vecs) if vecs else None
            if matrix is not None:
                norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                matrix = matrix / norms
            _cache.update({"version": db.STORE_VERSION, "chunks": chunks, "bm25": bm25,
                           "matrix": matrix, "vec_idx": vec_idx})
            return _cache

    @staticmethod
    def _index_text(c: dict) -> str:
        # 文档名（含学校/年份等对象标识）参与关键词与向量索引，避免同模板变体张冠李戴
        parts = [c.get("doc_name") or "", c.get("question") or "", c.get("answer") or "", c.get("text") or ""]
        if c.get("type") == "table" and c.get("question"):
            parts.append(c["question"])
        return "\n".join(p for p in parts if p)

    def _rerank(self, query: str, cands: list[dict]) -> tuple[list[dict], bool]:
        """返回 (重排后的候选, 是否成功使用 rerank)。"""
        if not (self.s.rerank_enabled and self.s.rerank_configured) or not cands:
            return cands, False
        import httpx

        url = self.s.rerank_base_url.rstrip("/") + "/rerank"
        docs = [self._index_text(c["chunk"])[:1500] for c in cands]
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.s.rerank_api_key}", "Content-Type": "application/json"},
                    json={"model": self.s.rerank_model, "query": query, "documents": docs,
                          "top_n": len(docs), "return_documents": False},
                )
            if resp.status_code != 200:
                log.warning("Rerank 调用失败 HTTP %s: %s", resp.status_code, resp.text[:200])
                return cands, False
            results = resp.json().get("results", [])
            out = []
            for r in results:
                idx = r.get("index")
                if idx is None or not (0 <= idx < len(cands)):
                    continue
                c = dict(cands[idx])
                c["scores"] = {**c["scores"], "rerank": float(r.get("relevance_score", 0.0))}
                out.append(c)
            if len(out) != len(cands):
                return cands, False
            return out, True
        except Exception as exc:  # 网络/服务异常：降级但不假装重排成功
            log.warning("Rerank 调用异常，降级为 RRF 排序: %s", exc)
            return cands, False

    def search(self, query: str, top_k: int | None = None, top_n: int | None = None,
               use_rerank: bool = True) -> dict[str, Any]:
        top_k = top_k or self.s.top_k
        top_n = top_n or self.s.rerank_top_n
        idx = self._load_index()
        if idx is None:
            return {"evidence": [], "retrieval_mode": "none", "warnings": ["知识库为空，未检索到任何内容"],
                    "candidates": []}

        chunks = idx["chunks"]
        warnings: list[str] = []

        # 1) BM25
        q_tokens = tokenize(query)
        bm25_scores = np.asarray(idx["bm25"].get_scores(q_tokens), dtype=np.float64)
        bm25_order = list(np.argsort(-bm25_scores))
        bm25_rank = {ci: r + 1 for r, ci in enumerate(bm25_order) if bm25_scores[ci] > 0}

        # 2) 向量
        dense_rank: dict[int, int] = {}
        dense_scores: dict[int, float] = {}
        dense_ok = False
        if idx.get("matrix") is not None:
            try:
                qv = np.asarray(EmbeddingService().embed_query(query), dtype=np.float32)
                n = np.linalg.norm(qv)
                if n > 0:
                    qv = qv / n
                sims = idx["matrix"] @ qv
                order = np.argsort(-sims)
                dense_ok = True
                for rank, pos in enumerate(order):
                    ci = idx["vec_idx"][int(pos)]
                    dense_scores[ci] = float(sims[int(pos)])
                    if rank < max(top_k * 4, 30):
                        dense_rank[ci] = rank + 1
            except (EmbeddingError, Exception) as exc:
                warnings.append(f"查询向量化失败，本次仅使用关键词检索：{exc}")
        else:
            warnings.append("索引中没有向量数据，仅使用关键词检索")

        # 3) RRF 融合
        k = 60
        fused: dict[int, float] = {}
        for ci, r in bm25_rank.items():
            fused[ci] = fused.get(ci, 0.0) + 1.0 / (k + r)
        for ci, r in dense_rank.items():
            fused[ci] = fused.get(ci, 0.0) + 1.0 / (k + r)
        ranked = sorted(fused.items(), key=lambda kv: -kv[1])[:max(20, top_k * 2)]
        # 仅在候选里没有 BM25 命中且向量失败时，才补充 dense 底部
        if not ranked and dense_scores:
            ranked = [(ci, 0.0) for ci in sorted(dense_scores, key=lambda c: -dense_scores[c])[:10]]

        cands: list[dict] = []
        for ci, rrf in ranked:
            c = chunks[ci]
            cands.append({"chunk": c, "scores": {"rrf": round(rrf, 6),
                                                  "bm25": round(float(bm25_scores[ci]), 4),
                                                  "dense": round(dense_scores.get(ci, 0.0), 4)}})

        rerank_used = False
        if use_rerank and cands:
            cands, rerank_used = self._rerank(query, cands)
            if not rerank_used and self.s.rerank_enabled and self.s.rerank_configured:
                warnings.append("重排服务不可用，本次按 RRF 融合分排序")
            elif rerank_used:
                cands.sort(key=lambda c: -c["scores"].get("rerank", 0.0))

        final = cands[:top_n]
        evidence = []
        for i, c in enumerate(final, start=1):
            ch = c["chunk"]
            ev = {
                "evidence_id": f"E{i}",
                "chunk_id": ch["id"],
                "doc_id": ch["doc_id"],
                "doc_name": ch["doc_name"],
                "page": ch.get("page") or 0,
                "section": ch.get("section") or "",
                "type": ch.get("type") or "text",
                "year": ch.get("year") or "",
                "version": ch.get("version") or "",
                "access_level": ch.get("access_level") or "team",
                "ocr_conf": ch.get("ocr_conf"),
                "old_confidence": bool((ch.get("meta") or {}).get("low_confidence")) if isinstance(ch.get("meta"), dict) else False,
                "question": ch.get("question") or "",
                "image_path": (ch.get("meta") or {}).get("image_path", "") if isinstance(ch.get("meta"), dict) else "",
                "text": ch.get("text") or "",
                "scores": c["scores"],
            }
            evidence.append(ev)

        mode = []
        mode.append("bm25")
        if dense_ok:
            mode.append("dense")
        if rerank_used:
            mode.append("rerank")
        return {
            "evidence": evidence,
            "retrieval_mode": "+".join(mode),
            "warnings": warnings,
            "candidates": [
                {"chunk_id": c["chunk"]["id"], "doc_name": c["chunk"]["doc_name"], "scores": c["scores"],
                 "preview": (c["chunk"].get("text") or "")[:160]}
                for c in cands[:max(10, top_n)]
            ],
        }
