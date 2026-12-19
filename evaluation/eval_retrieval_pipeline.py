"""分层检索离线评估（P1-3 / P2-1）：真实 FastGPT + 真实索引（deploy/data），直接调用 RetrievalPipeline，不调 LLM。
标注方式：题目真值来自真实文档测试集/原文，gold chunk 由「真值关键短语在切片原文中出现」自动匹配（人工核对题干），
样本量 N<50（任务书建议≥50），因此指标仅作当前小库对比，不宣称达到正式验收。结果：evaluation/results/retrieval_metrics_after.json
"""
from __future__ import annotations
import json, os, re, sys, time
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = "../deploy/data"
sys.path.insert(0, str(ROOT / "backend"))
from app import db  # noqa: E402
from app.services.qa import QAEngine  # noqa: E402
from app.services.query_understanding import build_rewrite_plan, classify_intent, normalize_question  # noqa: E402

def norm(s): return re.sub(r"[\s，,。.；;：:、|（）()【】\[\]？?！!]", "", (s or "")).lower()

CASES = [
 ("5G+套餐月租多少钱？", ["88元"]), ("示例奖学金多少钱？", ["一等奖一名800元", "一等奖一名 800元"]),
 ("新生报到时间是哪一天？", ["2025年9月1日"]), ("新生服务系统开放时间是什么时候？", ["2025-07-01"]),
 ("报到地点在哪里？", ["示例路100号"]), ("接站当天在哪些车站设有接待处？", ["示例车站"]),
 ("二等奖学金多少钱？", ["二等奖两名450元"]), ("三等奖学金多少钱？", ["三等奖三名350元"]),
 ("学校在江苏省的示例代码有哪些？", ["1223", "1114", "1156"]), ("联合培养 联合培养项目分别和哪两所本科院校合作？", ["示例院校"]),
 ("5G+套餐包含多少全国流量、多少省内流量和多少定向流量？", ["30G全国流量"]),
 ("5G套餐包含多少分钟全国通话？", ["650分钟/月"]), ("5G+套餐的师生集团网通话是多少分钟？", ["700分钟"]),
 ("学校有哪些二级学院？", ["数字商务学院"]), ("入学纪念礼包充值100元可以选择几种礼品？", ["领取入学纪念时之韵礼盒"]),
 ("会员权益每月几号前要领取？", ["每月5日前"]), ("示例示例曲目的曲作者是谁？", ["李孝侯"]),
 ("学校西门南门有公交站吗？", ["校门附近设有公交站台"]), ("新生礼包包含什么？", ["时之韵礼盒", "必有所成礼盒"]),
 ("学生公寓床上用品配置表中棉絮盖胎的规格是多少？", ["200*150GM"]), ("学校公寓一共有几栋楼？", ["一共有8个学生公寓"]),
 ("学校招生录取规则是什么？", ["按分排序"]),
]
chunks = db.list_chunks("doc_a7f2358604884def")
def gold_for(facts):
    gs=[]
    for c in chunks:
        t=norm(c["text"])
        if any(norm(f) in t for f in facts):
            gs.append(c["id"])
    return gs
engine=QAEngine()
rows=[]; lat=[]
for q,facts in CASES:
    gold=gold_for(facts)
    ii=classify_intent(q); rewrites=build_rewrite_plan(q, ii["intent"])
    t=time.perf_counter(); r=engine.pipeline.search(q, rewrites=rewrites, intent=ii["intent"]); ms=round((time.perf_counter()-t)*1000,1); lat.append(ms)
    dbg=r.get("debug") or {}
    v=[x["chunk_id"] for x in dbg.get("vector_candidates",[])]
    b=[x["chunk_id"] for x in dbg.get("bm25_candidates",[])]
    m=[x["chunk_id"] for x in dbg.get("merged_candidates",[])]
    rr=[x["chunk_id"] for x in dbg.get("reranked_candidates",[])]
    fin=[e["chunk_id"] for e in r.get("evidence",[])]
    gold_set=set(gold)
    def rank(lst):
        return next((i+1 for i,c in enumerate(lst) if c in gold_set), None)
    rv,rb,rm,rrk,rf=rank(v),rank(b),rank(m),rank(rr),rank(fin)
    hit10=bool(rrk and rrk<=10)
    rows.append({"question":q,"gold_facts":facts,"gold_chunk_ids":gold,"gold_n":len(gold),
                 "intent":ii["intent"],"rewrites":rewrites,
                 "vector_rank":rv,"bm25_rank":rb,"merged_rank":rm,"reranked_rank":rrk,"final_evidence_rank":rf,
                 "vector_candidates":v[:30],"bm25_candidates":b[:30],"merged_candidates":m[:50],"reranked_candidates":rr[:50],
                 "final_evidence":[e["chunk_id"] for e in r.get("evidence",[])],
                 "final_evidence_expanded":[(e["chunk_id"],e.get("expand_role")) for e in r.get("evidence",[])],
                 "sufficiency": dbg.get("counts",{}), "ms":ms, "mode":r.get("retrieval_mode"), "warnings":r.get("warnings",[])})
    print(f"{'HIT' if rf else 'MISS'} gold={len(gold)} vec={rv} bm25={rb} merged={rm} rerank={rrk} final={rf} | {q[:30]} | {ms}ms")
def recall_at(lst_rank_list, k): return sum(1 for x in lst_rank_list if x and x<=k)/len(lst_rank_list)
def mrr_at(ranks,k): return sum((1.0/x if x and x<=k else 0.0) for x in ranks)/len(ranks)
def ndcg_at(ranks,k):
    # 二值相关（gold 任一命中即相关；该题 gold 集合按首个命中计），IDCG=1
    return sum((1.0/__import__('math').log2(x+1) if x and x<=k else 0.0) for x in ranks)/len(ranks)
rrks=[r["reranked_rank"] for r in rows]; vrs=[r["vector_rank"] for r in rows]; brs=[r["bm25_rank"] for r in rows]; mrs=[r["merged_rank"] for r in rows]
summary={"N":len(rows),"labeled_gold_nonempty":sum(1 for r in rows if r['gold_n']>0),
  "note":"自动 gold（真值短语匹配切片文本）；N<50 未达正式标注集要求；Recall@k 以 rerank 排序候选为检索结果，另附 vector/BM25/merged 命中",
  "Recall@10(reranked)":round(recall_at(rrks,10),3),"Recall@30(reranked)":round(recall_at(rrks,30),3),"Recall@50(reranked)":round(recall_at(rrks,50),3),
  "Recall@30(vector)":round(recall_at(vrs,30),3),"Recall@30(bm25)":round(recall_at(brs,30),3),"Recall@50(merged)":round(recall_at(mrs,50),3),
  "MRR@10":round(mrr_at(rrks,10),3),"nDCG@10(binary)":round(ndcg_at(rrks,10),3),
  "final_evidence_gold_coverage":round(recall_at([r['final_evidence_rank'] for r in rows],999),3),
  "latency_ms":{"mean":round(sum(lat)/len(lat),1),"p50":round(sorted(lat)[len(lat)//2],1),"p95":round(sorted(lat)[int(len(lat)*0.95)-1],1)}}
out={"generated_at":datetime.now().isoformat(timespec="seconds"),"summary":summary,"rows":rows}
(ROOT/"evaluation/results/retrieval_metrics_after.json").write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding="utf-8")
print("SUMMARY",json.dumps(summary,ensure_ascii=False))
