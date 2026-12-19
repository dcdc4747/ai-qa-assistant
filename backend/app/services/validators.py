"""结构化校验：引用校验 + 数字/单位绑定校验（全部在服务端程序化执行，不依赖模型自觉）。"""
from __future__ import annotations

import re

FULLWIDTH_MAP = {ord(c): ord(d) for c, d in zip("０１２３４５６７８９．，％：；（）－＋", "0123456789.,%:;()-+")}

NUM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(%|个月|小时|分钟|GB|MB|KB|TB|G|M|K|T|元|块|角|折|天|日|年|月|秒|次|个|条|人|万|亿|岁|位)?",
    re.I,
)

UNIT_ALIASES = {
    "％": "%", "%": "%", "块": "元", "元": "元", "角": "角", "折": "折",
    "个月": "个月", "月": "月", "天": "天", "日": "日", "年": "年", "小时": "小时",
    "分钟": "分钟", "秒": "秒", "次": "次", "个": "个", "条": "条", "人": "人",
    "万": "万", "亿": "亿", "岁": "岁", "位": "位", "gb": "gb", "mb": "mb", "kb": "kb", "tb": "tb",
    "g": "g", "m": "m", "k": "k", "t": "t",
}


def normalize_text(text: str) -> str:
    t = (text or "").translate(FULLWIDTH_MAP)
    t = t.replace(",", "").replace("，", "")
    t = re.sub(r"\s+", "", t)
    return t.lower()


def extract_numbers(text: str) -> list[tuple[str, str]]:
    """返回 [(数字字符串, 归一化单位或'')]，按出现顺序去重。

    复合计费单位（白名单，仅识别明确写法，保留原始口径）：
      元/月 ← 元/月、元/每月、元一个月； 元/年 ← 元/年、元每年； 元/天
      GB/月、分钟/月 同理。元(块)≠元/月，元/月≠元/年，禁止互相等价。
    """
    raw = (text or "").translate(FULLWIDTH_MAP)
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in NUM_RE.finditer(raw):
        num = m.group(1).rstrip(".")
        unit_raw = (m.group(2) or "").lower()
        unit = UNIT_ALIASES.get(unit_raw, unit_raw)
        # 跳过通信制式标识中的数字：3G/4G/5G（不是业务数值）
        if num in ("3", "4", "5") and unit in ("g", "gb"):
            nxt = raw[m.end():m.end() + 1]
            if nxt == "+" or m.group(0).lower() in ("5g", "4g", "3g") or raw[m.start() - 1:m.start()] in ("", " ", "|"):
                continue
        rest = (raw[m.end():m.end() + 6] or "").strip()
        if unit in ("元", "角"):
            if re.match(r"^(/|／)?\s*(个月|月)(?![\d])", rest) and not rest.startswith(("年", "/年")):
                unit = "元/月"
            elif rest.startswith(("/年", "／年", "每年")):
                unit = "元/年"
            elif rest.startswith(("/天", "／天")):
                unit = "元/天"
        elif unit in ("gb", "g", "mb", "m", "分钟", "小时"):
            if re.match(r"^(/|／)?\s*月", rest) or rest.startswith("每月"):
                unit = f"{unit}/月"
            elif re.match(r"^(/|／)?\s*年", rest) or rest.startswith("每年"):
                unit = f"{unit}/年"
        key = (num, unit)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


_PERIOD_MARKERS = {
    "月": ("/月", "每月", "月租", "月费", "一个月", "元/月"),
    "年": ("/年", "每年", "年费", "年租", "元/年"),
    "天": ("/天", "每天", "日费"),
}


def _period_grounded(num: str, base: str, period: str, evidence_norm: str) -> bool:
    """复合单位（如元/月、元/年）在证据中匹配：紧跟单位 + 周期；或数字+单位附近有明确周期词（防年费↔月租）。"""
    base_alts = ("元", "块") if base == "元" else (base,)
    markers = _PERIOD_MARKERS.get(period, ())
    for m in re.finditer(re.escape(num), evidence_norm):
        tail = evidence_norm[m.end():m.end() + 14]
        for b in base_alts:
            if not tail.startswith(b):
                continue
            after = tail[len(b):len(b) + 4]
            if any(after.startswith(x) or (x in ("月租", "月费", "年费", "每年", "每月") and x in after[:3]) for x in markers):
                return True
            # 周期词只允许紧邻该「数字+单位」（前 6 字 / 单位后 3 字），避免被后文“折合每月”等其它金额干扰
            window = evidence_norm[max(0, m.start() - 6): m.end() + len(b) + 3]
            if any(x in window for x in markers if x not in ("/月", "/年", "/天")):
                return True
    return False


def _grounded_in(num: str, unit: str, evidence_norm: str, evidence_pairs: list[tuple[str, str]]) -> bool:
    # 数字本身必须出现
    if num not in evidence_norm:
        return False
    if not unit:
        return True
    # 复合计费单位（元/月 等）：需周期匹配，不能与裸元/其它周期混用
    if "/" in unit:
        base, period = unit.split("/", 1)
        return _period_grounded(num, base, period, evidence_norm)
    # 带单位的数字：找数字后紧跟的同义单位
    for m in re.finditer(re.escape(num), evidence_norm):
        tail = evidence_norm[m.end(): m.end() + 4]
        if tail.startswith(unit):
            return True
        # 同义写法：月≈个月、日≈天、元≈块
        if unit in ("月", "个月") and (tail.startswith("个月") or tail.startswith("月")):
            return True
        if unit in ("日", "天") and (tail.startswith("日") or tail.startswith("天")):
            return True
        if unit == "元" and tail.startswith("块"):
            return True
    return False


def validate_numbers(answer: str, claims: list[dict], evidence_text_by_id: dict[str, str],
                     question: str = "") -> tuple[list[str], list[dict]]:
    """校验回答与 claims 中每个带数字的事实都能在「被引用的证据」中找到且单位一致。

    特例：用户在问题中明确给定的年份前提（如「2025年」）允许在回答中作为限定语出现，不要求在证据原文中重复。
    返回 (错误列表, 校验明细)。错误非空 → 交给上层重试/拒答。
    """
    errors: list[str] = []
    details: list[dict] = []
    q_years = set(re.findall(r"(20[12]\d)\s*年", question or ""))

    def check_text(source: str, text: str, cited_ids: list[str]) -> None:
        cited_norm = normalize_text("\n".join(evidence_text_by_id.get(i, "") for i in cited_ids))
        cited_pairs = []
        for i in cited_ids:
            cited_pairs.extend(extract_numbers(evidence_text_by_id.get(i, "")))
        for num, unit in extract_numbers(text):
            ok = _grounded_in(num, unit, cited_norm, cited_pairs)
            if not ok and unit == "年" and num in q_years:
                ok = True
            details.append({"source": source, "number": num, "unit": unit, "cited": cited_ids, "ok": ok})
            if not ok:
                uni = f"{num}{unit}" if unit else num
                errors.append(f"{source} 中的数字「{uni}」在引用证据 {'/'.join(cited_ids) or '(无)'} 中找不到对应数字或单位")

    for idx, c in enumerate(claims, start=1):
        check_text(f"claims[{idx}]", str(c.get("text", "")), list(c.get("evidence_ids") or []))
    # 回答正文里若出现 claims 之外的数字，同样必须可追溯
    all_cited = sorted({eid for c in claims for eid in (c.get("evidence_ids") or [])})
    if all_cited:
        check_text("answer", answer, all_cited)
    return errors, details


def validate_citations(answer: str, claims: list[dict], evidence_ids: set[str]) -> list[str]:
    """校验证据 ID、claim 结构、引用是否真实存在。"""
    errors: list[str] = []
    if not isinstance(claims, list) or not claims:
        errors.append("claims 为空：回答able=true 必须给出带证据编号的事实点")
        return errors
    for idx, c in enumerate(claims, start=1):
        if not isinstance(c, dict):
            errors.append(f"claims[{idx}] 结构不合法")
            continue
        text = str(c.get("text", "")).strip()
        eids = c.get("evidence_ids")
        if not text:
            errors.append(f"claims[{idx}] 缺少事实文本")
        if not isinstance(eids, list) or not eids:
            errors.append(f"claims[{idx}] 未绑定任何 evidence_id")
            continue
        for eid in eids:
            if eid not in evidence_ids:
                errors.append(f"claims[{idx}] 引用了不存在的证据编号 {eid}（疑似编造引用）")
    if not (answer or "").strip():
        errors.append("answer 为空")
    return errors


def conflict_years(evidence: list[dict], cited_ids: list[str], claims: list[dict] | None = None,
                   question: str = "") -> list[dict]:
    """年份/版本口径冲突检测（保守启发式）：

    - 若用户问题里明确写明年份（如「2024年」），只在该年份口径内判断冲突，其它年份证据不构成冲突；
    - 否则只看高相关证据（重排分 >= max(0.2, 0.3 * 最高分)；无重排分时取前 3 条），
      若高相关证据横跨多个年份口径，且本次未引用的其它年份证据不能支持回答中的全部关键数字，
      判定为口径冲突：关键结论拒答并展示冲突来源供人工核验。
    """
    q_years = set(re.findall(r"(20[12]\d)\s*年", question or ""))
    if q_years:
        evidence = [ev for ev in evidence if (ev.get("year") or "").strip() in q_years]
    scored = [(ev, (ev.get("scores") or {}).get("rerank")) for ev in evidence]
    rerank_vals = [s for _, s in scored if isinstance(s, (int, float))]
    if rerank_vals:
        th = max(0.2, 0.3 * max(rerank_vals))
        confident = [ev for ev, s in scored if isinstance(s, (int, float)) and s >= th]
    else:
        confident = evidence[:3]
    years: dict[str, list[dict]] = {}
    for ev in confident:
        y = (ev.get("year") or "").strip()
        if y:
            years.setdefault(y, []).append(ev)
    if len(years) < 2:
        return []
    cited_years = set()
    for ev in confident:
        if ev.get("evidence_id") in cited_ids and (ev.get("year") or "").strip():
            cited_years.add(ev["year"].strip())
    if not cited_years:
        return []
    claim_nums = []
    for c in claims or []:
        claim_nums.extend(extract_numbers(str(c.get("text", ""))))
    conflicts = []
    for y, evs in sorted(years.items()):
        if y in cited_years:
            continue
        top = evs[0]
        other_text = normalize_text("\n".join(e.get("text", "") for e in evs))
        if claim_nums:
            all_supported = all(_grounded_in(num, unit, other_text, []) for num, unit in claim_nums)
            if all_supported:
                continue
        conflicts.append({
            "year": y, "doc_id": top["doc_id"], "doc_name": top["doc_name"], "page": top.get("page", 0),
            "evidence_id": top["evidence_id"], "snippet": (top.get("text") or "")[:180],
            "note": f"知识库中另有 {y} 年口径的高相关内容，与本次引用口径（{'、'.join(sorted(cited_years))}）不一致或未包含相同数字",
        })
    return conflicts


def lexical_grounding(claims: list[dict], evidence_text_by_id: dict[str, str], min_overlap: float = 0.18) -> list[str]:
    """粗粒度词面支撑校验：事实点应与它所引用的证据有足够的字符二元组重合，拦截“引用真文档但内容是编的”。"""
    errors: list[str] = []
    for idx, c in enumerate(claims, start=1):
        text = normalize_text(str(c.get("text", "")))
        if len(text) < 8:
            continue
        eids = list(c.get("evidence_ids") or [])
        ev_norm = normalize_text("\n".join(evidence_text_by_id.get(i, "") for i in eids))
        if not ev_norm:
            continue
        grams = [text[i:i + 2] for i in range(len(text) - 1)]
        hit = sum(1 for g in grams if g in ev_norm)
        ratio = hit / max(1, len(grams))
        if ratio < min_overlap:
            errors.append(f"claims[{idx}] 与引用证据的文字重合度过低（{ratio:.2f} < {min_overlap}），缺乏原文支撑")
    return errors


# ============================================================================
# 确定性「内部数字矛盾」检出（规则化算术一致性校验，不依赖模型）
# ============================================================================
_Q_NUM_RE = re.compile(r"(\d+)")


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"[\s，,。.；;：:、]", "", s or "")
    return {s[i:i + 2] for i in range(max(0, len(s) - 1))}


def detect_internal_contradictions(question: str, evidence: list[dict]) -> list[dict]:
    """在检索到的证据文本中做确定性算术一致性检查，返回冲突清单（空列表=未发现）：

    规则 A（分项和 vs 总数）：如「一共 N 个学生公寓，其中女生公寓 a 个、男生公寓 b 个」，若 a+b != N → 冲突。
    规则 B（套餐流量 分项和 vs 表内总数）：注释写「A 全国 + B 省内(+ C 定向)」，表内写「T G/月」，若 A+B(+C) != T → 冲突。

    触发条件：问题与该冲突主题相关（字符二元组/关键词命中），只提示与所问主题相关的矛盾。
    """
    findings: list[dict] = []
    seen: set[str] = set()
    q = question or ""
    q_grams = _bigrams(q)

    def first_sentence(text: str, needle: str) -> str:
        for ln in (text or "").splitlines():
            if needle in ln:
                return ln.strip()[:220]
        return (text or "")[:220]

    # ---------------- 规则 A：分项计数之和 vs 总数 ----------------
    total_re = re.compile(r"(?:一共|总共|共计|共有|共)\s*(\d+)\s*个?\s*([\u4e00-\u9fff]{0,4}?(?:学生公寓|公寓|楼栋|楼|栋|苑))")
    parts_pair_re = re.compile(r"(女生|男生|女|男)\s*(?:公寓)?\s*(?:有)?\s*(\d+)\s*个")
    for ev in evidence:
        text = ev.get("text") or ""
        tm = total_re.search(text)
        if not tm:
            continue
        total = int(tm.group(1))
        subject = tm.group(2) or "学生公寓"
        parts = [(m.group(1), int(m.group(2))) for m in parts_pair_re.finditer(text)]
        # 只取前两个分项（女、男）避免把其他句子中的数字混入
        picked: dict[str, int] = {}
        for k, v in parts:
            key = "女生公寓" if k.startswith("女") else "男生公寓"
            if key not in picked:
                picked[key] = v
        if len(picked) < 2:
            continue
        # 主题相关性：问题必须在问「数量/总数/几栋」且涉及该主题，避免把数量矛盾误报到无关问题上（如“公寓可以养宠物吗”）
        count_ask = re.search(r"(几栋|几座|几个|多少栋|多少座|多少个|多少间|一共|总共|共计|总数|合计|分别是多少)", q or "")
        topic_hit = (subject[:2] in q) or ("公寓" in q) or ("栋" in q) or ("楼" in q)
        if not (count_ask and topic_hit):
            continue
        parts_sum = sum(picked.values())
        if parts_sum != total:
            key = f"A:{subject}:{total}:{parts_sum}"
            if key in seen:
                continue
            seen.add(key)
            detail = " + ".join(f"{k} {v} 个" for k, v in picked.items())
            findings.append({
                "type": "arithmetic_inconsistency", "code": "sum_mismatch", "year": "",
                "doc_id": ev.get("doc_id", ""), "doc_name": ev.get("doc_name", ""),
                "evidence_id": ev.get("evidence_id", ""), "page": ev.get("page", 0),
                "subject": subject, "stated_total": total, "parts": picked, "parts_sum": parts_sum,
                "snippet": first_sentence(text, tm.group(0)[:4]),
                "note": f"资料自相矛盾：称共 {total} 个{subject}，但分项 {detail} 合计 {parts_sum}，与总数 {total} 不一致",
                "sources": [
                    {"evidence_id": ev.get("evidence_id", ""), "doc_name": ev.get("doc_name", ""), "page": ev.get("page", 0),
                     "claim": tm.group(0)[:40], "snippet": first_sentence(text, tm.group(0)[:4])},
                    {"evidence_id": ev.get("evidence_id", ""), "doc_name": ev.get("doc_name", ""), "page": ev.get("page", 0),
                     "claim": " + ".join(f"{k} {v} 个" for k, v in picked.items()), "snippet": first_sentence(text, "女生公寓") if "女生公寓" in text else first_sentence(text, "男生公寓")},
                ],
            })

    # ---------------- 规则 B：套餐流量 分项和 vs 表内总数 ----------------
    note_re = re.compile(r"(5G\+?)\s*套餐(?:内)?流量(?:包含|构成)[：:]\s*(\d+)\s*G\s*(?:通用|全国)流量\s*\+\s*(\d+)\s*G\s*(?:本地|省内)流量(?:\s*\+\s*(\d+)\s*G\s*(?:定向|专属)流量)?")
    row_re = re.compile(r"\|\s*(5G\+?)\s+[^|]*\|\s*(\d+)\s*G/月")
    notes: dict[str, tuple[int, str, dict]] = {}
    totals: dict[str, tuple[int, str, dict]] = {}
    for ev in evidence:
        text = ev.get("text") or ""
        for m in note_re.finditer(text):
            pkg = m.group(1)
            parts = [int(m.group(2)), int(m.group(3))] + ([int(m.group(4))] if m.group(4) else [])
            notes.setdefault(pkg, (sum(parts), m.group(0), {**ev, "_parts": parts}))
        for m in row_re.finditer(text):
            pkg = m.group(1)
            totals.setdefault(pkg, (int(m.group(2)), m.group(0), ev))
    for pkg, (part_sum, raw_note, ev_note) in notes.items():
        if pkg not in totals:
            continue
        total, raw_total, ev_total = totals[pkg]
        if part_sum == total:
            continue
        # 触发：问题含「流量」且提到该套餐（或笼统问套餐流量）
        if ("流量" not in q) and not ({"流量"} & q_grams):
            continue
        pkg_in_q = pkg in q or (pkg == "5G" and "5G" in q and "5G+" not in q) or ("套餐" in q)
        if not pkg_in_q:
            continue
        # 避免 5G 与 5G+ 混淆：问题问 5G+ 时不报 5G 的冲突，反之亦然
        if pkg == "5G" and "5G+" in q:
            continue
        if pkg == "5G+" and "5G+" not in q and "5G套餐" in q:
            continue
        key = f"B:{pkg}:{part_sum}:{total}"
        if key in seen:
            continue
        seen.add(key)
        parts = ev_note["_parts"]
        detail = " + ".join(f"{x}G" for x in parts)
        findings.append({
            "type": "arithmetic_inconsistency", "code": "sum_mismatch", "year": "",
            "doc_id": ev_note.get("doc_id", ""), "doc_name": ev_note.get("doc_name", ""),
            "evidence_id": ev_note.get("evidence_id", ""), "page": ev_note.get("page", 0),
            "subject": f"{pkg}套餐流量", "stated_total": total, "parts": parts, "parts_sum": part_sum,
            "snippet": (raw_note + " ｜ 表格：" + raw_total)[:260],
            "note": f"资料自相矛盾：表内 {pkg} 套餐流量写 {total}G/月，注释分项 {detail} = {part_sum}G，分项和与总数不一致",
            "sources": [
                {"evidence_id": ev_total.get("evidence_id", ""), "doc_name": ev_total.get("doc_name", ""), "page": ev_total.get("page", 0),
                 "claim": f"{pkg} 套餐 {total}G/月", "snippet": raw_total[:200]},
                {"evidence_id": ev_note.get("evidence_id", ""), "doc_name": ev_note.get("doc_name", ""), "page": ev_note.get("page", 0),
                 "claim": " + ".join(f"{x}G" for x in parts) + f" = {part_sum}G", "snippet": raw_note[:200]},
            ],
        })
    return findings


# ============================================================================
# P0-5：数字与实体、属性绑定校验（防串套餐/串对象/串计费口径）
# ============================================================================
_BIND_ENTITY_RE = re.compile(
    r"(5G\+\s*套餐(?:\s*[A-Za-z甲乙丙])?|5G\s*套餐(?:\s*[A-Za-z甲乙丙])?|5G\+|5G(?!\+)|青春卡|星耀卡|校园通信卡|校园卡|宽带(?:\s*\d+\s*M)?)"
)

_ATTR_GROUPS: dict[str, list[str]] = {
    "月租": ["月租", "月费", "套餐资费", "资费", "月租费"],
    "年费": ["年费", "年资费", "包年", "每年"],
    "办理费": ["安装费", "调测费", "办理费", "工本费", "装移机费", "移机费", "一次性"],
    "违约金": ["违约金", "解约金", "提前解约"],
    "流量": ["流量", "通用流量", "定向流量", "省内流量", "全国流量"],
    "通话": ["通话", "分钟"],
    "合约期": ["合约期", "协议期", "合约"],
    "价格": ["价格", "多少钱", "收费", "费用"],
}


def _canon_entity(tok: str) -> str:
    tok = re.sub(r"\s+", "", tok or "")
    if tok.startswith("5G+"):
        return "5G+套餐"
    if tok.startswith("5G"):
        return "5G套餐"
    if tok.startswith("宽带"):
        return "宽带"
    if tok == "校园卡":
        return "校园通信卡"
    return tok


def _entities_in(text: str) -> list[str]:
    out: list[str] = []
    for m in _BIND_ENTITY_RE.finditer(text or ""):
        c = _canon_entity(m.group(0))
        if c and c not in out:
            out.append(c)
    return out


def _attr_groups_in(text: str) -> set[str]:
    found: set[str] = set()
    for g, aliases in _ATTR_GROUPS.items():
        if any(a in (text or "") for a in aliases):
            found.add(g)
    return found


def _line_has_num_unit(num: str, unit: str, line: str) -> bool:
    return _grounded_in(num, unit, normalize_text(line), [])


def _narrative_attr_conflict(claim_attrs: set[str], num: str, unit: str, line: str) -> str:
    """非表格行：只看数字附近上下文，不把整行其它业务的属性算进来。"""
    norm = normalize_text(line)
    near = ""
    for m in re.finditer(re.escape(num), norm):
        tail = norm[m.end():m.end() + 4]
        if unit and not (tail.startswith(unit) or (tail and tail[0] == unit[0])):
            continue
        near += norm[max(0, m.start() - 10): m.end() + 12] + " "
    if not near:
        return ""
    groups = _attr_groups_in(near)
    if claim_attrs & groups:
        return ""
    if "月租" in claim_attrs and any(x in near for x in ("首月", "优惠", "原价", "一次性", "调测费", "安装费", "年费", "每年", "/年")):
        return "claim 说的是月租，但证据邻近文字是优惠/办理费/年费口径"
    conflict = groups - claim_attrs
    if conflict:
        return f"claim 属性 {sorted(claim_attrs)} 与证据邻近属性 {sorted(conflict)} 不一致"
    return ""


def _table_line_cell(line: str, num: str, unit: str) -> int | None:
    if not line.strip().startswith("|"):
        return None
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    for i, c in enumerate(cells):
        if _line_has_num_unit(num, unit, c):
            return i
    return None


def validate_entity_attribute_binding(claims: list[dict], evidence_text_by_id: dict[str, str],
                                      question: str = "") -> list[str]:
    """校验带数字的事实是否绑定了正确的业务实体与属性（表头列感知 + 邻近语义）：

    1) 实体绑定：claim 含数字与实体 E 时，被引用证据中必须存在「同一表格行/同一句」同时含实体 E 与数字+单位。
       若该数字只出现在别的实体行（5G 68元 vs 5G+ 88元）→ 判串套餐。
    2) 属性绑定：markdown 表格行以表头列判断属性（例如 88元 所在列为「套餐资费」→ 月租），
       不把同一行其它列（如「通话 800分钟」）误算成数字的属性；叙述文本只看数字附近 ±10 字。
       月租 claim 不得匹配安装调测费/一次性/违约金/年费/首月优惠等冲突口径。
    """
    errors: list[str] = []
    for idx, c in enumerate(claims, start=1):
        text = str(c.get("text", "")).strip()
        if not text:
            continue
        nums = extract_numbers(text)
        if not nums:
            continue
        ents = _entities_in(text)
        claim_attrs = _attr_groups_in(text)
        eids = [e for e in (c.get("evidence_ids") or []) if e in evidence_text_by_id]
        if not eids:
            continue
        lines: list[str] = []
        # 表格结构：line -> (header_cells, cells)
        table_ctx: dict[str, tuple[list[str], list[str]]] = {}
        for eid in eids:
            ev_lines = [ln.strip() for ln in (evidence_text_by_id.get(eid, "") or "").splitlines() if ln.strip()]
            i = 0
            while i < len(ev_lines):
                if ev_lines[i].startswith("|") and i + 1 < len(ev_lines) and set(ev_lines[i + 1].replace("|", "").replace("-", "").replace(":", "").strip()) == set():
                    header = [x.strip() for x in ev_lines[i].strip().strip("|").split("|")]
                    j = i + 2
                    while j < len(ev_lines) and ev_lines[j].startswith("|"):
                        cells = [x.strip() for x in ev_lines[j].strip().strip("|").split("|")]
                        table_ctx[ev_lines[j]] = (header, cells)
                        lines.append(ev_lines[j])
                        j += 1
                    i = j
                else:
                    lines.append(ev_lines[i])
                    i += 1
        if not lines:
            continue

        def attr_error_for(line: str, num: str, unit: str) -> str:
            if not claim_attrs:
                return ""
            tctx = table_ctx.get(line)
            if tctx:
                header, cells = tctx
                col = _table_line_cell(line, num, unit)
                if col is None or col >= len(header):
                    return ""
                h_groups = _attr_groups_in(header[col])
                cell = cells[col] if col < len(cells) else ""
                # 表头明确列属性：claim 属性必须与其相交（特例：表头「套餐资费」含 资费→月租）
                if h_groups:
                    if claim_attrs & h_groups:
                        # 月租列里出现「首月/年费」等冲突词且 claim 未提这些 → 冲突
                        if "月租" in claim_attrs and any(x in cell for x in ("首月", "优惠", "原价", "/年", "每年")) and not any(x in text for x in ("首月", "优惠", "折后")):
                            return "claim 为月租口径，但证据单元格是首月优惠/年费口径"
                        return ""
                    # 表头有明确属性但不在 claim 属性中：仅当同属金额类属性（月租/年费/办理费/违约金）才算冲突
                    money = {"月租", "年费", "办理费", "违约金"}
                    if (h_groups & money) and (claim_attrs & money):
                        return f"claim 属性 {sorted(claim_attrs)} 与表头列属性 {sorted(h_groups)}（列「{header[col]}」）不一致"
                    return ""
            # 叙述行
            return _narrative_attr_conflict(claim_attrs, num, unit, line)

        for ent in ents:
            ent_lines = [ln for ln in lines if ent in _entities_in(ln)]
            for num, unit in nums:
                hit_ent = [ln for ln in ent_lines if _line_has_num_unit(num, unit, ln)]
                if not hit_ent:
                    other_hit = []
                    for ln in lines:
                        others = [e for e in _entities_in(ln) if e != ent]
                        if others and _line_has_num_unit(num, unit, ln):
                            other_hit.append(others)
                    if other_hit:
                        errors.append(f"claims[{idx}] 实体绑定失败：「{num}{unit}」在证据中属于 {other_hit[0][0]}，不属于「{ent}」（疑似串套餐/串对象）")
                    elif ent_lines:
                        errors.append(f"claims[{idx}] 实体绑定失败：「{num}{unit}」不在实体「{ent}」对应行/句中")
                    continue
                for ln in hit_ent:
                    ae = attr_error_for(ln, num, unit)
                    if ae:
                        errors.append(f"claims[{idx}] 属性绑定失败：{ae}")
        # 无实体的带属性 claim：逐行找含该数字的单元格/句子检查属性冲突
        if not ents and claim_attrs:
            for num, unit in nums:
                hit_lines = [ln for ln in lines if _line_has_num_unit(num, unit, ln)]
                for ln in hit_lines[:3]:
                    ae = attr_error_for(ln, num, unit)
                    if ae:
                        errors.append(f"claims[{idx}] 属性绑定失败：{ae}")
    return errors


# ============================================================================
# P0-4：业务意图—证据匹配校验（防止把“会员权益领取方式”当作“校园卡办理流程”）
# ============================================================================
_PROC_ACTIONS = ["流程", "步骤", "办理", "申请", "申领", "激活", "开通", "营业厅", "渠道", "扫码", "二维码", "线上", "线下", "预约", "登记", "领取"]
_NON_TARGET_TOPICS = ["会员权益", "权益", "礼包", "礼品", "礼盒", "会员", "奖学金", "活动", "优惠活动", "流量包"]


def validate_intent_grounding(question: str, intent: str, claims: list[dict],
                              evidence_text_by_id: dict[str, str]) -> list[str]:
    """PROCEDURE 意图要求所引证据中确有「目标对象 + 办理动作」的同一行/句，且不是在讲别的子事项
    （例如问校园卡办理流程，证据却只是会员权益领取方式 → 不算数）。
    仅对 PROCEDURE 启用（避免对价格/定义等造成误伤）；证据不足宁可不答，由上层重试/拒答。"""
    if intent != "PROCEDURE":
        return []
    q = question or ""
    target_tokens: list[str] = []
    for ent in _entities_in(q):
        if ent == "校园通信卡":
            target_tokens += ["校园卡", "校园通信卡", "校园通信"]
        elif ent == "宽带":
            target_tokens += ["宽带", "校园网", "wifi", "WiFi"]
        else:
            target_tokens.append(ent)
    for kw in ("校园卡", "校园通信卡", "宽带", "套餐", "会员", "流量", "权益", "礼包"):
        if kw in q and kw not in target_tokens:
            target_tokens.append(kw)
    if not target_tokens:
        target_tokens = [re.sub(r"(怎么办|怎么办理|如何办理|怎么申请|流程|步骤|[？?。.!！])", "", q).strip() or q]
    q_targets_excluded = any(t in q for t in ("会员", "权益", "礼包", "礼品", "礼盒", "领取", "奖学金"))
    excluded = [] if q_targets_excluded else _NON_TARGET_TOPICS
    cited_ids = sorted({eid for c in claims for eid in (c.get("evidence_ids") or [])})
    valid = 0
    total_lines = 0
    for eid in cited_ids:
        for raw in (evidence_text_by_id.get(eid, "") or "").splitlines():
            ln = raw.strip()
            if not ln:
                continue
            total_lines += 1
            if any(ex in ln for ex in excluded):
                continue
            if any(tok in ln for tok in target_tokens) and any(a in ln for a in _PROC_ACTIONS):
                valid += 1
    if cited_ids and valid == 0:
        return [f"意图校验失败：问题在问「{'/'.join(target_tokens)}」的办理流程，但所引证据中没有任何一行同时说明该对象的办理/申请/开通步骤"
                f"（可能只是资费、用途或会员权益/礼包领取等其他事项，共检查 {total_lines} 行）"]
    return []
