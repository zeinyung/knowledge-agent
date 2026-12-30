"""
Tool Calling 子图

手写 Function Calling 循环（不用 create_react_agent，便于理解每一步）：
1. call_model 把工具 schema 通过 bind_tools 发给 LLM
2. LLM 返回 tool_calls 时，条件边进入 ToolNode 执行工具
3. ToolNode 把工具结果作为 ToolMessage 回填 messages，再回到 call_model
4. LLM 不再要求调工具时，进入 extract_answer 取最终回答

流程：先通过call_model将用户的query和LLM的返回加进去。
由_has_tool_calls判断LLM的最后一条返回是否调用工具，决定下一个节点走extract_answer还是tool_node，
如果tool_node接着循环走call_model将LLM信息加进去。


子图使用独立 State schema（ToolCallState），只含本子图需要的字段。
"""

from typing import Annotated, TypedDict

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.slots import known_slots_text
from app.agent.tools import TOOLS
from app.core.log import logger


class ToolCallState(TypedDict):
    """tool_call 子图专用状态：messages 是 Function Calling 循环的载体"""

    # add_messages reducer：节点返回的新消息自动追加，而不是覆盖
    messages: Annotated[list, add_messages]
    query: str          # 从父图投影进来的用户问题
    # P12：父图 router 解析出的槽位按同名字段投影进来（取值形态见 state.py 的 slots 注释）
    slots: dict
    answer: str         # 最终回答，写回父图 state


# 告诉 LLM 有哪些工具（从注册表自动取，加工具不再改这里）
llm_with_tools = llm.bind_tools(TOOLS)

# 工具执行节点：执行 AIMessage.tool_calls 里的调用，把结果包成 ToolMessage 返回
tool_node = ToolNode(TOOLS)

# P4：工具循环上限（防"工具反复返回、循环不收敛"）。
# 计数直接用 messages 里的 ToolMessage 数，**不新增状态字段** —— 避免"多个 return 分支
# 都要维护计数、漏一处就失效"。
MAX_TOOL_ROUNDS = 3


def call_model(state: ToolCallState):
    """带工具调用 LLM；messages 为空时先用用户问题（+已归一化槽位）构造首条 HumanMessage"""

    messages = state["messages"]
    if not messages:
        # P12：把 router 已解析好的槽位作为**已知信息**附上，避免 LLM 二次解析
        # （路由已确定 shop_id=1，就不该让它再从「1 号店铺」里重新猜名称）。
        # 无可注入项时 content 就是原 query —— 行为与本改动之前逐字一致。
        content = state["query"]
        known = known_slots_text(state.get("slots"))
        if known:
            content = f"{content}\n\n（已由上游解析确定：{known}。请直接使用这些值，不要重新推断名称或编号。）"
        # 第一次进入：把 query 变成 HumanMessage，和 LLM 回复一起写回 state
        human = HumanMessage(content=content)
        ai = llm_with_tools.invoke([human])
        return {"messages": [human, ai]}

    # 后续进入：messages 里已有 HumanMessage + 工具结果，直接调 LLM
    ai = llm_with_tools.invoke(messages)
    return {"messages": [ai]}


def extract_answer(state: ToolCallState, runtime: Runtime[DataAgentContext]):
    """LLM 不再要求调工具时，取最后一条 AI 消息作为最终回答。

    P4：如果是**达到工具轮次上限**才进来的（最后一条消息仍带 `tool_calls`），不能静默收口 ——
    那种"答了一半"看起来跟答完了一样，用户无从分辨。改为如实告知 + 并列已拿到的工具结果。
    不新增 state 字段（与 `_has_tool_calls` 不引入计数字段同一原则），超限事实走日志可事后归因。
    """

    writer = runtime.stream_writer
    answer = state["messages"][-1].content
    # 最后一条仍是工具调用意图 → 是被 MAX_TOOL_ROUNDS 截断的，不是自然收口
    if getattr(state["messages"][-1], "tool_calls", None):
        executed = [m for m in state["messages"] if isinstance(m, ToolMessage)]
        logger.warning(
            f"工具轮次超限（已达 {MAX_TOOL_ROUNDS} 轮），改为如实并列已执行结果（{len(executed)} 条）"
        )
        if executed:
            context = "\n".join(f"- {str(m.content)[:300]}" for m in executed[-MAX_TOOL_ROUNDS:])
            answer = (
                "已查询到的部分如下（工具调用轮次已达上限，可能未覆盖你问题的全部）：\n"
                f"{context}\n\n若还需要更多信息，请把问题拆得更具体一些再问我。"
            )
        else:
            answer = "抱歉，这次没能取到需要的信息（工具调用轮次已达上限）。请把问题拆得更具体一些再试。"
    writer({"type": "result", "data": {"answer": answer, "sources": []}})
    return {"answer": answer}


def _has_tool_calls(state: ToolCallState) -> str:
    """条件边路由：最后一条消息带 tool_calls 且未超上限就执行工具，否则提取答案"""

    last = state["messages"][-1]
    used = sum(1 for m in state["messages"] if isinstance(m, ToolMessage))
    if getattr(last, "tool_calls", None) and used < MAX_TOOL_ROUNDS:
        return "tool_node"
    return "extract_answer"


def build_tool_call_graph():
    graph_builder = StateGraph(ToolCallState)

    graph_builder.add_node("call_model", call_model)
    graph_builder.add_node("tool_node", tool_node)
    graph_builder.add_node("extract_answer", extract_answer)

    graph_builder.add_edge(START, "call_model")
    graph_builder.add_conditional_edges(
        source="call_model",
        path=_has_tool_calls,
        path_map={"tool_node": "tool_node", "extract_answer": "extract_answer"},
    )
    # 工具执行完回到 call_model，让 LLM 看着工具结果继续（循环直到不再调工具）
    graph_builder.add_edge("tool_node", "call_model")
    graph_builder.add_edge("extract_answer", END)

    return graph_builder.compile()


tool_call_graph = build_tool_call_graph()
