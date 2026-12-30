"""
本地生活平台客服 Agent 状态定义

State 是 LangGraph 各节点之间传递和更新的共享数据
本章在用户原始问题之外，新增关键词列表和三路召回结果
并把召回到的实体整理成后续提示词更容易消费的表信息和指标信息
SQL 生成闭环会继续写入候选 SQL 以及校验错误信息，用于控制校正或执行分支
"""

from operator import add
from typing import Annotated, TypedDict

from langgraph.graph.message import add_messages

from app.entities.column_info import ColumnInfo
from app.entities.document_chunk import DocumentChunk
from app.entities.metric_info import MetricInfo
from app.entities.value_info import ValueInfo


class MetricInfoState(TypedDict):
    """面向 SQL 生成提示词的指标信息"""

    name: str
    description: str
    # 指标依赖的字段 id，用来提示模型不要脱离业务口径随意计算
    relevant_columns: list[str]
    alias: list[str]


class ColumnInfoState(TypedDict):
    """表上下文中的字段信息"""

    name: str
    type: str
    role: str
    # 字段真实样例值，尤其用于辅助 where 条件里的枚举值选择
    examples: list
    description: str
    alias: list[str]


class TableInfoState(TypedDict):
    """SQL 生成阶段真正传给模型的表结构上下文"""

    name: str
    role: str
    description: str
    columns: list[ColumnInfoState]


class DateInfoState(TypedDict):
    """SQL 生成阶段使用的当前日期上下文"""

    date: str
    weekday: str
    quarter: str


class DBInfoState(TypedDict):
    """SQL 生成阶段使用的数据库环境信息"""

    dialect: str
    version: str


class DataAgentState(TypedDict):
    """一次问数链路中的核心状态"""

    query: str  # 用户输入的查询
    # ---- 多轮查询改写（决策文档 §5）----
    messages: Annotated[list, add_messages]  # 对话历史（LangGraph checkpointer 按 thread 保留跨轮）
    original_query: str  # 本轮原始问句（改写前），审计与回退用（原文永不丢弃）
    rewrite_applied: bool  # 本轮是否触发改写（审计标记，SSE 进度可读）
    skill_name: str  # 路由节点写入：本次请求命中的技能名（data_query / doc_qa / lookup 三技能 / clarify）
    # ---- 槽位校验与澄清（问题 3 步骤 4；P2 起为"可解析性判定"）----
    clarify_round: int  # 已向用户反问澄清的轮次（跨轮由 checkpointer 按 thread 保留，上限见 router.MAX_CLARIFY_ROUNDS）
    missing_slot: str  # 本轮不可用的必填槽位名（如 voucher_id）
    clarify_reason: str  # 不可用原因：missing（没给）/ unresolvable（给了但解析不出）/ ambiguous（多候选）
    clarify_value: str  # 用户给出的原值（话术回显用，如"50 元代金券"）
    clarify_candidates: list[dict]  # ambiguous 时的候选（id + name），供话术列出让用户选
    # P6：澄清轮的原技能（router 改判 clarify 前保存）—— 下一轮回指解析要用：
    # 否则 state["skill_name"] 已被覆盖成 "clarify"，无从知道候选该解析进哪个槽位
    clarify_pending_skill: str
    # P12：router 解析后的槽位，供下游子图复用，避免二次解析。取值只有三种形态：
    #   int  = 已归一化（纯十进制数字，或实体解析命中的 id）—— 下游唯一可注入的形态
    #   str  = 一切未归一化值：not_found 放行的原文（待工具层走远端兜底）、
    #          语义槽位自由文本（如 data_query.scope，_check_slots 永不转换）、
    #          LLM 原始抽取的、不在技能 requires 里的额外键
    #   None = 仅可能来自未经 _check_slots 规整的额外键；P6 快速路径经 E 步后**永不写 None**
    #          （非十进制/缺失 id 一律放弃快捷路径回落 decide_label）
    # 注入判定见 app/agent/slots.py::known_slots_text（只认 type(v) is int）
    slots: dict
    keywords: list[str]  # 抽取的关键词
    retrieved_column_infos: list[ColumnInfo]  # 检索到的字段信息
    retrieved_metric_infos: list[MetricInfo]  # 检索到的指标信息
    retrieved_value_infos: list[ValueInfo]  # 检索到的取值信息

    table_infos: list[TableInfoState]  # 合并和补齐后的表结构上下文
    metric_infos: list[MetricInfoState]  # 合并后的指标上下文
    date_info: DateInfoState  # 当前日期 星期和季度信息
    db_info: DBInfoState  # 数据库方言和版本信息
    # ---- 问题 1：需求分解与需求级检索 ----
    # decompose 节点写入：全链路唯一的"需求"事实源
    # （问题 1 用它分配检索配额；问题 9 用它逐项判 coverage/missing）
    sub_questions: list[dict]  # [{id, text, need_type, entities, expected_output, source}]
    # recall_document 在 demand_retrieval 打开时写入：{demand_id: [chunk_id, ...]}（保序 = 该需求内的局部排名）
    demand_candidates: dict
    retrieved_document_chunks: list[DocumentChunk]   # recall_document 写入
    # ---- 问题 9：证据评估与三态输出 ----
    # assess_evidence 写入：{can_answer, coverage, derivable, missing, reason}；
    # S1 阶段只观测（generate_answer 是否使用由 conf/answer_policy.yaml 的 enable_derivation 控制）
    evidence: dict
    answer_state: str  # 三态：complete / partial / refuse（S3 起写入，S1/S2 阶段留空）
    answer: str                                       # generate_answer 写入
    answer_sources: list[dict]  # 引用溯源：实际用于回答的 chunk 来源（文档名+片段）
    user_workspace_id: int
    user_role: str  # 角色（consumer/department_member/admin）：决定文档可见性口径（公开/部门内）；MVP 前端透传，生产应从 JWT 解析
    # ---- 长期记忆----
    user_id: str  # 用户身份：HTTP 请求透传进来，recall/extract 用它定位 memory/{user_id}.json
    user_facts: list[str]  # recall_memory 注入：该用户全部事实内容（store 已 FIFO 控 ≤50）
    user_interactions: list[str]  # recall_memory 注入：最近 3 条交互摘要

    sql: str  # 生成或校正后的SQL

    error: str  # 校验SQL时出现的错误信息

    # ---- 决策链追踪（Trace）----
    # 各节点 append 一条轻量决策记录（路由技能 / 检索候选与分数 / 重排保留 / 上下文规模 / 是否拒答），
    # 请求结束后由 QueryService 统一落盘到 logs/trace/*.jsonl（TRACE_ENABLED 控制）。
    # 目的：让「为什么给出这个答案」可回答，替代人工翻数据的排查方式。见 app/core/trace.py
    trace: Annotated[list, add]
