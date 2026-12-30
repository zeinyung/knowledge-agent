"""
记忆召回节点（检索前注入）

在路由之后、回答之前，把该用户的长期记忆从磁盘读出来注入 State，
供 generate_answer 拼进提示词的 [用户画像] 和 [近期交互] 两个 section。
只读 store，不调 LLM，不写文件。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.user_context import ANONYMOUS_UID
from app.memory.long_term_store import LongTermMemoryStore
from app.memory.memory_fact import MAX_SUMMARIES_INJECT

# store 无状态，模块级单例即可（注入是只读场景，无并发写风险）
store = LongTermMemoryStore()


async def recall_memory(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """读取用户长期记忆，注入 State 的 user_facts / user_interactions"""

    writer = runtime.stream_writer
    step = "召回长期记忆"
    writer({"type": "progress", "step": step, "status": "running"})

    # state.py 第 6 步才加 user_id 字段；用 get 容错：没有 user_id 就不注入，不阻断主链路
    user_id = state.get("user_id", "")
    # 纵深防御：未认证占位 uid 不是真实用户，不承载任何归属到人的数据（见 ANONYMOUS_UID 注释）。
    # 认证门已拒绝未认证请求；这里再挡一次，确保门万一被放开也不会让所有匿名用户共用一份记忆。
    if not user_id or user_id == ANONYMOUS_UID:
        logger.info("recall_memory：无 user_id，跳过记忆注入")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"user_facts": [], "user_interactions": []}

    memory = store.load(user_id)

    # facts 全量注入（store 已 FIFO 控在 50 条以内）
    user_facts = [f.content for f in memory.facts]

    # summaries 只取最近 3 条：时间线从旧到新，负索引取尾部
    user_interactions = [
        s["summary"] for s in memory.interaction_summaries[-MAX_SUMMARIES_INJECT:]
    ]

    logger.info(
        f"recall_memory：注入 {len(user_facts)} 条事实，{len(user_interactions)} 条摘要"
    )

    writer({"type": "progress", "step": step, "status": "success"})
    return {
        "user_facts": user_facts,
        "user_interactions": user_interactions,
    }
