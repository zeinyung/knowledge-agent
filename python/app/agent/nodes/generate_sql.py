"""
SQL 生成节点

负责根据用户问题和前面整理出的表结构 指标 日期 数据库环境生成候选 SQL。
本节点只生成 SQL，不做校验和执行，后续会交给 validate_sql 和 run_sql 继续处理。
"""

import yaml
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.slots import known_slots_text
from app.agent.state import DataAgentState
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


async def generate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """基于已检索和过滤的上下文生成 SQL"""

    writer = runtime.stream_writer
    step = "生成SQL"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # 这些上下文都由前置节点准备完成，模型只在给定表 字段 指标口径范围内生成 SQL
        table_infos = state["table_infos"]
        metric_infos = state["metric_infos"]
        date_info = state["date_info"]
        db_info = state["db_info"]
        query = state["query"]

        # 长期记忆注入：把 recall_memory 写入的用户事实拼进 prompt
        # 无 user_id 时 user_facts 为空列表，memory_section 为空串，行为与原来一致
        user_facts = state.get("user_facts", [])
        if user_facts:
            memory_section = "[用户画像]\n" + "\n".join(f"- {f}" for f in user_facts) + "\n\n"
        else:
            memory_section = ""

        # P12：已归一化槽位注入 —— 当前是**休眠预留**：data_query 唯一槽位 scope 是 semantic，
        # `_check_slots` 永不把它转成 int，所以这里恒为空串、行为与本改动之前逐字一致。
        # 将来 data_query 出现 int 型槽位时自动生效，无需再动这里。
        # 判定复用 tool_call 子图的同一函数（只认 type(v) is int，排除 bool 与未归一化原文）。
        known = known_slots_text(state.get("slots"))
        known_slots = f"[已解析槽位]\n{known}\n\n" if known else ""

        prompt = PromptTemplate(
            template=load_prompt("generate_sql"),
            input_variables=[
                "table_infos",
                "metric_infos",
                "date_info",
                "db_info",
                "query",
                "memory_section",
                "known_slots",
            ],
        )
        # SQL 生成节点只需要纯文本 SQL，不能要求模型输出 JSON 或 Markdown 代码块
        output_parser = StrOutputParser()
        chain = prompt | llm | output_parser

        result = await chain.ainvoke(
            {
                # YAML 更适合放进提示词：保留嵌套结构 顺序和中文说明，方便模型理解表字段关系
                "table_infos": yaml.dump(
                    table_infos, allow_unicode=True, sort_keys=False
                ),
                "metric_infos": yaml.dump(
                    metric_infos, allow_unicode=True, sort_keys=False
                ),
                "date_info": yaml.dump(date_info, allow_unicode=True, sort_keys=False),
                "db_info": yaml.dump(db_info, allow_unicode=True, sort_keys=False),
                "query": query,
                "memory_section":memory_section,
                "known_slots": known_slots,
            }
        )
        logger.info(f"生成的SQL：{result}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"sql": result}

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
