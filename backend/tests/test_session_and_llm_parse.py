"""P1-4 会话状态更新规则（仅校验通过才写确认实体、话题切换清旧实体）与 LLM JSON 解析健壮性。"""
from app.services.session_service import DEFAULT_STATE, load_or_create_session, update_state_after_turn
from app.services.qa import QAEngine


def test_verified_turn_updates_entities(temp_app):
    sid, state, _ = load_or_create_session(None)
    after = update_state_after_turn(sid, 1, question="5G+套餐一个月多少钱？", normalized="5G+套餐一个月多少钱",
                                    resolved_question="5G+套餐一个月多少钱",
                                    result={"refused": False, "evidence_status": "VERIFIED", "answer": "88元",
                                            "claims": [{"text": "5G+套餐月租88元", "evidence_ids": ["E1"]}]},
                                    intent="PRICE", resolution={}, state_before=state)
    assert after["active_entities"] == ["5G+套餐"]
    assert after["last_entity_confidence"] >= 0.85
    assert after["recent_attributes"]["最近事实"]["confirmed"] is True
    assert after["last_updated_turn"] == 1


def test_refused_turn_does_not_overwrite_confirmed_state(temp_app):
    sid, state, _ = load_or_create_session(None)
    st1 = update_state_after_turn(sid, 1, question="5G+套餐一个月多少钱？", normalized="", resolved_question="",
                                  result={"refused": False, "evidence_status": "VERIFIED", "answer": "88元", "claims": []},
                                  intent="PRICE", resolution={}, state_before=state)
    # 第二轮被拒答且未提出新的业务实体 → 不得覆盖已确认实体，也不得把推测写入 entities
    st2 = update_state_after_turn(sid, 2, question="那个套餐怎么办理？", normalized="", resolved_question="",
                                  result={"refused": True, "evidence_status": "EVIDENCE_INCOMPLETE", "answer": "", "claims": []},
                                  intent="PROCEDURE", resolution={}, state_before=st1)
    assert st2["active_entities"] == ["5G+套餐"]
    assert st2["last_updated_turn"] == 1
    assert st2["entities"].get("当前套餐") == "5G+套餐"
    # 拒答轮提到的新实体只进 pending（confirmed=False），不参与指代自动消解
    st3 = update_state_after_turn(sid, 3, question="5G套餐怎么办理？", normalized="", resolved_question="",
                                  result={"refused": True, "evidence_status": "EVIDENCE_INCOMPLETE", "answer": "", "claims": []},
                                  intent="PROCEDURE", resolution={}, state_before=st2)
    # 明确切换到另一实体：旧实体被清空（防止后续“那个”错继承），新实体仅 pending
    assert st3["active_entities"] == []
    assert any(p["entity"] == "5G套餐" and p["confirmed"] is False for p in st3["pending_entities"])


def test_topic_switch_clears_old_entities(temp_app):
    sid, state, _ = load_or_create_session(None)
    st1 = update_state_after_turn(sid, 1, question="5G+套餐多少钱？", normalized="", resolved_question="",
                                  result={"refused": False, "evidence_status": "VERIFIED", "answer": "88元", "claims": []},
                                  intent="PRICE", resolution={}, state_before=state)
    # 用户明确换到宽带（即使本轮拒答），旧套餐实体不可再被“那个”继承
    st2 = update_state_after_turn(sid, 2, question="宽带怎么安装？", normalized="", resolved_question="",
                                  result={"refused": True, "evidence_status": "EVIDENCE_INCOMPLETE", "answer": "", "claims": []},
                                  intent="PROCEDURE", resolution={}, state_before=st1)
    assert st2["active_entities"] == []
    assert st2["entities"] == {}


def test_sessions_are_isolated(temp_app):
    sid_a, st_a, _ = load_or_create_session(None)
    sid_b, st_b, _ = load_or_create_session(None)
    update_state_after_turn(sid_a, 1, question="5G+套餐多少钱？", normalized="", resolved_question="",
                            result={"refused": False, "evidence_status": "VERIFIED", "answer": "88元", "claims": []},
                            intent="PRICE", resolution={}, state_before=st_a)
    _, st_b2, _ = load_or_create_session(sid_b)
    assert st_b2["active_entities"] == []
    assert sid_a != sid_b


def test_llm_json_parse_tolerates_code_fence_and_rejects_garbage():
    ok = QAEngine._parse_llm_json('```json\n{"answerable": true, "answer": "88元", "claims": [{"text":"月租88元","evidence_ids":["E1"]}]}\n```')
    assert ok.answerable and ok.claims[0].evidence_ids == ["E1"]
    try:
        QAEngine._parse_llm_json("这不是 JSON")
        raise AssertionError("应当抛错")
    except Exception:
        pass
