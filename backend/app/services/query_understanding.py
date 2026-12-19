"""查询理解：规范化、业务意图识别、规则查询改写、多轮指代消解（P1-1/P1-2/P1-4）。

设计原则：
- 原始问题始终保留；改写只从问题本身与意图模板派生，不擅自加入用户未提出的业务条件，不改写「为什么→如何」。
- 意图识别为轻量规则+置信度；低于阈值退回 UNKNOWN / 通用检索，不强行套意图。
- 多轮只解析显式指代（那个套餐/它/第N种/那N元的呢）；多个候选或置信度不足时要求用户澄清，不猜测。
- 历史回答不作为本轮事实证据，事实仍由当前轮知识库证据 + 服务端校验决定。
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from ..config import get_settings

FW = {ord(c): ord(d) for c, d in zip("０１２３４５６７８９＋－．，％：；（）？！", "0123456789+-.,%:;()?!")}


def normalize_question(q: str) -> str:
    q = (q or "").translate(FW)
    q = re.sub(r"[ \t\u3000]+", " ", q).strip()
    return q.rstrip("？?。.!！ ")


# ---------------------------------- intent ----------------------------------
# (intent, weight, patterns)
_INTENT_RULES: list[tuple[str, float, list[str]]] = [
    ("TROUBLESHOOTING", 2.6, ["连不上", "上不了网", "断网", "故障", "坏了", "用不了", "无法上网", "报错", "不能上网", "不能用", "怎么解决", "没信号"]),
    ("MATERIALS", 2.1, ["需要什么材料", "需要哪些材料", "要什么材料", "要带什么", "带什么材料", "所需材料", "材料清单", "需要什么证件", "要哪些证件",
                        "包含什么", "包含哪些", "包括什么", "包括哪些", "有哪些", "有什么礼品", "有什么东西", "清单", "明细", "内容有哪些", "包含哪几种"]),
    ("PRICE", 2.2, ["多少钱", "价格", "资费", "月租", "年费", "费用", "收费", "贵不贵", "几块", "多少钱一个月", "一个月多少钱", "一年多少钱", "月费"]),
    ("COMPARISON", 2.1, ["区别", "对比", "差别", "差异", "哪个好", "有什么不同", "不同点", "分别多少钱", "分别包含"]),
    ("PROCEDURE", 2.0, ["怎么办", "怎么办理", "如何办理", "怎么申请", "如何申请", "怎么弄", "怎么操作", "怎么激活", "如何激活", "怎么领", "如何领取",
                        "怎么装", "怎么安装", "如何安装", "怎么装宽带", "办理流程", "申请流程", "安装流程", "流程", "步骤", "去哪办", "在哪里办", "办理渠道", "申请渠道", "怎么开通"]),
    ("PURPOSE", 2.2, ["为什么", "为何", "有什么用", "有啥用", "作用", "好处", "目的", "意义", "干嘛的", "干什么用", "为啥"]),
    ("CONDITION", 1.9, ["什么条件", "办理条件", "条件", "要求", "资格", "限制", "能不能", "可不可以", "可以吗", "需要满足"]),
    ("DEFINITION", 1.8, ["是什么", "什么意思", "啥意思", "定义", "介绍一下", "介绍", "是什么业务", "是什么卡"]),
]


def classify_intent(question: str) -> dict[str, Any]:
    q = normalize_question(question)
    scores: dict[str, list[str]] = {}
    for intent, wgt, pats in _INTENT_RULES:
        hits = [p for p in pats if p in q]
        if hits:
            scores.setdefault(intent, [])
            scores[intent].extend(hits)
    if not scores:
        return {"intent": "UNKNOWN", "confidence": 0.3, "matched": [], "threshold_met": False}
    # 每个命中词按规则权重计分；命中多个关键词累加但封顶
    best, best_score = "UNKNOWN", 0.0
    for intent, hits in scores.items():
        wgt = next(w for i, w, _ in _INTENT_RULES if i == intent)
        sc = wgt + min(0.6, 0.15 * (len(hits) - 1))
        if sc > best_score:
            best, best_score = intent, sc
    conf = round(min(0.95, 0.55 + 0.12 * best_score), 3)
    th = get_settings().intent_confidence_threshold
    return {"intent": best if conf >= th else "UNKNOWN", "confidence": conf,
            "matched": scores.get(best, []), "threshold_met": conf >= th,
            "raw_intent": best}


# ------------------------------- query rewrite -------------------------------
_REMOVE_PATTERNS = [
    r"请问", r"我想知道", r"想问一下", r"帮我查一下", r"麻烦问下",
    r"怎么办", r"怎么办理", r"如何办理", r"怎么申请", r"如何申请", r"怎么弄", r"怎么操作", r"怎么激活", r"怎么领", r"如何领取",
    r"怎么安装", r"如何安装", r"怎么装", r"怎么开通", r"怎么处理",
    r"需要什么材料", r"需要哪些材料", r"要什么材料", r"需要什么证件", r"要带什么", r"材料清单",
    r"包含什么", r"包含哪些", r"包括什么", r"包括哪些", r"有哪些", r"有什么",
    r"多少钱一个月", r"一个月多少钱", r"一年多少钱", r"多少钱", r"价格是多少", r"价格", r"资费是多少", r"资费", r"月租是多少", r"月租多少钱", r"月租",
    r"是什么", r"什么意思", r"啥意思", r"介绍一下", r"介绍", r"分别", r"区别", r"对比", r"有什么不同", r"哪个好",
    r"有什么用", r"有啥用", r"为什么", r"为何", r"干嘛的", r"呢", r"吗", r"呢\?", r"啊", r"[？?。.!！]",
]


def _subject(question: str) -> str:
    s = normalize_question(question)
    for pat in _REMOVE_PATTERNS:
        s = re.sub(pat, " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" ，,、:：")
    return s.strip()


def generate_rewrites(question: str, intent: str) -> list[str]:
    """返回改写查询（不含原始问题），数量上限 query_rewrite_max - 1；不改变意图、不新增业务条件。"""
    s = get_settings()
    if not s.query_rewrite_enabled:
        return []
    limit = max(0, s.query_rewrite_max - 1)
    if limit == 0:
        return []
    qn = normalize_question(question)
    subj = _subject(qn)
    if not subj:
        return []
    out: list[str] = []
    if intent == "PROCEDURE":
        out = [f"{subj} 办理流程 申请步骤 渠道", f"{subj}怎么办理 需要什么材料 证件 流程"]
    elif intent == "MATERIALS":
        if "礼包" in qn:
            out = [f"{subj} 礼盒 礼品 清单 包含物品 明细", f"{subj}包含哪些礼品 领取方式 充值"]
        else:
            out = [f"{subj} 包含哪些内容 清单 明细", f"{subj} 需要什么材料 证件 手续 清单"]
    elif intent == "PRICE":
        out = [f"{subj} 资费 月租 价格 收费标准", f"{subj} 多少钱一个月 套餐资费表"]
    elif intent == "PURPOSE":
        out = [f"{subj} 作用 用途 好处 目的", f"{subj} 为什么要办理 有什么作用"]
    elif intent == "DEFINITION":
        out = [f"{subj} 是什么 业务介绍 说明", f"{subj} 基本内容 定义"]
    elif intent == "CONDITION":
        out = [f"{subj} 办理条件 资格 要求 限制", f"{subj} 什么条件可以办理"]
    elif intent == "COMPARISON":
        out = [f"{subj} 区别 对比 差异", f"{subj} 分别多少钱 有什么不同"]
    elif intent == "TROUBLESHOOTING":
        out = [f"{subj} 故障 原因 解决方法 排查", f"{subj} 连不上 怎么办 处理流程"]
    elif intent == "UNKNOWN":
        out = [f"{qn} 相关说明 资料"]
    res: list[str] = []
    for w in out:
        w = normalize_question(w)
        if w and w != qn and w not in res:
            res.append(w)
        if len(res) >= limit:
            break
    return res


# --------------------------------- entities ---------------------------------
_ENTITY_RE = re.compile(r"5G\+\s*套餐(?:\s*[A-Za-z甲乙丙])?|5G\s*套餐(?:\s*[A-Za-z甲乙丙])?|5G\+|5G(?!\+)|青春卡|星耀卡|校园通信卡|校园卡|宽带\d*M?")


def extract_entities(text: str) -> list[str]:
    out: list[str] = []
    for m in _ENTITY_RE.finditer(text or ""):
        tok = re.sub(r"\s+", "", m.group(0))
        if tok.startswith("5G+"):
            canon = "5G+套餐"
        elif tok.startswith("5G"):
            canon = "5G套餐"
        elif tok.startswith("宽带"):
            canon = "宽带"
        elif tok == "校园卡":
            canon = "校园通信卡"
        else:
            canon = tok
        if canon not in out:
            out.append(canon)
    return out


# --------------------------- coreference resolution ---------------------------
_REF_RULES = [
    ("price_offer", re.compile(r"那?\s*(\d+)\s*元\s*的?\s*呢")),
    ("ordinal", re.compile(r"(第[一二三123])\s*(?:种|个)")),
    ("demonstrative", re.compile(r"(那个套餐|这个套餐|刚才那个套餐|那个业务|这个业务|那个卡|这个卡|(?<!其)它|那个|这个)")),
]


def resolve_reference(question: str, session_state: dict | None) -> dict[str, Any]:
    """多轮指代消解。返回解析后的独立问题 + 置信度 + 是否需要澄清。"""
    s = get_settings()
    qn = normalize_question(question)
    state = session_state or {}
    active = [e for e in (state.get("active_entities") or []) if e]
    last_conf = float(state.get("last_entity_confidence") or 0.0)
    base = {"is_reference": False, "reference_text": "", "resolved_entity": "", "confidence": 1.0,
            "clarify": False, "clarification_question": "", "candidates": [], "resolved_question": qn,
            "resolution_type": "none"}

    # 1) "那 59 元的呢"
    m = _REF_RULES[0][1].search(qn)
    if m:
        price = m.group(1)
        return {**base, "is_reference": True, "reference_text": m.group(0), "resolved_entity": f"{price}元套餐",
                "confidence": 0.8, "resolution_type": "price_offer", "candidates": active,
                "resolved_question": f"月租{price}元的套餐"}
    # 2) 第 N 种（仅在存在会话实体或极短追问时视为指代；长独立问题中的"第一种/第九种"是题面序号，不是指代）
    m = _REF_RULES[1][1].search(qn)
    if m and len(active) == 0 and len(qn) > 20 and not extract_entities(qn):
        m = None
    if m:
        idx = {"一": 0, "二": 1, "三": 2, "1": 0, "2": 1, "3": 2}.get(m.group(1)[1], -1)
        if len(active) >= 2 and 0 <= idx < len(active) and last_conf >= s.coreference_auto_threshold:
            ent = active[idx]
            resolved = qn.replace(m.group(0), ent)
            return {**base, "is_reference": True, "reference_text": m.group(0), "resolved_entity": ent,
                    "confidence": 0.9, "resolution_type": "ordinal", "candidates": active, "resolved_question": resolved}
        return {**base, "is_reference": True, "reference_text": m.group(0), "confidence": 0.5,
                "clarify": True, "resolution_type": "ordinal",
                "clarification_question": f"请问您指的是哪一项？候选：{'、'.join(active) if active else '暂无已确认对象'}",
                "candidates": active}

    # 3) 那个 / 这个 / 它
    m = _REF_RULES[2][1].search(qn)
    if m:
        ref = m.group(0)
        # 同一句已明确写出唯一实体时，代词直接指向该显式实体（不依赖历史，也不误要求澄清）
        explicit = extract_entities(qn)
        if len(explicit) == 1:
            ent = explicit[0]
            resolved = qn.replace(ref, ent, 1)
            return {**base, "is_reference": True, "reference_text": ref, "resolved_entity": ent,
                    "confidence": 0.95, "resolution_type": "explicit_entity",
                    "candidates": explicit, "resolved_question": resolved}
        if len(active) == 1 and last_conf >= s.coreference_auto_threshold:
            ent = active[0]
            resolved = qn.replace(ref, ent)
            return {**base, "is_reference": True, "reference_text": ref, "resolved_entity": ent,
                    "confidence": round(last_conf, 3), "resolution_type": "demonstrative",
                    "candidates": active, "resolved_question": resolved}
        if len(active) > 1:
            return {**base, "is_reference": True, "reference_text": ref, "confidence": round(min(last_conf, 0.7), 3),
                    "clarify": True, "resolution_type": "ambiguous", "candidates": active,
                    "clarification_question": f"您指的是{'、'.join(active)}中的哪一个？请说明具体套餐/业务名称。"}
        # 没有已确认实体（或上次拒答/话题切换清空）→ 要求澄清，不猜测
        return {**base, "is_reference": True, "reference_text": ref, "confidence": 0.4, "clarify": True,
                "resolution_type": "no_antecedent", "candidates": [],
                "clarification_question": "您指的是哪个套餐或哪项业务？请说明具体名称，我再为您查询。"}
    return base


def build_rewrite_plan(question: str, intent: str) -> list[str]:
    """完整检索查询列表：第 1 条恒为（指代消解后的）原始问题。"""
    qn = normalize_question(question)
    return [qn] + generate_rewrites(qn, intent)
