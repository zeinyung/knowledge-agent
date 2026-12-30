"""
拒答节点

路由把"能力外/无关"问题分类到 refuse 技能后，本节点直接返回固定话术，
不触发任何检索与生成，保证对能力外问题永远不瞎回答。

Trace：拒答是最典型的"路由误判"症状（实测 4/160 库内题被拒），
这里记录命中，便于区分「router 拒答」与「生成层拒答」。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.trace import make_event

# 固定话术：能力外问题统一回复，不做任何生成
FALLBACK_ANSWER = "抱歉无法提供，请联系客服"


async def refuse(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """能力外问题：直接返回固定话术，零检索零生成"""

    writer = runtime.stream_writer
    step = "拒答"
    writer({"type": "progress", "step": step, "status": "running"})

    logger.info(f"拒答：{state['query']} -> {FALLBACK_ANSWER}")

    writer({"type": "progress", "step": step, "status": "success"})
    writer({"type": "result", "data": {"answer": FALLBACK_ANSWER, "sources": []}})
    return {
        "answer": FALLBACK_ANSWER,
        "answer_sources": [],
        "trace": [make_event("refuse", reason="router_fallback", answer=FALLBACK_ANSWER)],
    }
