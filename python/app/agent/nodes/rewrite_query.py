"""多轮查询改写节点（决策文档 §5：Rewrite-Retrieve）

触发：规则预筛单闸门（宁漏勿误）——
  - 首轮 / 无历史 → 永不触发，原样透传（单轮零退化硬门禁）；
  - query 含承接词（它/这/那/也/呢/同样/刚才…）且不含领域主题词 → 触发 LLM 改写；
  - 否则原样透传。

改写：LLM（deepseek t=0，prompts/rewrite_query.prompt few-shot）补全为可独立检索问句。

校验（P0-1 改造；词表见 `conf/rewrite_anchor_terms.yaml`，改词不发版）：
  - 旧版只判「必须含领域主题词」，把"问某条记录的属性"类合理改写系统性误杀
    （实测：`那这个餐厅的营业时间是多少` 被正确改写为 `103茶餐厅的营业时间是多少`，
     却因"营业时间"不在主题词表里而被驳回 → 回退原文）；
  - 现为**多维校验**，每条都有明确原因（进 trace，可统计误杀率）：
      1. `too_short`  —— 改写版过短
      2. `no_change`  —— 与原句完全相同（无增益）
      3. `no_anchor`  —— 不含任一锚点（领域主题 ∪ 查询属性）
      4. `entity_lost` —— 上文出现了【实体线索】（编号/中文序号），改写版却把它丢了
    任一条不过 → 原样透传（fail-safe），原文永不丢弃；
  - `entity_lost` 这个判据刻意做窄：**话题切换是合理的**（"有哪些优惠券" → "营业时间"），
    只有"**丢了上文的实体**"才是跑飞。所以只在"上文确有实体线索"时才判定（默认不拒绝）；
  - 支持**影子模式**（yaml 的 `shadow_mode: true`）：校验通过也不生效，只把 `would_apply`
    记进 trace —— 用于"想放宽词表但不确定跑飞风险"时先观测一轮。

state：query=改写版（后续 router/召回全用）；original_query=原始问（审计/回退）；rewrite_applied 标记。

Trace：记录原始/改写后问句、是否触发、是否通过校验、拒绝原因、词表版本。实测本节点在
V3 多轮集上触发率仅 13.16% 且增益为 0，trace 是判断「改写到底有没有用」的依据。
"""

import re
from pathlib import Path
from typing import Optional

import yaml
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.trace import make_event
from app.prompt.prompt_loader import load_prompt

# 承接词：命中任一说明问句可能依赖上文（指代/省略）
_HINTS = ("它", "这", "那", "也", "呢", "同样", "刚才", "这些", "那些", "这种", "那样", "那个", "那家", "的话")

# 锚点词表读取失败时的兜底领域主题（与 conf/rewrite_anchor_terms.yaml 的 domain_topics 保持一致）
_FALLBACK_TOPICS = (
    "退货", "退", "退款", "运费", "报销", "发票", "销假", "请假", "病假", "事假", "调休", "旷工",
    "数据", "导出", "审批", "数据分级", "客服", "投诉", "话术", "订单", "优惠券", "店铺", "支付",
    "货到付款", "对公", "会议", "采购", "办公用品", "差旅", "酒店", "补贴", "入职", "试用", "体检",
    "材料", "证明", "时限", "额度", "密码", "账号", "权限", "退换货", "无理由",
)

# 实体线索：编号（≥2 位数字，避免"7 天无理由"里的 7 被当实体）与中文序号（一号/三号…）
_ENTITY_HINT_PATTERN = re.compile(r"\d{2,}|[一二三四五六七八九十]+号")

# 词表路径：app/agent/nodes/rewrite_query.py → 上溯三级到项目根
_ANCHOR_TERMS_PATH = Path(__file__).resolve().parents[3] / "conf" / "rewrite_anchor_terms.yaml"
_anchor_cache: Optional[dict] = None


def _load_anchor_terms() -> dict:
    """读取锚点词表（改词不发版）；读取失败回退内置默认值，保证改写链路永不因此中断"""
    global _anchor_cache
    if _anchor_cache is not None:
        return _anchor_cache
    try:
        with open(_ANCHOR_TERMS_PATH, encoding="utf-8") as f:
            _anchor_cache = yaml.safe_load(f)["rewrite_anchor_terms"]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"锚点词表读取失败（{e}），使用内置默认值")
        _anchor_cache = {
            "version": 0,
            "domain_topics": list(_FALLBACK_TOPICS),
            "query_attributes": [],
            "shadow_mode": False,
        }
    return _anchor_cache


def _domain_topics() -> list[str]:
    """领域主题词（预筛用；话题重叠仅作记录，不参与拒绝判定）"""
    return list(_load_anchor_terms().get("domain_topics") or [])


def _need_rewrite(query: str, user_turns: int) -> bool:
    """规则预筛：非首轮 + 含承接词 + 不含领域主题词 → 需要改写"""
    if user_turns <= 1:
        return False
    if not any(h in query for h in _HINTS):
        return False
    if any(t in query for t in _domain_topics()):
        return False
    return True


def _extract_history(state: DataAgentState) -> str:
    """取上一轮（及前）用户问句作为改写上下文（当前问在 messages 末尾，由入口写入）"""
    humans = [m.content for m in (state.get("messages") or []) if getattr(m, "type", "") == "human" and m.content]
    return humans[-2] if len(humans) >= 2 else (humans[-1] if humans else "")


def _lost_entity(rewritten: str, history: str) -> bool:
    """上文出现了明确的实体线索，而改写版把它丢了 → 判为跑飞。

    刻意做窄：**话题切换是合理的**（"有哪些优惠券" → "营业时间"），只有丢实体才是跑飞。
    所以只在"上文确有实体线索"时才判定；无实体线索时一律不拒绝（宁漏勿误）。
    """
    hints = set(_ENTITY_HINT_PATTERN.findall(history or ""))
    if not hints:
        return False
    return not any(h in rewritten for h in hints)


def _topic_overlap(rewritten: str, history: str) -> bool:
    """改写版与上文是否共享领域主题（**仅记录，不参与拒绝判定**，供后续调参用）"""
    return any(t in (history or "") and t in rewritten for t in _domain_topics())


def _validate_rewrite(original: str, rewritten: str, history: str) -> tuple[bool, str]:
    """多维校验改写结果，返回 (是否通过, 原因)。

    原因枚举（进 trace，便于统计误杀率）：too_short / no_change / no_anchor / entity_lost / ok
    """
    if not rewritten or len(rewritten) < 5:
        return False, "too_short"
    if rewritten == original:
        return False, "no_change"
    terms = _load_anchor_terms()
    anchors = list(terms.get("domain_topics") or []) + list(terms.get("query_attributes") or [])
    if not any(a in rewritten for a in anchors):
        return False, "no_anchor"
    if _lost_entity(rewritten, history):
        return False, "entity_lost"
    return True, "ok"


async def rewrite_query(state: DataAgentState, runtime: Runtime[DataAgentContext]) -> dict:
    """多轮指代/省略改写：改写后 query 供 router/召回使用，原文存 original_query 永不丢弃"""
    writer = runtime.stream_writer
    writer({"type": "progress", "step": "改写查询", "status": "running"})

    query = state.get("query", "")
    humans = [m for m in (state.get("messages") or []) if getattr(m, "type", "") == "human" and m.content]
    terms = _load_anchor_terms()
    shadow_mode = bool(terms.get("shadow_mode"))

    result: dict = {"query": query, "original_query": query, "rewrite_applied": False}
    writer({"type": "progress", "step": "改写查询", "status": "detail", "rewritten": query, "triggered": False})

    if not _need_rewrite(query, len(humans)):
        writer({"type": "progress", "step": "改写查询", "status": "skipped"})
        result["trace"] = [make_event("rewrite", original=query, effective=query, applied=False,
                                      status="skipped", user_turns=len(humans),
                                      terms_version=terms.get("version"), shadow_mode=shadow_mode)]
        return result

    history = _extract_history(state)
    status = "rejected"            # 默认按"被打回"处理，成功/影子时覆盖
    reject_reason: Optional[str] = None
    would_apply = False            # 校验是否通过（影子模式下 applied=False 但 would_apply=True）
    rejected_raw: Optional[str] = None
    try:
        prompt = PromptTemplate(
            template=load_prompt("rewrite_query"),
            input_variables=["history", "query"],
        )
        chain = prompt | llm | JsonOutputParser()
        out = await chain.ainvoke({"history": history, "query": query})
        rewritten = str(out.get("rewritten", "")).strip() if isinstance(out, dict) else ""

        passed, reason = _validate_rewrite(query, rewritten, history)
        would_apply = passed
        if passed and not shadow_mode:
            result = {"query": rewritten, "original_query": query, "rewrite_applied": True}
            status = "success"
            writer({"type": "progress", "step": "改写查询", "status": "success", "rewritten": rewritten})
            logger.info(f"改写成功：{query!r} -> {rewritten!r}")
        elif passed and shadow_mode:
            # 影子模式：校验通过但不生效，只记录候选，供统计"若放开会怎样"
            status = "shadow"
            rejected_raw = rewritten
            writer({"type": "progress", "step": "改写查询", "status": "shadow", "rewritten": rewritten})
            logger.info(f"改写（影子模式，不生效）：{query!r} -> {rewritten!r}")
        else:
            reject_reason = reason
            rejected_raw = rewritten
            logger.warning(f"改写输出不合规（{reason}）{rewritten!r}，回退原文")
            writer({"type": "progress", "step": "改写查询", "status": "rejected",
                    "reason": reason, "rewritten": rewritten})
    except Exception as e:  # noqa: BLE001
        status = f"error:{type(e).__name__}"
        logger.warning(f"改写失败，回退原文：{e}")
        writer({"type": "progress", "step": "改写查询", "status": "error", "detail": str(e)})

    writer({"type": "progress", "step": "改写查询", "status": "success"})
    result["trace"] = [make_event(
        "rewrite",
        original=query,
        effective=result.get("query"),
        applied=bool(result.get("rewrite_applied")),
        status=status,                 # success / shadow / rejected / error:xxx / skipped
        reject_reason=reject_reason,   # too_short / no_change / no_anchor / entity_lost / None
        would_apply=would_apply,       # 校验是否通过（与 applied 区分，支持影子模式统计）
        shadow_mode=shadow_mode,
        terms_version=terms.get("version"),
        topic_overlap=_topic_overlap(result.get("query", ""), history),  # 仅记录
        rejected_output=rejected_raw,  # 被拒/影子候选文本（便于判断校验是否过严）
        history_chars=len(history),
    )]
    return result
