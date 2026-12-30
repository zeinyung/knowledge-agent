"""L2 问句类型识别——统一入口（决策：⑤ query 意图预判）

与 L1 router 分层：router 分"走哪条技能链路"，本模块分"链路内问句类型"，
输出 QueryType 供 ③ RRF 动态权重消费（当前阶段不接消费端，单变量纪律）。

三级降级（仅 auto 模式）：LLM → 规则 → fact，永不抛异常阻断主链路。
评测模式 mode="llm" 故意不降级——评估要测 LLM 真实失败率，生产才兜底。
"""
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate

from app.core.log import logger
from app.entities.query_type import QueryType
from app.services.query_type_rule import classify_by_rules

_VALID = {QueryType.POLICY.value, QueryType.OPERATION.value, QueryType.FACT.value}


async def _classify_llm(query: str) -> QueryType:
    """LLM 版分类：与 router 同模式（LCEL + 枚举校验）。

    职责边界：只负责"调 LLM + 输出合法性校验"；失败或非法一律抛异常，
    由统一入口捕获后降级——降级逻辑不散落在实现里。
    延迟 import llm/prompt_loader：mode=rule 时零 LLM 依赖。
    """
    from app.agent.llm import llm
    from app.prompt.prompt_loader import load_prompt

    prompt = PromptTemplate(
        template=load_prompt("query_type_classify"),
        input_variables=["query"],
    )
    chain = prompt | llm | JsonOutputParser()
    out = await chain.ainvoke({"query": query})

    # 防御：模型可能返回字符串而不是字典（与 router 同款防御）
    if isinstance(out, str):
        out = {"query_type": out}
    qt = str(out.get("query_type", "")).strip()

    if qt not in _VALID:
        raise ValueError(f"L2 分类输出非法：{out}")
    return QueryType(qt)


async def classify_query_type(query: str, mode: str = "auto") -> QueryType:
    """单一事实源（生产与评测共用）。

    mode:
      - rule：纯规则（零 LLM 成本，评测基线）
      - llm ：只用 LLM（评测对比用；失败直接抛，让评估脚本计数）
      - auto：生产默认——LLM 优先，失败/非法自动降级规则
    """
    if mode == "rule":
        return classify_by_rules(query)

    if mode == "llm":
        return await _classify_llm(query)

    # mode == "auto"（生产路径）
    try:
        qt = await _classify_llm(query)
    except Exception as e:  # noqa: BLE001  LLM 失败 → 规则兜底
        logger.warning(f"L2 分类 LLM 失败，降级规则版：{e}")
        qt = classify_by_rules(query)
    logger.info(f"L2 分类：{query[:30]} -> {qt.value} (mode={mode})")
    return qt
