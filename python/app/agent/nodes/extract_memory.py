"""
记忆提取节点（回答后提炼）

本轮对话结束后，把 query + answer 交给 LLM 提炼出长期事实和交互摘要，
写入 memory/{user_id}.json。prompt 负责三道防线（值得记/不猜/可输出空），
本节点负责防线③的代码侧落库开关：空则不写。
"""


from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.user_context import ANONYMOUS_UID
from app.memory.long_term_store import LongTermMemoryStore
from app.prompt.prompt_loader import load_prompt


store = LongTermMemoryStore()

async def extract_memory(state:DataAgentState,runtime:Runtime[DataAgentState]):
    """从本轮对话提取长期记忆并写入store"""
    writer = runtime.stream_writer
    step="提取长期记忆"
    writer({"type":"progress","step":step,"status":"running"})

    user_id = state.get("user_id","")
    # 纵深防御：未认证占位 uid 不是真实用户，不承载任何归属到人的数据（见 ANONYMOUS_UID 注释）。
    # 认证门已拒绝未认证请求；这里再挡一次，确保门万一被放开也不会把匿名偏好写进共享记忆。
    if not user_id or user_id == ANONYMOUS_UID:
        logger.info("extract_memory:无user_id,跳过提取记忆")
        writer({"type":"progress","step":step,"status":"success"})
        return {}

    query = state.get("query","")
    answer = state.get("answer","")

    # 当前会话 ID：LangGraph 执行时把 config.configurable.thread_id 注入 execution_info，
    # 回填到每条事实的 source_session，实现按会话溯源
    thread_id = runtime.execution_info.thread_id if runtime.execution_info else ""

    memory = store.load(user_id)
    existing_facts = "\n".join(f"- {f.content}" for f in memory.facts) or "（无）"
    try:
        #  LCEL 范式：prompt | llm | JsonOutputParser
        prompt = PromptTemplate(
            template = load_prompt("extract_memory"),
            input_variables=["query","answer","existing_facts"],
        )
        chain = prompt|llm|JsonOutputParser()
        #注入本次对话的query和answer以及已有的facts
        result = await chain.ainvoke(
            {"query":query,"answer":answer, "existing_facts": existing_facts}
        )
        new_facts = result.get("facts",[])
        summary = result.get("interaction_summary","")

        # 防线③代码侧：空则不写库
        if new_facts:
            # 溯源回填：每条事实记录产生它的会话（store.add_facts 原样持久化 source_session）
            for fact in new_facts:
                fact["source_session"] = thread_id
            store.add_facts(user_id, new_facts)
            logger.info(f"extract_memory：写入 {len(new_facts)} 条事实")

        if summary:
            store.add_summary(user_id, summary)
            logger.info("extract_memory：写入 1 条交互摘要")

        writer({"type": "progress", "step": step, "status": "success"})
        return {}  # 记忆直接进磁盘文件，无需合并回 State

    except Exception as e:
        # 记忆提取失败不阻断主链路：本轮回答已完成，只是没沉淀记忆
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        return {}
