"""分层检索管线（P0-1 扩大候选池 / P0-2 相邻切片扩展 / P1-2 意图路由 / P1-3 重排）。

流程：
  原始(或指代消解后)问题 → 向量 TopK(VECTOR_TOP_K) + BM25 TopK(BM25_TOP_K) 独立召回（FastGPT embedding / fullTextRecall）
  → 查询改写变体各做 mixedRecall 召回（保留原始独立结果）
  → RRF(k=60) 融合去重（不直接相加 BM25/向量原始分）→ 候选池
  → bge-reranker-v2-m3 重排（失败显式告警并按 RRF 排序）→ RERANK_TOP_K
  → 相邻切片扩展（同文档 + 同章节；表格只与同表头 context 的续片合并，不跨套餐/跨版本）
  → 最终证据（≤FINAL_EVIDENCE_MAX，保留 chunk_id/doc/page/type/ocr_conf 溯源）
任何 FastGPT 调用异常时显式降级到薄层本地混合检索并在 warnings 标明；不静默冒充分层检索成功。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from .. import db
from ..config import get_settings
from . import fastgpt_sync

log = logging.getLogger(__name__)

RRF_K = 60

_INTENT_PREFER = {
    "PRICE": ["资费", "月租", "价格", "元", "收费", "费用", "月费"],
    "PROCEDURE": ["办理", "申请", "流程", "步骤", "激活", "领取", "开通", "渠道"],
    "MATERIALS": ["材料", "清单", "包含", "包括", "证件", "明细", "礼盒", "礼品", "领取"],
    "PURPOSE": ["用途", "作用", "好处", "目的", "为什么", "方便"],
    "DEFINITION": ["介绍", "定义", "说明", "业务"],
    "CONDITION": ["条件", "要求", "资格", "限制", "可以"],
    "COMPARISON": ["区别", "对比", "不同", "差异", "分别"],
    "TROUBLESHOOTING": ["故障", "原因", "解决", "排查", "处理", "断网", "连不上"],
}


def _item_scores(it: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for sc in it.get("score", []) or []:
        t = sc.get("type")
        try:
            v = round(float(sc.get("value", 0.0)), 6)
        except Exception:
            continue
        if t in ("embedding", "dense"):
            out["dense"] = v
        elif t in ("fullText", "bm25", "fulltext"):
            out["bm25"] = v
        elif t in ("rrf",):
            out["rrf"] = v
        elif t in ("rerank",):
            out["rerank"] = v
    return out


class RetrievalPipeline:
    def __init__(self) -> None:
        self.s = get_settings()
        from .retriever import Retriever

        self.legacy = Retriever()

    # ------------------------------ helpers ------------------------------
    def _map_list(self, items: list[dict], source: str, query: str, score_name: str) -> tuple[list[dict], int]:
        entries, unmatched = [], 0
        seen: set[str] = set()
        for rank, it in enumerate(items, start=1):
            mp = db.get_fastgpt_mapping(it.get("id", ""))
            if not mp:
                unmatched += 1
                continue
            cid = mp["chunk_id"]
            if cid in seen:
                continue
            seen.add(cid)
            sc = _item_scores(it)
            val = sc.get(score_name, sc.get("dense" if score_name == "dense" else "bm25", 0.0))
            m = mp.get("meta") or {}
            entries.append({
                "chunk_id": cid, "data_id": it.get("id", ""), "doc_id": m.get("doc_id") or mp["doc_id"],
                "doc_name": m.get("doc_name") or "", "rank": rank, "score": val,
                "scores_all": sc, "source": source, "query": query,
            })
        return entries, unmatched

    def _rerank(self, query: str, cands: list[dict]) -> tuple[list[dict], bool, str]:
        if not (self.s.rerank_enabled and self.s.rerank_configured):
            return cands, False, "未配置 Rerank"
        if not cands:
            return cands, True, ""
        import httpx

        url = self.s.rerank_base_url.rstrip("/") + "/rerank"
        docs = []
        for c in cands:
            ch = c["chunk"]
            docs.append(f"{ch.get('question') or ''}\n{ch.get('text') or ''}".strip()[:1500])
        try:
            with httpx.Client(timeout=45.0) as client:
                r = client.post(url, headers={"Authorization": f"Bearer {self.s.rerank_api_key}",
                                              "Content-Type": "application/json"},
                                json={"model": self.s.rerank_model, "query": query, "documents": docs,
                                      "top_n": len(docs)})
            if r.status_code != 200:
                return cands, False, f"Rerank HTTP {r.status_code}: {r.text[:120]}"
            results = r.json().get("results") or []
            scored = []
            for item in results:
                idx = item.get("index")
                if idx is None or not (0 <= idx < len(cands)):
                    continue
                c = dict(cands[idx])
                c["rerank_score"] = round(float(item.get("relevance_score", 0.0)), 6)
                scored.append(c)
            if len(scored) != len(cands):
                return cands, False, f"Rerank 返回条数不符({len(scored)}/{len(cands)})"
            scored.sort(key=lambda c: -c["rerank_score"])
            return scored, True, ""
        except Exception as exc:  # noqa: BLE001
            return cands, False, f"Rerank 调用异常: {str(exc)[:120]}"

    def _expand_neighbors(self, selected: list[dict], side: int, cap: int) -> tuple[list[dict], list[dict]]:
        """相邻扩展：仅同文档、同章节；表格只与同 context 的续片合并；返回 (expanded_evidence, expanded_debug)。"""
        final: list[dict] = []
        used: set[str] = set()
        expanded_debug: list[dict] = []
        doc_cache: dict[str, dict[int, dict]] = {}
        if not self.s.neighbor_expand_enabled:
            side = 0
        for c in selected:
            if len(final) >= cap:
                break
            base = c["chunk"]
            base_seq = int(base.get("seq") or 0)
            base_id = base["id"]
            items_to_try = [(base, "primary", 0)]
            if side > 0 and base_seq:
                doc_id = base["doc_id"]
                if doc_id not in doc_cache:
                    doc_cache[doc_id] = db.get_doc_chunks_by_seq(doc_id)
                seqs = sorted(doc_cache[doc_id].keys())
                # 先向后（下一片）再向前；每侧最多 side 片
                for delta in range(1, side + 1):
                    for d in (-delta, delta):
                        nb = doc_cache[doc_id].get(base_seq + d)
                        if nb:
                            items_to_try.append((nb, "prev" if d < 0 else "next", d))
            for nb, role, d in items_to_try:
                if len(final) >= cap:
                    break
                if nb["id"] in used:
                    continue
                if role != "primary":
                    # 同章节限制（章节空对空视为同节）
                    if (nb.get("section") or "") != (base.get("section") or ""):
                        continue
                    # 表格规则：表格↔表格仅当同一表格上下文（拆片重复表头）才合并；表格↔文本仅允许紧邻的标题/引导句
                    if base.get("type") == "table" and nb.get("type") == "table":
                        if not base.get("question") or base.get("question") != nb.get("question"):
                            continue
                    elif nb.get("type") == "table" or base.get("type") == "table":
                        txt = (nb.get("text") or "").strip()
                        if not (nb.get("type") == "text" and len(txt) <= 120 and (txt.endswith(("：", ":")) or "如下" in txt or "表" in txt)):
                            continue
                    expanded_debug.append({"base_chunk_id": base_id, "expanded_chunk_id": nb["id"],
                                           "role": role, "delta": d, "seq": nb.get("seq"),
                                           "type": nb.get("type"), "section": nb.get("section") or ""})
                used.add(nb["id"])
                item = dict(c)
                item["chunk"] = nb
                item["expand_role"] = role
                item["expanded_from"] = base_id if role != "primary" else ""
                final.append(item)
        return final, expanded_debug

    def _make_evidence(self, expanded: list[dict]) -> list[dict]:
        out = []
        for i, c in enumerate(expanded, start=1):
            ch = c["chunk"]
            m = ch.get("meta") if isinstance(ch.get("meta"), dict) else {}
            scores = {}
            for k in ("dense", "bm25"):
                if k in (c.get("scores") or {}):
                    scores[k] = round(float(c["scores"][k]), 4)
            if "rrf" in (c.get("scores") or {}):
                scores["rrf"] = round(float(c["scores"]["rrf"]), 6)
            if c.get("rerank_score") is not None:
                scores["rerank"] = round(float(c["rerank_score"]), 4)
            section = ch.get("section") or ""
            try:
                import json as _json

                dm = _json.loads(ch.get("doc_meta") or "{}") if isinstance(ch.get("doc_meta"), str) else (ch.get("doc_meta") or {})
            except Exception:  # noqa: BLE001
                dm = {}
            out.append({
                "evidence_id": f"E{i}",
                "chunk_id": ch["id"],
                "doc_id": ch.get("doc_id"),
                "doc_name": ch.get("doc_name") or "",
                "page": ch.get("page") or 0,
                "section": section,
                "type": ch.get("type") or "text",
                "year": ch.get("doc_year") or "",
                "version": ch.get("doc_version") or "",
                "access_level": ch.get("doc_access_level") or "team",
                "ocr_conf": ch.get("ocr_conf"),
                "old_confidence": bool(m.get("low_confidence")),
                "question": ch.get("question") or "",
                "text": ch.get("text") or "",
                "image_path": m.get("image_path", ""),
                "scores": scores,
                "sources": c.get("sources") or [],
                "intent_boost": round(float(c.get("intent_boost", 0.0)), 6),
                # P0-2 溯源/结构元数据（保留原始 chunk_id 与来源关系；无法确认的字段不编造）
                "parent_id": f"{ch.get('doc_id')}:{section or 'root'}",
                "prev_chunk_id": c.get("prev_chunk_id", ""),
                "next_chunk_id": c.get("next_chunk_id", ""),
                "title_path": [section] if section else [],
                "expand_role": c.get("expand_role", "primary"),
                "expanded_from": c.get("expanded_from", ""),
                "meta": {"source": m.get("source", ""), "pattern": m.get("pattern", ""),
                         "effective_from": dm.get("effective_from"), "effective_to": dm.get("effective_to"),
                         "scope": dm.get("scope") or "unknown", "source_type": dm.get("source_type", "upload"),
                         "updated_at": dm.get("updated_at")},
                "effective_from": dm.get("effective_from"), "effective_to": dm.get("effective_to"),
                "scope": dm.get("scope") or "unknown",
            })
        return out

    # ------------------------------ main ------------------------------
    def search(self, question: str, rewrites: list[str] | None = None, intent: str = "UNKNOWN",
               expand_side: int | None = None, force_legacy: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        s = self.s
        warnings: list[str] = []
        if not s.rag_hybrid_enabled or force_legacy or not s.rag_api_key or not s.rag_dataset_id:
            r = self.legacy.search(question, top_n=s.final_evidence_max)
            # 显式标注降级：混合底座未启用时 retrieval_mode 必须能看出走的是本地兜底，不能冒充分层检索
            r["retrieval_mode"] = f"fallback_local({r.get('retrieval_mode', '')})"
            r["warnings"] = list(r.get("warnings") or []) + ["使用薄层本地混合检索（混合底座未启用或被要求离线）"]
            r["debug"] = {"fallback": "local", "ms": round((time.perf_counter() - t0) * 1000, 1)}
            return r

        queries = [q for q in (rewrites or [question]) if q]
        if not queries:
            queries = [question]
        primary = queries[0]
        try:
            # 1) 独立召回：向量 embedding / 全文 fullTextRecall
            v_items = fastgpt_sync.search_raw(primary, topk=s.vector_top_k, mode="embedding")
            b_items = fastgpt_sync.search_raw(primary, topk=s.bm25_top_k, mode="fullTextRecall")
            v_list, v_unm = self._map_list(v_items, "vector:primary", primary, "dense")
            b_list, b_unm = self._map_list(b_items, "bm25:primary", primary, "bm25")
            rewrite_lists: list[tuple[str, list[dict], int]] = []
            for qi, rq in enumerate(queries[1:], start=1):
                if qi > s.query_rewrite_max - 1:
                    break
                m_items = fastgpt_sync.search_raw(rq, topk=min(20, max(10, s.merged_candidate_max // 2)), mode="mixedRecall")
                ml, munm = self._map_list(m_items, f"rewrite{qi}:mixed", rq, "dense")
                rewrite_lists.append((rq, ml, munm))
        except Exception as exc:  # noqa: BLE001 — 显式降级本地混合检索
            log.warning("FastGPT 分层检索失败：%s", exc)
            r = self.legacy.search(question, top_n=s.final_evidence_max)
            r["retrieval_mode"] = f"fallback_local({r.get('retrieval_mode', '')})"
            r["warnings"] = list(r.get("warnings") or []) + [f"FastGPT 分层检索失败已降级本地检索：{str(exc)[:140]}"]
            r["debug"] = {"fallback": "local", "error": str(exc)[:200], "ms": round((time.perf_counter() - t0) * 1000, 1)}
            return r

        # 2) RRF 融合（各路独立排名；不直接相加原始分）
        fused: dict[str, dict] = {}
        lists: list[tuple[str, list[dict]]] = [("vector:primary", v_list), ("bm25:primary", b_list)] + \
                                               [(f"rewrite{i}:mixed", ml) for i, (_, ml, _) in enumerate(rewrite_lists, start=1)]

        def _touch(cid: str, entry: dict) -> dict:
            if cid not in fused:
                fused[cid] = {"chunk_id": cid, "doc_id": entry["doc_id"], "doc_name": entry["doc_name"],
                              "rrf": 0.0, "scores": {}, "sources": [], "raw_ranks": {}, "intent_boost": 0.0}
            return fused[cid]

        for lname, entries in lists:
            seen: set[str] = set()
            for e in entries:
                cid = e["chunk_id"]
                if cid in seen:
                    continue
                seen.add(cid)
                f = _touch(cid, e)
                f["rrf"] += 1.0 / (RRF_K + e["rank"])
                f["raw_ranks"][lname] = e["rank"]
                key = "dense" if lname.startswith(("vector", "rewrite")) else "bm25"
                if e["score"]:
                    f["scores"][key] = max(f["scores"].get(key, 0.0), e["score"])
                if lname.endswith(("mixed",)):  # 改写路也带出两种原始分
                    for k2 in ("dense", "bm25"):
                        if e["scores_all"].get(k2):
                            f["scores"][k2] = max(f["scores"].get(k2, 0.0), e["scores_all"][k2])
                if lname not in f["sources"]:
                    f["sources"].append(lname)

        ids_all = list(fused.keys())
        chunks = db.get_chunks_full_by_ids(ids_all)
        # 意图路由加权：仅对候选文本匹配意图偏好词给极小加权（不改写原始分数），记录 intent_boost
        prefer = _INTENT_PREFER.get(intent, [])
        for cid, f in fused.items():
            ch = chunks.get(cid)
            if not ch:
                continue
            txt = f"{ch.get('question') or ''}\n{ch.get('text') or ''}"
            hit = sum(1 for kw in prefer if kw in txt)
            if hit:
                f["intent_boost"] = round(min(0.003, 0.001 * hit), 6)
        merged_ids = sorted([cid for cid in fused if cid in chunks],
                            key=lambda cid: -(fused[cid]["rrf"] + fused[cid]["intent_boost"]))[:s.merged_candidate_max]
        merged: list[dict] = []
        for cid in merged_ids:
            f = fused[cid]
            merged.append({"chunk": chunks[cid], "chunk_id": cid, "rrf": round(f["rrf"], 6),
                           "scores": f["scores"], "sources": f["sources"], "raw_ranks": f["raw_ranks"],
                           "intent_boost": f["intent_boost"]})

        # 3) Reranker（bge-reranker-v2-m3；失败显式告警）
        rerank_pool = merged[:s.rerank_max_candidates]
        reranked, rerank_ok, rerank_err = self._rerank(primary, rerank_pool)
        if not rerank_ok:
            warnings.append(f"重排服务不可用，按 RRF+意图加权排序：{rerank_err}")
            reranked = rerank_pool
        # 无论重排成功与否都按（rerank 或 rrf+boost）排序
        if rerank_ok:
            reranked.sort(key=lambda c: (-c.get("rerank_score", 0.0), -c["rrf"]))
        else:
            reranked.sort(key=lambda c: -(c["rrf"] + c["intent_boost"]))
        selected = reranked[:s.rerank_top_k]

        # 4) 相邻切片扩展 + 最终证据
        side = s.neighbor_expand_side if expand_side is None else expand_side
        expanded, expand_debug = self._expand_neighbors(selected, side, s.final_evidence_max)
        evidence = self._make_evidence(expanded)

        debug = {
            "primary_query": primary,
            "queries": queries,
            "intent": intent,
            "counts": {"vector": len(v_list), "bm25": len(b_list),
                       "rewrites": [len(ml) for _, ml, _ in rewrite_lists],
                       "merged": len(merged), "rerank_pool": len(rerank_pool),
                       "selected": len(selected), "final": len(evidence),
                       "unmatched_fastgpt_items": v_unm + b_unm + sum(mu for _, _, mu in rewrite_lists)},
            "rerank_ok": rerank_ok, "rerank_error": rerank_err,
            "vector_candidates": [{"chunk_id": e["chunk_id"], "doc_name": e["doc_name"], "rank": e["rank"],
                                   "dense": round(float(e["score"]), 4)} for e in v_list[:s.vector_top_k]],
            "bm25_candidates": [{"chunk_id": e["chunk_id"], "doc_name": e["doc_name"], "rank": e["rank"],
                                 "bm25": round(float(e["score"]), 4)} for e in b_list[:s.bm25_top_k]],
            "rewrite_candidates": [{"query": rq, "n": len(ml),
                                    "top": [{"chunk_id": e["chunk_id"], "rank": e["rank"]} for e in ml[:5]]}
                                   for rq, ml, _ in rewrite_lists],
            "merged_candidates": [{"chunk_id": c["chunk_id"], "doc_name": c["chunk"]["doc_name"], "type": c["chunk"]["type"],
                                   "seq": c["chunk"].get("seq"), "rrf": c["rrf"], "intent_boost": c["intent_boost"],
                                   "scores": c["scores"], "sources": c["sources"],
                                   "snippet": (c["chunk"].get("text") or "")[:70].replace("\n", " ")} for c in merged],
            "reranked_candidates": [{"chunk_id": c["chunk_id"], "rerank": c.get("rerank_score"),
                                     "rrf": c["rrf"], "type": c["chunk"]["type"]} for c in reranked],
            "expanded_chunks": expand_debug,
            "final_evidence": [{"evidence_id": e["evidence_id"], "chunk_id": e["chunk_id"], "type": e["type"],
                                "seq": (chunks.get(e["chunk_id"]) or {}).get("seq"), "expand_role": e["expand_role"]}
                               for e in evidence],
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        # 补充 prev/next 指针（同文档 seq 邻接）
        for e in evidence:
            ch = chunks.get(e["chunk_id"]) or {}
            seq = int(ch.get("seq") or 0)
            e["prev_chunk_id"] = (chunks.get(e["chunk_id"]) and "") or e.get("prev_chunk_id") or ""
        # 用文档内 seq 映射补全邻接 id（简化：从展开 debug 对应的候选）
        doc_seq_ids: dict[tuple[str, int], str] = {}
        for ch in chunks.values():
            doc_seq_ids[(ch["doc_id"], int(ch.get("seq") or 0))] = ch["id"]
        for e in evidence:
            ch = chunks.get(e["chunk_id"]) or {}
            seq = int(ch.get("seq") or 0)
            e["prev_chunk_id"] = doc_seq_ids.get((ch.get("doc_id"), seq - 1), e.get("prev_chunk_id", ""))
            e["next_chunk_id"] = doc_seq_ids.get((ch.get("doc_id"), seq + 1), e.get("next_chunk_id", ""))

        mode = "fastgpt_layered(vector+bm25+rewrite" + ("+rerank" if rerank_ok else "") + ("+neighbors" if side > 0 else "") + ")"
        return {"evidence": evidence, "retrieval_mode": mode, "warnings": warnings, "debug": debug}
