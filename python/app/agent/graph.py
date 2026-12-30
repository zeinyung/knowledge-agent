"""
本地生活平台客服 Agent 图编排

使用 LangGraph 把问数智能体的各个节点串成一条可观测的执行链路
当前链路已经落地关键词抽取和多路召回，字段和指标走 Qdrant 向量检索，字段取值走 ES 全文检索
整体流程先抽取用户问题关键词，再并行召回字段 字段取值和指标信息，
随后合并召回结果 过滤候选表和指标 补充额外上下文，最后生成 校验 修正并执行 SQL
"""

import asyncio


from langgraph.checkpoint.memory import MemorySaver
from langgraph.constants import END, START
from langgraph.graph import StateGraph

from app.agent.context import DataAgentContext
from app.agent.nodes.add_extra_context import add_extra_context
from app.agent.nodes.correct_sql import correct_sql
from app.agent.nodes.check_permission import check_permission
from app.agent.nodes.generate_answer import generate_answer
from app.agent.nodes.recall_document import recall_document
from app.agent.nodes.router import router
from app.agent.nodes.rewrite_query import rewrite_query
from app.agent.nodes.tool_call_graph import tool_call_graph
from app.agent.skills.skills import SKILL_REGISTRY

from app.agent.nodes.extract_keywords import extract_keywords
from app.agent.nodes.query_expansion import query_expansion
from app.agent.nodes.filter_metric import filter_metric
from app.agent.nodes.filter_table import filter_table
from app.agent.nodes.generate_sql import generate_sql
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.nodes.recall_column import recall_column
from app.agent.nodes.recall_metric import recall_metric
from app.agent.nodes.recall_value import recall_value
from app.agent.nodes.run_sql import run_sql
from app.agent.nodes.validate_sql import validate_sql
from app.agent.nodes.recall_memory import recall_memory
from app.agent.nodes.refuse import refuse
from app.agent.nodes.clarify import clarify
from app.agent.nodes.extract_memory import extract_memory
from app.agent.state import DataAgentState
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.rerank_client_manager import rerank_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.agent.nodes.rerank_document import rerank_document


def build_agent_graph(checkpointer=None):
    """父图：路由节点统一入口，按 skill_name 分发到 SQL / 文档 / 工具调用子图与澄清节点"""
    graph_builder = StateGraph(
        state_schema=DataAgentState, context_schema=DataAgentContext
    )

    # 多轮改写与路由是普通节点，SQL / 文档 / 工具调用是已编译的子图，
    # 澄清与拒答是直接返回话术的终结点
    graph_builder.add_node("rewrite_query", rewrite_query)
    graph_builder.add_node("router", router)
    graph_builder.add_node("recall_memory",recall_memory)
    graph_builder.add_node("data_query", sql_graph)
    graph_builder.add_node("doc_qa", document_graph)
    graph_builder.add_node("tool_call", tool_call_graph)
    graph_builder.add_node("extract_memory", extract_memory)
    graph_builder.add_node("refuse", refuse)
    graph_builder.add_node("clarify", clarify)

    # 多轮改写 → 路由：改写后问句（或原句）进入意图分发（决策文档 §5）
    graph_builder.add_edge(START, "rewrite_query")
    graph_builder.add_edge("rewrite_query", "router")
    graph_builder.add_edge("router", "recall_memory")

    # 条件边：router 写入的 skill_name 决定走哪个子图
    # M3：技能 → 子图 的映射**从注册表派生**（新增技能只改 skills.py，不再手工维护这里）。
    # 技能用 `subgraph` 字段声明目标子图，缺省即技能名（data_query / doc_qa / refuse 都是同名子图）；
    # tool_call 类技能必须显式写 "subgraph": "tool_call"。
    # 覆盖率与等价性由 tests/contract/test_skill_tool_coverage.py 守住。
    _skill_to_subgraph = {s["name"]: s.get("subgraph") or s["name"] for s in SKILL_REGISTRY}
    # clarify 不是注册技能（由 router 在槽位不可用时改判产生），单独登记
    _skill_to_subgraph["clarify"] = "clarify"

    graph_builder.add_conditional_edges(
        source="recall_memory",
        path=lambda state: state["skill_name"],
        path_map=_skill_to_subgraph,
    )

    graph_builder.add_edge("data_query", "extract_memory")
    graph_builder.add_edge("doc_qa", "extract_memory")
    graph_builder.add_edge("tool_call", "extract_memory")
    graph_builder.add_edge("refuse", END)
    # 澄清轮零检索零生成、也不写长期记忆，直接结束本轮（clarify_round 由 checkpointer 保留跨轮）
    graph_builder.add_edge("clarify", END)
    graph_builder.add_edge("extract_memory", END)

    # 唯一一份 checkpoint：父图管理，子图执行时共享
    return graph_builder.compile(checkpointer=checkpointer)



def build_sql_graph():
    # StateGraph 声明整张图使用的状态结构和运行时上下文结构
    graph_builder = StateGraph(state_schema=DataAgentState, context_schema=DataAgentContext)

    # 注册节点：每个节点负责问数链路中的一个清晰步骤
    graph_builder.add_node("extract_keywords", extract_keywords)
    graph_builder.add_node("recall_column", recall_column)
    graph_builder.add_node("recall_value", recall_value)
    graph_builder.add_node("recall_metric", recall_metric)
    graph_builder.add_node("merge_retrieved_info", merge_retrieved_info)
    graph_builder.add_node("filter_metric", filter_metric)
    graph_builder.add_node("filter_table", filter_table)
    graph_builder.add_node("add_extra_context", add_extra_context)
    graph_builder.add_node("generate_sql", generate_sql)
    graph_builder.add_node("validate_sql", validate_sql)
    graph_builder.add_node("correct_sql", correct_sql)
    graph_builder.add_node("run_sql", run_sql)

    # 从用户问题开始，先抽取关键词作为后续检索的基础
    graph_builder.add_edge(START, "extract_keywords")

    # 关键词抽取后并行进入三类召回，分别面向字段 字段值和业务指标
    graph_builder.add_edge("extract_keywords", "recall_column")
    graph_builder.add_edge("extract_keywords", "recall_value")
    graph_builder.add_edge("extract_keywords", "recall_metric")

    # 三路召回都完成后，再进入统一的信息合并节点
    graph_builder.add_edge("recall_column", "merge_retrieved_info")
    graph_builder.add_edge("recall_value", "merge_retrieved_info")
    graph_builder.add_edge("recall_metric", "merge_retrieved_info")

    # 合并后的候选信息继续拆成表过滤和指标过滤两条线
    graph_builder.add_edge("merge_retrieved_info", "filter_table")
    graph_builder.add_edge("merge_retrieved_info", "filter_metric")

    # 表和指标都过滤完成后，统一补充生成 SQL 所需的上下文
    graph_builder.add_edge("filter_table", "add_extra_context")
    graph_builder.add_edge("filter_metric", "add_extra_context")
    graph_builder.add_edge("add_extra_context", "generate_sql")
    graph_builder.add_edge("generate_sql", "validate_sql")

    # SQL 校验通过就直接执行，校验失败则先进入修正节点
    graph_builder.add_conditional_edges(
        source="validate_sql",
        path=lambda state: "run_sql" if state["error"] is None else "correct_sql",
        path_map={"run_sql": "run_sql", "correct_sql": "correct_sql"},
    )
    graph_builder.add_edge("correct_sql", "run_sql")
    graph_builder.add_edge("run_sql", END)


    # 编译后的 graph 是对外使用的 Agent 执行入口
    return graph_builder.compile()


def build_document_graph():
    # 局部导入：与本文件既有惯例一致，也让新增链路的改动集中在一处
    from app.agent.nodes.assess_evidence import assess_evidence
    from app.agent.nodes.decompose import decompose

    graph_builder = StateGraph(state_schema=DataAgentState,
                               context_schema=DataAgentContext)
    # 问题 1（S1）：链路最前（改写之后）做"需求分解"，产出全链路唯一的需求事实源。
    # shadow 模式下它只写 sub_questions + trace，检索不消费（由 conf/retrieval_policy.yaml 控制）。
    graph_builder.add_node("decompose", decompose)
    graph_builder.add_node("query_expansion", query_expansion)
    graph_builder.add_node("recall_document", recall_document)
    graph_builder.add_node("check_permission", check_permission)
    graph_builder.add_node("rerank_document", rerank_document)
    # 问题 9（S1）：重排之后、生成之前插一次"证据评估"。
    # shadow 模式下它只写 trace，不改生成行为（是否参与生成由 conf/answer_policy.yaml 控制）。
    graph_builder.add_node("assess_evidence", assess_evidence)
    graph_builder.add_node("generate_answer", generate_answer)
    graph_builder.add_edge(START, "decompose")
    graph_builder.add_edge("decompose", "query_expansion")
    graph_builder.add_edge("query_expansion", "recall_document")
    graph_builder.add_edge("recall_document", "check_permission")
    graph_builder.add_edge("check_permission", "rerank_document")
    graph_builder.add_edge("rerank_document", "assess_evidence")
    graph_builder.add_edge("assess_evidence", "generate_answer")
    graph_builder.add_edge("generate_answer", END)
    return graph_builder.compile()
# print(graph.get_graph().draw_mermaid())
sql_graph = build_sql_graph()
document_graph = build_document_graph()
agent_graph = build_agent_graph(checkpointer=MemorySaver())

if __name__ == "__main__":

    async def test():
        """本地调试关键词抽取和字段 指标 取值三路召回链路"""

        # 多路召回和上下文补全会访问 Qdrant、Embedding、ES、Meta MySQL 和 DW MySQL
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()
        meta_mysql_client_manager.init()
        dw_mysql_client_manager.init()

        # Meta MySQL 用来补齐元数据，DW MySQL 用来读取数据库方言和版本
        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            meta_mysql_repository = MetaMySQLRepository(meta_session)
            dw_mysql_repository = DWMySQLRepository(dw_session)

            # 字段和指标分别使用不同 Qdrant collection，取值检索使用 ES index
            column_qdrant_repository = ColumnQdrantRepository(
                qdrant_client_manager.client
            )
            metric_qdrant_repository = MetricQdrantRepository(
                qdrant_client_manager.client
            )
            value_es_repository = ValueESRepository(es_client_manager.client)

            # 当前只需要传入原始问题，后续节点会逐步写回召回、过滤和额外上下文结果
            state = DataAgentState(query="统计华北地区的销售总额")
            context = DataAgentContext(
                column_qdrant_repository=column_qdrant_repository,
                embedding_client=embedding_client_manager.client,
                metric_qdrant_repository=metric_qdrant_repository,
                value_es_repository=value_es_repository,
                meta_mysql_repository=meta_mysql_repository,
                dw_mysql_repository=dw_mysql_repository,
            )

            # stream_mode="custom" 会接收各节点通过 runtime.stream_writer 写出的进度信息
            config = {"configurable": {"thread_id": "test-001"}}
            async for chunk in sql_graph.astream(
                input=state, context=context, stream_mode="custom",config=config
            ):
                print(chunk)
            print("\n========== 完整 State 数据流 ==========")
            async for snapshot in sql_graph.astream(
                input=state, context=context, stream_mode="values",config=config
            ):
                print(f"\n--- 节点执行后 ---")
                print(f"keywords:           {snapshot.get('keywords', 'N/A')}")
                print(
                    f"retrieved_columns:  {[c.name for c in snapshot.get('retrieved_column_infos', [])]}")
                print(
                    f"retrieved_values:   {[v.value for v in snapshot.get('retrieved_value_infos', [])]}")
                print(
                    f"retrieved_metrics:  {[m.name for m in snapshot.get('retrieved_metric_infos', [])]}")
                print(
                    f"table_infos:        {[t.get('name', '?') for t in snapshot.get('table_infos', [])]}")
                print(
                    f"metric_infos:       {[m.get('name', '?') for m in snapshot.get('metric_infos', [])]}")
                print(f"sql:                {snapshot.get('sql', 'N/A')[:100]}")
                print(f"error:              {snapshot.get('error', 'N/A')}")

        # 关闭显式创建的异步客户端，避免本地调试时连接资源悬挂
        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_mysql_client_manager.close()
        await dw_mysql_client_manager.close()

    #asyncio.run(test())


    async def test_document():
        """测试文档 RAG 链路"""

        # 文档图只需要 Qdrant、ES、Embedding，不需要 MySQL
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()
        rerank_client_manager.init()

        from app.repositories.qdrant.document_qdrant_repository import DocumentQdrantRepository
        from app.repositories.es.document_es_repository import DocumentESRepository


        doc_qdrant_repo = DocumentQdrantRepository(qdrant_client_manager.client)
        doc_es_repo = DocumentESRepository(es_client_manager.client)

        # 只传文档图需要的字段，SQL 图的字段不用填
        state = DataAgentState(
            query="请销假流程是什么",
            user_workspace_id=1,
        )
        context = DataAgentContext(
            document_qdrant_repository=doc_qdrant_repo,
            document_es_repository=doc_es_repo,
            embedding_client=embedding_client_manager.client,
            rerank_client_manager=rerank_client_manager,
        )

        config = {"configurable": {"thread_id": "test-doc-001"}}
        async for chunk in document_graph.astream(
            input=state, context=context, stream_mode="custom", config=config
        ):
            print(chunk)

        print("\n========== 完整 State 数据流 ==========")
        async for snapshot in document_graph.astream(
            input=state, context=context, stream_mode="values", config=config
        ):
            print(f"\n--- 节点执行后 ---")
            print(f"keywords:  {snapshot.get('keywords', 'N/A')}")
            print(f"chunks:    {len(snapshot.get('retrieved_document_chunks', []))} 个")
            print(f"answer:    {snapshot.get('answer', 'N/A')[:200]}")
            print(f"sources:  {snapshot.get('answer_sources', [])}")

        await qdrant_client_manager.close()
        await es_client_manager.close()
        await rerank_client_manager.close()


    async def test_agent():
        """测试父图路由：问数据走 data_query 子图，问文档走 doc_qa 子图"""

        # 初始化全量客户端：两个子图都可能被路由到，所有依赖都要就绪
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()
        meta_mysql_client_manager.init()
        dw_mysql_client_manager.init()
        rerank_client_manager.init()

        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            meta_mysql_repository = MetaMySQLRepository(meta_session)
            dw_mysql_repository = DWMySQLRepository(dw_session)
            column_qdrant_repository = ColumnQdrantRepository(qdrant_client_manager.client)
            metric_qdrant_repository = MetricQdrantRepository(qdrant_client_manager.client)
            value_es_repository = ValueESRepository(es_client_manager.client)

            from app.repositories.qdrant.document_qdrant_repository import DocumentQdrantRepository
            from app.repositories.es.document_es_repository import DocumentESRepository

            doc_qdrant_repo = DocumentQdrantRepository(qdrant_client_manager.client)
            doc_es_repo = DocumentESRepository(es_client_manager.client)

            # 父图 context 必须装全 9 个依赖：SQL 6 个 + 文档 2 个 + rerank 1 个
            context = DataAgentContext(
                column_qdrant_repository=column_qdrant_repository,
                embedding_client=embedding_client_manager.client,
                metric_qdrant_repository=metric_qdrant_repository,
                value_es_repository=value_es_repository,
                meta_mysql_repository=meta_mysql_repository,
                dw_mysql_repository=dw_mysql_repository,
                document_qdrant_repository=doc_qdrant_repo,
                document_es_repository=doc_es_repo,
                rerank_client_manager=rerank_client_manager,
            )

            test_cases = [
                ("统计华北地区的销售总额", "data_query"),
                ("请销假流程是什么", "doc_qa"),
                ("帮我查一下 1 号店铺", "query_shop"),
                ("帮我查一下订单 1", "query_order"),
                ("帮我查一下 1 号优惠券", "query_voucher"),
            ]


            for i, (question, expected_skill) in enumerate(test_cases):
                state = DataAgentState(query=question, user_workspace_id=1)
                # 每个用例独立 thread_id，避免前一个用例的 checkpoint 影响后一个
                config = {"configurable": {"thread_id": f"test-agent-{i}"}}

                print(f"\n========== 用例 {i+1}：{question}（期望 {expected_skill}）==========")
                async for chunk in agent_graph.astream(
                    input=state, context=context, stream_mode="custom", config=config
                ):
                    print(chunk)

                print(f"\n--- 用例 {i+1} 最终 State ---")
                last_snapshot = None
                async for snapshot in agent_graph.astream(
                    input=state, context=context, stream_mode="values", config=config
                ):
                    last_snapshot = snapshot
                print(f"skill_name: {last_snapshot.get('skill_name', 'N/A')}")
                print(f"answer:     {last_snapshot.get('answer', 'N/A')[:120]}")
                print(f"sources:    {last_snapshot.get('answer_sources', [])}")
            # ===== 黄金用例：长期记忆验收 =====
            # 第 1 轮把"我负责华南区"落库；第 2 轮换新 thread，验证注入
            golden_cases = [
                ("我负责华南区", "test-golden-1", "user-1"),
                ("我负责的区域销售额", "test-golden-2", "user-1"),
            ]
            for question, tid, uid in golden_cases:
                state = DataAgentState(
                    query=question, user_workspace_id=1, user_id=uid
                )
                config = {"configurable": {"thread_id": tid}}
                print(f"\n========== 黄金用例：{question}（user_id={uid}）==========")
                async for chunk in agent_graph.astream(
                    input=state, context=context, stream_mode="custom", config=config
                ):
                    print(chunk)

                print(f"\n--- 黄金用例最终 State ---")
                last_snapshot = None
                async for snapshot in agent_graph.astream(
                    input=state, context=context, stream_mode="values", config=config
                ):
                    last_snapshot = snapshot
                print(f"skill_name: {last_snapshot.get('skill_name', 'N/A')}")
                print(f"user_facts: {last_snapshot.get('user_facts', 'N/A')}")
                print(f"user_interactions: {last_snapshot.get('user_interactions', 'N/A')}")
                print(f"answer: {last_snapshot.get('answer', 'N/A')[:120]}")


        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_mysql_client_manager.close()
        await dw_mysql_client_manager.close()
        await rerank_client_manager.close()

    asyncio.run(test_agent())
