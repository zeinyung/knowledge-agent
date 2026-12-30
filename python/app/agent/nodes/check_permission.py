"""
权限过滤节点（第二道防线）
文档检索阶段已经把 workspace_id 下推到 Qdrant/ES 查询过滤（第一道防线），
本节点在应用层再校验一次，防止未来检索层改动漏过滤导致越权数据进入生成阶段。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.services.document_visibility import chunk_visible


async def check_permission(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """按角色×可见性过滤召回的文档 chunks（口径 B，与检索下推同一套规则）"""

    writer = runtime.stream_writer
    step = "权限过滤"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        chunks = state["retrieved_document_chunks"]
        user_workspace_id = state["user_workspace_id"]
        user_role = state.get("user_role")

        # 应用层第二道防线：检索层 filter 下推后，这里再按同一规则校验一次
        filtered = [
            c for c in chunks if chunk_visible(c, user_role, user_workspace_id)
        ]

        logger.info(
            f"权限过滤：{len(chunks)} → {len(filtered)} chunks"
        )

        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_document_chunks": filtered}

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
