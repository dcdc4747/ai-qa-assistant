"""多轮会话状态（P1-4）：SQLite sessions + session_turns；只存已校验确认的业务实体，拒答不污染状态。"""
from __future__ import annotations

import uuid
from typing import Any

from .. import db
from .query_understanding import extract_entities

DEFAULT_STATE: dict[str, Any] = {
    "active_topic": "",
    "entities": {},              # 已确认的业务实体（仅校验通过轮次更新）
    "active_entities": [],       # 当前可被指代的已确认实体（按顺序）
    "last_entity_confidence": 0.0,
    "recent_attributes": {},     # 最近已确认属性（值/单位/来源轮次/是否确认）
    "pending_entities": [],      # 本轮用户提到、但尚未经校验确认的实体（不参与指代自动消解）
    "last_updated_turn": 0,
}


def load_or_create_session(session_id: str | None) -> tuple[str, dict[str, Any], bool]:
    sid = (session_id or "").strip() or ("sess_" + uuid.uuid4().hex[:16])
    row = db.get_session_row(sid)
    if not row:
        state = {**DEFAULT_STATE}
        db.upsert_session(sid, state)
        return sid, state, True
    try:
        import json

        state = {**DEFAULT_STATE, **(json.loads(row.get("state") or "{}"))}
    except Exception:  # noqa: BLE001
        state = {**DEFAULT_STATE}
    return sid, state, False


def _turn_entities(question: str, resolved: str = "", answer: str = "") -> list[str]:
    ents = extract_entities(question)
    if not ents and resolved:
        ents = extract_entities(resolved)
    return ents[:3]


def update_state_after_turn(session_id: str, turn_id: int, *, question: str, normalized: str,
                            resolved_question: str, result: dict, intent: str, resolution: dict,
                            state_before: dict) -> dict:
    """更新会话状态并落库 turn。

    - verified（本轮未被拒答且所有校验通过）才写入已确认实体/属性。
    - 若本轮用户明确切换到另一业务实体（如从套餐切到宽带），无论成败都清掉旧实体，避免后续指代错误继承。
    - 拒答/检索失败时，把本轮提到的实体记入 pending_entities（confirmed=False），不覆盖已有确认状态，
      也不把推测写入 entities / recent_attributes。
    """
    import copy

    state = copy.deepcopy(state_before or DEFAULT_STATE)
    refused = bool(result.get("refused"))
    status = result.get("evidence_status") or result.get("refusal_category") or ""
    verified = (not refused) and status == "VERIFIED"
    q_ents = _turn_entities(question)
    prev_active = list(state.get("active_entities") or [])
    topic_switched = bool(q_ents and prev_active and not (set(q_ents) & set(prev_active)))

    if topic_switched:
        # 话题切换：旧实体不可再被“那个/它”直接继承
        state["entities"] = {}
        state["active_entities"] = []
        state["last_entity_confidence"] = 0.0
        state["recent_attributes"] = {}

    if verified:
        ents = q_ents or _turn_entities(resolved_question) or extract_entities(result.get("answer") or "")
        # 若用户用“那个套餐”指代解析出的实体，以解析后的实体为准
        if resolution.get("resolved_entity"):
            ent = (resolution["resolved_entity"] or "").replace("元套餐", "").strip()
            if ent and ent not in ents:
                ents = [ent] + ents
        state["active_entities"] = ents[:3]
        if len(ents) == 1:
            state["last_entity_confidence"] = 0.95
            key = "当前套餐" if "套餐" in ents[0] else "当前业务"
            state["entities"] = {key: ents[0]}
        elif len(ents) > 1:
            state["last_entity_confidence"] = 0.72  # 多实体并存：可被指代但需澄清
            state["entities"] = {"当前对象": "、".join(ents[:3])}
        else:
            state["last_entity_confidence"] = 0.0
        state["active_topic"] = intent or state.get("active_topic", "")
        claims = result.get("claims") or []
        if claims:
            first = claims[0] if isinstance(claims[0], dict) else {"text": str(claims[0])}
            state["recent_attributes"] = {
                "最近事实": {
                    "value": str(first.get("text", ""))[:120],
                    "unit": "",
                    "source_turn_id": turn_id,
                    "confirmed": True,
                    "entity": ents[0] if len(ents) == 1 else "",
                }
            }
        state["pending_entities"] = []
        state["last_updated_turn"] = turn_id
    else:
        # 拒答/失败：不覆盖已有确认状态（话题切换情况已清空旧实体）
        pending = list(state.get("pending_entities") or [])
        for e in q_ents:
            if not any(isinstance(p, dict) and p.get("entity") == e for p in pending):
                pending.append({"entity": e, "confirmed": False, "source_turn_id": turn_id, "confidence": 0.6})
        state["pending_entities"] = pending[-5:]
        # 保留上一轮已确认状态不变（但记录本轮未确认问题）
    db.upsert_session(session_id, state)
    db.add_session_turn({
        "id": db.new_id("turn_"), "session_id": session_id, "turn_id": turn_id, "question": question,
        "normalized_question": normalized, "resolved_question": resolved_question,
        "answer": result.get("answer", ""), "evidence_status": status, "refused": refused, "verified": verified,
        "resolution": resolution, "state_before": state_before, "state_after": state,
    })
    return state
