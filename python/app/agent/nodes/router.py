"""
路由节点（意图识别，分层决策）

第一版（单标签硬分类）是端到端最大误判来源（实测 11/160 被分到错误技能），
因此改成漏斗式分层决策（见 `V3-问题3-解决方案详解.md` §1.2）：

    query
      ├─ ① 规则护栏：**已下线（P5）**。旧版是「命中关键词即 return doc_qa」——
      │        旁路 LLM 且不可推翻，于是「周末去哪儿玩比较好？」被判 doc_qa（留出集 RH-079）、
      │        「几点的班车」同样中招。根因不是某个词写宽，而是**用"关键词列举"代替"理解意思"**：
      │        列不全就会漏、列宽了就会错；一旦让它拥有否决权，LLM 便无法纠正。
      │        该能力已交由「② LLM 分类 + 技能反例（skills.py 的 anti_examples）」承接；
      │        实测（老集 80 条 + 留出集 100 条）下线后无新增误判。
      ├─ ② 意图粗分类（LLM，4 类：knowledge / lookup / analytics / out_of_scope）
      │        └ 输入：技能描述 + 反例 + 必填槽位
      │        └ 输出 {intent, confidence, evidence, skill_name, slots}
      ├─ ③ 技能落定：intent→skill 一致性校验（knowledge→doc_qa / analytics→data_query
      │              / out_of_scope→refuse / lookup→query_shop|query_order|query_voucher）
      ├─ ④ 置信度闸门：confidence < τ → 回退 doc_qa（最安全）+ 标记 low_confidence
      └─ ⑤ 槽位校验（**可解析性判定**，P2/P3/P4）：**对所有技能**执行，必填槽位不是"有没有值"，而是"能不能用"：
             空值 → missing；多候选 → ambiguous；需编号但给的是名称 → unresolvable；
             `type=semantic` 的槽位（如 data_query.scope）非空即算已指明（判据在 LLM 侧）
             → 不可用则改判 clarify 向用户反问（上限 MAX_CLARIFY_ROUNDS 轮，超限降级走 doc_qa）
             例外（P3）：有 resolve_by 的槽位（如 shop_id）**本地资产未收录时不澄清**，
             保留名称原值放行给工具层远端兜底（/api/shop/search）。

τ 扫描已完成（§1.5）：结论见下方 CONFIDENCE_THRESHOLD 注释（两套集都缺低置信度样本，τ 无法标定）。

Trace：router 记录 LLM 原始输出、意图、置信度、槽位、槽位判定原因与回退原因，
便于事后归因而不用重跑；`run_regression.py --mode online` 从 by_node.router.skill 读实际技能。
"""

# 用于澄清回指的"第 N 个"序号解析（P6）—— 与已下线的关键词护栏性质不同：
# 护栏是"命中词就定技能"（旁路 LLM），这里只是把用户的回答映射回上一轮的候选序号。
import re

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime
from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.skills.skills import SKILL_REGISTRY
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.trace import make_event
from app.prompt.prompt_loader import load_prompt
from app.services.entity_resolver import entity_resolver
from app.services.text_normalizer import core_keyword

# 合法技能名集合，用于校验 LLM 输出
VALID_SKILLS = {skill["name"] for skill in SKILL_REGISTRY}

# LLM 输出非法时的默认技能：文档问答（保守，避免误跑 SQL）
DEFAULT_SKILL = "doc_qa"

# 四类意图 → 技能映射（lookup 需要再细分，见 LOOKUP_SKILLS）
INTENT_TO_SKILL = {
    "knowledge": "doc_qa",
    "analytics": "data_query",
    "out_of_scope": "refuse",
}
LOOKUP_SKILLS = {s["name"] for s in SKILL_REGISTRY if s.get("intent") == "lookup"}
# ↑ M2：**从注册表派生**（与 VALID_SKILLS / SKILL_REQUIRES 同一来源）。
#   原先硬编码 {"query_shop","query_order","query_voucher"}：新增 lookup 技能时会被 :233-240 的
#   校验当成"非法输出"回退 doc_qa，且 trace 只写 fallback=invalid_output —— 看起来像 LLM 出错，
#   实际是这里的白名单没跟着长（query_shops 方案里的硬阻塞）。

# 各技能的必填槽位（来自 skills.py 的 requires）：
#   lookup 类为结构化（{"name": ..., "type": "int", "resolve_by": "shop"|None}）
#   analytics 类为语义型（{"name": "scope", "type": "semantic", "desc": ...}）
# 统一由 `_check_slots` 做可解析性/齐备性判定（P4 起对所有技能生效）。
SKILL_REQUIRES = {skill["name"]: list(skill.get("requires") or []) for skill in SKILL_REGISTRY}

# 澄清上限（问题 3 步骤 4）：连续反问这么多轮仍未补上槽位，就放弃澄清、降级走知识问答，
# 宁可给不完美答案，也不让用户卡在澄清里（防死循环）。
MAX_CLARIFY_ROUNDS = 2

# 置信度闸门 τ：低置信度不硬选技能，回退最安全的 doc_qa。
# τ 扫描结论（问题 3 步骤 5，2026-09-22 实跑，扫 τ∈[0.5,0.9]）：
#   - `router.json` 80 条：置信度集中在 0.8–1.0，τ≤0.85 时回退率恒为 0（**无拐点**）；
#     τ=0.9 起才触发，且该区间回退反而造成 3 条错判（负收益）。
#   - V3 160 条：LLM 判定 116 条，置信度分布 {0.8: 15, 0.9: 101}，**没有一条 < 0.6**。
#   结论：两套集都缺「低置信度样本」，τ 无法标定 → 保持保守值 0.6（实测不触发），
#   仅作为「将来出现低置信度判定时」的安全网；要真正标定需先补模糊/对抗性路由样本。
#   ✅ **已修**（2026-09-29，由留出集实测驱动）：旧版把回退目标写死 `doc_qa`，会把「信息不足、
#   本该澄清」的低置信样本硬猜成 doc_qa —— 实测 RH-083「那家店还开着吗？」conf=0.4、
#   LLM 已正确判 `lookup`，却被改判 doc_qa，连"缺店名该澄清"的机会都跳过。
#   现改为：**低置信 + 该技能有必填槽位 → 保留技能**，交由 ⑤ 槽位校验（缺槽位即澄清）；
#   仅当该技能不需要任何前置条件（doc_qa / refuse）时才回退 doc_qa 保底。
#   效果：留出集 93 → **94/100**（RH-083 归位为 clarify），老集 78/80 逐条无变化。
CONFIDENCE_THRESHOLD = 0.6

# LLM 调用失败时做规则兜底的关键词，命中任一即判为数据查询
_DATA_HINTS = ("统计", "多少", "排名", "销售额", "销量", "金额", "订单", "环比", "同比", "SQL")


def _check_slots(skill_name: str, slots: dict) -> tuple[str | None, dict]:
    """槽位「可解析性」判定（P2：从"有没有值"升级为"值能不能用"；P3：分化 unresolvable 语义）。

    逐个判定该技能的必填槽位：
      - 空值                              → `missing`
      - `type=semantic`（如 data_query.scope）→ **非空即视为已指明**
            （"口径够不够"由 LLM 在分类时判定，见 prompts/router_classify 规则 5；
             规则只负责"是否为空"，不做语义判断）
      - `type=int` 且值是纯数字            → 可用（归一化成 int 写回 slots）
      - 有 `resolve_by`（如店铺有别名资产）→ 走实体解析：
            唯一命中 → 可用（把名称换成 id 写回 slots）
            多候选   → `ambiguous`（附候选，让用户选）
            本地未收录 → **放行**（保留名称原值，交给工具层远端兜底；不当"用户没给"处理）
      - 其余（如券/订单只给了名称没有编号）→ `unresolvable`（必须给编号才能查，只能澄清）

    语义分化（P3）：`missing`（用户没给）与「给了但本地查不到」是**两件事**——
    前者该反问用户；后者应当交给工具层去远端找，而不是反问用户"请提供编号"
    （用户已经给了名称，编号他也未必有）。实测依据：老集 80 条 full 口径下有 5 条
    "茶百道/喜茶/瑞幸"这类本地资产未收录的店铺名被误触发澄清（73/80 → 修复后 78/80）。

    返回 (不可用的槽位名 或 None, 说明信息)。
    取代了旧的"正则兜底"：不再靠猜"这句话里有没有实体"，而是真的去解析。
    """
    for spec in SKILL_REQUIRES.get(skill_name, []):
        name = str(spec.get("name") or "")
        value = str(slots.get(name) or "").strip()
        if not value:
            return name, {"reason": "missing", "value": ""}
        if spec.get("type") == "semantic":
            # 语义型槽位（如 data_query.scope）：非空即视为已指明。
            # "口径够不够"由 LLM 在分类时判定（router_classify 规则 5：不明确时填 null），
            # 规则只负责"是否为空"，不做语义判断。
            continue
        if spec.get("type") == "int" and value.isdecimal():
            slots[name] = int(value)
            continue
        resolve_by = spec.get("resolve_by")
        if resolve_by:
            resolution = entity_resolver.resolve(str(resolve_by), value)
            if resolution.is_ambiguous:
                return name, {
                    "reason": "ambiguous",
                    "value": value,
                    "candidates": [
                        {"id": c.get("id"), "name": c.get("name") or c.get("canonical")}
                        for c in resolution.candidates
                    ],
                }
            if resolution.found and resolution.entity_id:
                slots[name] = int(resolution.entity_id)
                continue
            # 本地资产未收录（not_found）：**不做 clarify**。用户已经给出名称，
            # 让他"再提供编号"没有意义（编号同样不在资产里）。保留原始名称在 slots 里，
            # 放行给工具层走远端兜底（query_shop → /api/shop/search），搜不到再由工具如实告知。
            logger.info(f"实体 {resolve_by} 本地资产未收录「{value}」，放行给工具层远端兜底")
            continue
        return name, {"reason": "unresolvable", "value": value}
    return None, {}


def _build_skill_text() -> str:
    """把技能注册表拼成 LLM 提示词里的技能列表文本（含意图、反例、必填槽位与拒选条件）"""
    lines = []
    for skill in SKILL_REGISTRY:
        parts = [f"- {skill['name']}（intent={skill.get('intent', '')}）：{skill['description']}"]
        if skill.get("examples"):
            parts.append(f"  例如：{'、'.join(skill['examples'])}")
        if skill.get("anti_examples"):
            parts.append(f"  反例（不属于本技能）：{'；'.join(skill['anti_examples'])}")
        if skill.get("requires"):
            req = []
            for r in skill["requires"]:
                if isinstance(r, dict) and r.get("name"):
                    req.append(f"{r['name']}（{r['desc']}）" if r.get("desc") else str(r["name"]))
                else:
                    req.append(str(r))
            parts.append(f"  必填槽位：{'、'.join(p for p in req if p)}")
        if skill.get("deny_if"):
            # 措辞必须与 prompt 规则 2 的「对象是否具体」同构：规则 2 明说「编号或名称」都算具体，
            # 而旧文案写的是「未给具体编号」——只认编号，两判据相左，构成 LLM 摇摆源
            # （如「瑞幸的券怎么用」：含 deny_if 词「怎么」，但对象「瑞幸」是名称、按规则 2 应选
            #  query_voucher，按旧文案却读作「不应选」）。本行只改文案、不改 deny_if 词表。
            parts.append(
                f"  拒选条件（问题含这些词、且未给出任何具体对象（编号或名称）时，才按本项拒选）："
                f"{'、'.join(skill['deny_if'])}"
            )
        lines.append("\n".join(parts))
    return "\n".join(lines)


def _rule_fallback(query: str) -> str:
    """LLM 不可用时按关键词规则兜底分类（最小保命网，不再参与正常判定）"""
    if any(hint in query for hint in _DATA_HINTS):
        return "data_query"
    return DEFAULT_SKILL


async def classify_query(query: str, with_detail: bool = False):
    """路由判定核心（评估与生产节点共用单一事实源）

    分层决策：
    ① 规则护栏**已下线**（旧版「命中关键词即 return doc_qa」会被 LLM 无法推翻的假阳性污染，
       见留出集 RH-079）；该能力由技能反例（`skills.py` 的 anti_examples）承接；
    ② LLM 粗分类输出 {intent, confidence, evidence, skill_name, slots}；
    ③ intent→skill 一致性校验；输出非法 / LLM 失败 → 兜底；
    ④ 置信度闸门：confidence < τ → 回退 doc_qa（low_confidence）；
    ⑤ 槽位可解析性判定：**所有技能**的必填槽位不可用 → detail["missing_slot"] +
       detail["clarify_reason"] 标记（由 router 节点决定是否澄清及用哪套话术）。
    永远返回合法技能名（`clarify` 由 router 节点在槽位不可用时改判，不属于注册表技能）。

    with_detail=True 时额外返回判定详情（意图/置信度/理由/槽位/槽位判定/LLM 原始输出/回退原因），
    供 trace 使用；默认只返回技能名，保持对既有调用方（评测脚本）的兼容。
    """
    detail = {"skill": None, "intent": None, "confidence": None, "evidence": None,
              "llm_raw": None, "fallback": None,
              # guard 字段保留恒为 False：护栏已下线；保留它为兼容既有评测/回归脚本读取
              "guard": False,
              "slots": None, "missing_slot": None,
              "clarify_reason": None, "clarify_value": None, "clarify_candidates": None}

    try:
        # ② 意图粗分类：复用 query_expansion 已跑通的 LCEL 范式：prompt | llm | JsonOutputParser
        prompt = PromptTemplate(
            template=load_prompt("router_classify"),
            input_variables=["skill_text", "query"],
        )
        chain = prompt | llm | JsonOutputParser()

        result = await chain.ainvoke(
            {"skill_text": _build_skill_text(), "query": query}
        )
        detail["llm_raw"] = str(result)[:200]

        # 防御：模型可能返回字符串而不是字典
        if isinstance(result, str):
            result = {"skill_name": result}

        intent = str(result.get("intent", "")).strip()
        confidence = result.get("confidence")
        evidence = str(result.get("evidence", "")).strip()
        raw_skill = str(result.get("skill_name", "")).strip()
        detail["intent"] = intent or None
        detail["confidence"] = confidence
        detail["evidence"] = evidence or None

        # ③ intent → 技能：非 lookup 意图以映射为准（防 LLM 意图/技能打架）
        if intent in INTENT_TO_SKILL:
            skill_name = INTENT_TO_SKILL[intent]
        elif intent == "lookup":
            # lookup 细分类必须在 lookup 技能内部选择
            if raw_skill in LOOKUP_SKILLS:
                skill_name = raw_skill
            else:
                logger.warning(f"路由 intent=lookup 但技能非法 {result}，回退默认技能 {DEFAULT_SKILL}")
                detail["fallback"] = "invalid_output"
                skill_name = DEFAULT_SKILL
        elif raw_skill in VALID_SKILLS:
            # 兼容旧版输出 {"skill_name": ...}（无 intent 字段）
            skill_name = raw_skill
        else:
            logger.warning(f"路由输出非法 {result}，回退默认技能 {DEFAULT_SKILL}")
            detail["fallback"] = "invalid_output"
            skill_name = DEFAULT_SKILL

        # ④ 置信度闸门（修正版）：低置信**不硬改技能**，而是交给下游（⑤ 槽位校验 → 澄清）。
        # 为什么改：旧版把技能写死回退 doc_qa，等于"LLM 说『我知道该走 lookup，只是不知道是哪一条』
        # → 系统却替它猜一个 doc_qa"，于是连"缺槽位该澄清"的机会都没了
        # （实测：留出集 RH-083「那家店还开着吗？」conf=0.4、LLM 已判 lookup，被改判 doc_qa）。
        # 新策略：低置信本身就是"信息不足"的信号 → **保留技能**，让它走 ⑤ 的槽位校验；
        #         仅当该技能**不需要**任何前置条件（doc_qa / refuse）时才回退 doc_qa 保底。
        # （仅在新契约输出 intent 时生效；旧版输出形状不做闸门，向后兼容）
        if intent:
            try:
                confidence_f = float(confidence)
            except (TypeError, ValueError):
                confidence_f = 0.0
            if confidence_f < CONFIDENCE_THRESHOLD and skill_name != DEFAULT_SKILL:
                if SKILL_REQUIRES.get(skill_name):
                    # 该技能有必填槽位 → 保留技能，由 ⑤ 槽位校验决定"放行 or 澄清"
                    detail["low_confidence_kept"] = True
                    logger.info(f"路由低置信度 {confidence}，保留 {skill_name} 交由槽位校验：{query}")
                else:
                    detail["fallback"] = "low_confidence"
                    logger.info(f"路由低置信度 {confidence}，回退 {DEFAULT_SKILL}：{query}")
                    skill_name = DEFAULT_SKILL

        # ⑤ 槽位可解析性判定：必填槽位"能用"才算齐（不只是"有值"）。
        # 判定放在置信度闸门之后 —— 若已被降级为 doc_qa，就不需要槽位。
        # P4：对**所有技能**执行（不再限定 LOOKUP_SKILLS）；requires=[] 的技能
        # （doc_qa / refuse）走空循环、返回 (None, {})，无副作用。
        slots = result.get("slots")
        if not isinstance(slots, dict):
            slots = {}
        detail["slots"] = slots
        missing_slot, info = _check_slots(skill_name, slots)
        detail["missing_slot"] = missing_slot
        detail["clarify_reason"] = info.get("reason")
        detail["clarify_value"] = info.get("value") or None
        if info.get("candidates"):
            detail["clarify_candidates"] = info["candidates"]

    except Exception as e:
        # LLM 调用/解析失败，回退关键词规则，保证路由不断
        logger.warning(f"路由 LLM 调用失败，回退规则：{e}")
        detail["fallback"] = f"llm_error:{type(e).__name__}"
        skill_name = _rule_fallback(query)

    logger.info(f"路由结果：{query} -> {skill_name}")
    detail["skill"] = skill_name
    if with_detail:
        return skill_name, detail
    return skill_name


async def decide_label(query: str, clarify_round: int = 0) -> tuple[str, dict]:
    """完整路由判定（单一事实源）：分类 → 置信度闸门 → 槽位可解析性 → 是否改判 clarify。

    `router` 节点与 `tests/eval/router_eval.py`（`--mode full`）共用本函数，
    保证「评测的判定」与「生产的判定」是同一份代码，不会漂移。
    返回 (label, detail)；label ∈ VALID_SKILLS ∪ {"clarify"}。
    """
    skill_name, detail = await classify_query(query, with_detail=True)

    missing_slot = detail.get("missing_slot")
    if missing_slot and clarify_round < MAX_CLARIFY_ROUNDS:
        # 槽位不可用且未达上限 → 交给 clarify 节点生成澄清问句
        # P6：**覆盖前**保存原技能 —— `router()` 写入 state 后，下一轮回指解析（"第 2 个"）
        # 要靠它才知道候选该解析进哪个槽位（否则 state["skill_name"] 已是 "clarify"）。
        detail["clarify_pending_skill"] = skill_name
        skill_name = "clarify"
        detail["skill"] = "clarify"
        detail["clarify_round"] = clarify_round
    elif missing_slot:
        # 已达上限 → 停止澄清，按知识问答回答（防死循环）
        logger.info(f"澄清已达上限 {MAX_CLARIFY_ROUNDS} 轮，降级 {DEFAULT_SKILL}：{query}")
        detail["clarify_exhausted"] = missing_slot
        skill_name = DEFAULT_SKILL
        detail["skill"] = DEFAULT_SKILL

    return skill_name, detail


_ORDINAL_RE = re.compile(r"第\s*(\d+)\s*(?:个|家|条|张|号)?")


def _resolve_pending_reference(state: DataAgentState, query: str) -> tuple[str | None, dict]:
    """P6：把"对上一轮澄清候选的回指"解析成 `(原技能, detail)`；无回指时返回 `(None, {})`。

    触发条件（三者全部满足）：
      ① 上一轮留下了候选（`clarify_candidates` 非空）
      ② 知道上一轮的原技能（`clarify_pending_skill` 非空）
      ③ 本轮 query 能定位到某个候选（「第 2 个」/ 纯数字 / 候选名）

    解析成功即跳过 LLM 分类 —— 用户答的是"上一轮的问题"，不是新问题。
    ⚠️ 取不到槽位名时**放弃快捷路径**、交回 `decide_label`（宁慢勿错，不留硬编码兜底）。
    """
    candidates = state.get("clarify_candidates") or []
    prev_skill = str(state.get("clarify_pending_skill") or "")
    if not candidates or not prev_skill or int(state.get("clarify_round") or 0) <= 0:
        return None, {}

    q = (query or "").strip()
    hit: dict | None = None
    m = _ORDINAL_RE.search(q)
    if m and 1 <= int(m.group(1)) <= len(candidates):
        hit = candidates[int(m.group(1)) - 1]
    # isdecimal 而非 isdigit："①" 的 isdigit() 为 True 但 int() 会抛 ValueError
    elif q.isdecimal() and 1 <= int(q) <= len(candidates):
        hit = candidates[int(q) - 1]
    else:
        # 名称匹配：候选名通常带括号后缀（「海底捞火锅(水晶城购物中心店)」），用户只会说主体
        # （「海底捞火锅」）—— 因此用 core_keyword 取括号外主体后再判「是否出现在问句里」。
        # （T3 实测：早期实现写的是 `name in q`，要求用户复述**完整**候选名，实际永远匹配不上。）
        for c in candidates:
            name = str(c.get("name") or c.get("canonical") or "")
            if not name:
                continue
            key = core_keyword(name)
            if (len(key) >= 2 and key in q) or name in q:
                hit = c
                break
    if hit is None:
        return None, {}

    specs = SKILL_REQUIRES.get(prev_skill) or []
    slot_name = str(specs[0].get("name") or "") if specs else ""
    if not slot_name:
        return None, {}

    raw_id = hit.get("id")
    if not str(raw_id).isdecimal():
        # 只认十进制 id（资产 id 全为数字：data/entity_aliases.yaml 的 tb_shop 自增主键）。
        # 非数字或 None 说明该假设失效 → **放弃快捷路径**回落 decide_label：宁可多一次 LLM 调用，
        # 也不把未解析值（"None" / "ABC123"）当已解析 id 写进 slots（P6 宁慢勿错，
        # 与上面「取不到槽位名就回落」同一原则）。
        # 用 isdecimal 而非 isdigit："①" 的 isdigit() 为 True 但 int() 会抛 ValueError。
        return None, {}

    return prev_skill, {
        "intent": "lookup", "skill": prev_skill, "confidence": 1.0, "llm_raw": None,
        "evidence": f"用户引用了上一轮澄清候选：{hit.get('name') or hit.get('id')}",
        "slots": {slot_name: int(raw_id)},
        "missing_slot": None, "reference_resolved": True,
    }


async def router(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """识别用户问题属于哪个技能，返回 skill_name 供父图条件边分发

    规则护栏已下线（P5）：关键词短路曾旁路 LLM 并制造不可推翻的假阳性（RH-079），
    该能力改由技能反例承接。
    槽位校验（P2/P3/P4）：**所有技能**的必填槽位"不可用"时改判 clarify（不跳子图反问），
    并把原因（missing / unresolvable / ambiguous）与候选写进 state，供 clarify 节点分化话术；
    连续澄清达到 MAX_CLARIFY_ROUNDS 轮仍未补齐则放弃澄清、降级走 doc_qa。
    有 resolve_by 的槽位本地未收录时不算"不可用"（放行给工具层远端兜底，见 `_check_slots`）。
    """

    step = "路由"
    writer = runtime.stream_writer
    writer({"type": "progress", "step": step, "status": "running"})

    query = state["query"]
    clarify_round = int(state.get("clarify_round") or 0)

    # P6：澄清回指解析 —— 上一轮问了"是哪一家"、这一轮用户答「第 2 个」时，
    # 直接用上一轮候选解出 id，跳过 LLM 分类（`decide_label` 保持纯函数，评测不受影响）。
    skill_name, detail = _resolve_pending_reference(state, query)
    if skill_name is None:
        skill_name, detail = await decide_label(query, clarify_round)
    missing_slot = detail.get("missing_slot")

    writer({"type": "progress", "step": step, "status": "success"})
    return {
        "skill_name": skill_name,
        "missing_slot": missing_slot,
        # P6/P12：两个跨轮/跨节点复用的字段（原技能、已归一化槽位）
        "clarify_pending_skill": detail.get("clarify_pending_skill") or "",
        "slots": detail.get("slots") or {},
        # 槽位不可用的原因与候选：供 clarify 节点选话术（missing/unresolvable 用不同措辞）
        "clarify_reason": detail.get("clarify_reason"),
        "clarify_value": detail.get("clarify_value"),
        "clarify_candidates": detail.get("clarify_candidates") or [],
        # 正常路径重置澄清计数；澄清轮保持计数（由 clarify 节点 +1）
        "clarify_round": clarify_round if skill_name == "clarify" else 0,
        # 决策链：记录路由结果 + 意图/置信度/理由 + 槽位与判定 + LLM 原始输出 + 是否回退
        "trace": [make_event("router", query=query, **detail)],
    }
