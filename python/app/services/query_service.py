"""
问数查询服务

负责把 API 层传入的自然语言问题转换成一次 LangGraph 工作流执行：
创建初始 State、组装 Runtime Context、消费 graph.astream 的流式输出，
并统一包装成 SSE 文本返回给路由层。

Trace：流式返回结束后，从 checkpointer 取最终 state 的 trace 列表并落盘（TRACE_ENABLED 控制），
让「这次为什么这么答」可事后归因；落盘失败只告警，绝不影响主链路。
"""

import json
import time

import httpx
from langchain_huggingface import HuggingFaceEndpointEmbeddings
from langchain_core.messages import HumanMessage

from app.agent.context import DataAgentContext
from app.agent import graph as graph_module
from app.agent.graph import agent_graph

from app.agent.state import DataAgentState
from app.clients.rerank_client_manager import RerankClientManager
from app.conf.app_config import app_config
from app.core.log import logger
from app.core.trace import trace_enabled, write_trace
from app.core.user_context import (
    ANONYMOUS_UID,
    normalize_token,
    set_server_uid,
    set_user_token,
    set_workspace_id,
)
from app.services.submit_dedup import check_and_record
from app.services.uid_lock import QueueTimeout, serialize_for
from app.repositories.es.document_es_repository import DocumentESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.document_qdrant_repository import DocumentQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository


def normalize_thread_id(effective_user_id: str, thread_id: str | None) -> str:
    """P8：把前端传的 thread_id 规范化为「与身份绑定」的会话键。

    规则：传值必须带 "<uid>:" 前缀才原样采信；否则**补前缀后保留**。
    为什么不是「丢弃成 default」：未认证请求的 uid 恒为 anonymous，若把 alice:1 / bob:1
    这类无前缀值统统改写成 anonymous:default，所有匿名请求就会共用同一个线程、上下文互串。
    补前缀后：匿名 + "alice:1" → "anonymous:alice:1"（各用各的、互不干扰），
    而已认证 uid=5 传伪造的 "alice:1" → "5:alice:1"（依然读不到 alice 的线程，防护不回退）。
    """
    prefix = f"{effective_user_id}:"
    tid = (thread_id or "").strip()
    if tid.startswith(prefix):
        return tid
    return f"{prefix}{tid}" if tid else f"{prefix}default"


class QueryService:
    """封装一次问数查询所需的业务编排逻辑"""

    def __init__(
        self,
        meta_mysql_repository: MetaMySQLRepository,
        embedding_client: HuggingFaceEndpointEmbeddings,
        dw_mysql_repository: DWMySQLRepository,
        column_qdrant_repository: ColumnQdrantRepository,
        metric_qdrant_repository: MetricQdrantRepository,
        value_es_repository: ValueESRepository,
        document_qdrant_repository: DocumentQdrantRepository,
        document_es_repository: DocumentESRepository,
        rerank_client_manager: RerankClientManager,
    ):
        # MySQL 仓储分别负责元数据补全和真实数仓环境信息读取
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository

        # 召回链路依赖的向量检索、Embedding 和全文检索能力由依赖层注入
        self.embedding_client = embedding_client
        self.column_qdrant_repository = column_qdrant_repository
        self.metric_qdrant_repository = metric_qdrant_repository
        self.value_es_repository = value_es_repository

        # 文档链路依赖：父图路由到 doc_qa 子图时需要
        self.document_qdrant_repository = document_qdrant_repository
        self.document_es_repository = document_es_repository
        self.rerank_client_manager = rerank_client_manager

    async def _resolve_identity(
        self, authorization: str | None
    ) -> tuple[str | None, int | None, str | None]:
        """调业务层 /api/auth/me 解析真实身份（role + workspaceId + 用户标识），返回三元组。

        - Python 不持有 JWT secret（鉴权单点放 Java），通过接口换身份。
        - 失败（未登录 / 业务层不可用 / 响应异常）返回 (None, None, None)，调用方保持最严语义。
        - P10：`uid` 同样只认服务端解析值 —— 它是**长期记忆归属**与**会话线程键**的唯一可信来源，
          不再使用请求体透传的 user_id（否则可伪造他人身份读写记忆 / 会话）。
        """
        if not authorization:
            return None, None, None
        try:
            auth_header = (
                authorization
                if authorization.lower().startswith("bearer ")
                else f"Bearer {authorization}"
            )
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                resp = await client.get(
                    f"http://{app_config.hmdp.host}:{app_config.hmdp.port}/api/auth/me",
                    headers={"authorization": auth_header},
                )
                resp.raise_for_status()
                data = resp.json()
                if data.get("success") and isinstance(data.get("data"), dict):
                    d = data["data"]
                    # uid 字段名已核实（P10）：AuthController.java:50 的 /api/auth/me 返回 data.userId ✓
                    # （保留 or 链是为了兼容业务层将来可能的命名调整）
                    uid = d.get("userId") or d.get("id") or d.get("userName")
                    return (d.get("role"), d.get("workspaceId"),
                            str(uid) if uid is not None else None)
        except Exception as e:
            logger.warning(f"身份解析失败，按最严(consumer)处理：{e}")
        return None, None, None

    async def _dump_trace(self, config: dict, query: str, answer_len: int, started: float, error: str | None) -> None:
        """流式结束后把决策链落盘（失败只告警；TRACE_ENABLED 关闭时直接返回）"""
        if not trace_enabled():
            return
        events: list = []
        try:
            snapshot = await graph_module.agent_graph.aget_state(config)
            values = getattr(snapshot, "values", None) or {}
            events = values.get("trace") or []
        except Exception as e:  # noqa: BLE001
            logger.warning(f"读取 trace 状态失败：{e}")
        write_trace(
            query,
            events,
            answer_len=answer_len,
            elapsed_ms=int((time.time() - started) * 1000),
            error=error,
        )

    async def query(
        self, query: str, user_workspace_id: int | None = None, thread_id: str | None = None, user_id: str | None = None, authorization: str | None = None,
    ):
        """执行一次问数工作流，并逐段产出 SSE 消息"""

        # 追踪变量在 try 之前初始化：setup 段若抛异常，finally 里的 _dump_trace(config, ...)
        # 不能因为变量未绑定而二次抛错。
        started = time.time()
        answer_len = 0
        error_msg: str | None = None
        config: dict = {}
        # setup 段（凭证归一化 / 身份解析 / state 与 context 构造）也纳入 try ——
        # 此前它在 try 之外，任何异常都表现为「HTTP 200 + 空 body + 应用日志零输出」：
        # Starlette 的 StreamingResponse 先发 200 头再迭代生成器，首帧前死亡就是这样；
        # 而异常只进 uvicorn stderr、不进应用日志（本次 NameError 事故即为此，排查代价极高）。
        # 纳入 try 后，任何 setup 异常都会变成一条 type=error 的 SSE 事件，
        # e2e 的 Get-SseError 立刻能拿到内容。
        try:
            # 凭证透传：工具调用业务层时带上（业务层做登录态与行级权限校验）。
            # 归一化到【裸 token】—— 与 _resolve_identity 为 /api/auth/me 做的归一化同构：
            # ContextVar 的契约是「裸 token」，`Bearer ` 前缀由各 client 头构造处独家负责
            # （app/agent/tools/_http.py::auth_headers）。
            # 不做这步的后果：header 送来 "Bearer <jwt>" 被 auth_headers 再拼一次 →
            # "Bearer Bearer <jwt>" → JwtAuthFilter.substring(7) 拿到 "Bearer <jwt>" → 校验失败（403）。
            # 大小写不敏感地剥前缀；JWT 不可能以 "bearer " 合法开头。
            # 大小写不敏感的剥前缀逻辑集中在 user_context.normalize_token（可单测）。
            set_user_token(normalize_token(authorization))

            # 服务端身份解析：调业务层 /api/auth/me 拿可信 role + workspaceId（不信任前端透传值，
            # 防伪造越权，security review CRITICAL）。成功 → 覆盖两者；失败 → 强制 None（fail-closed，
            # document_visibility 对 None 按最严 consumer 处理，绝不保留伪造值）。
            server_role, server_workspace_id, server_uid = await self._resolve_identity(authorization)
            if server_role is not None:
                user_role = server_role
                user_workspace_id = server_workspace_id
            else:
                # fail-closed：不保留任何前端伪造值
                user_role = None
                user_workspace_id = None

            # P9：把服务端解析出的工作空间放进 contextvar —— 写操作工具（refund / publish_blog）
            # 用它填 workspaceId，替换原先硬编码的 1（否则可跨工作空间提交写操作提议）。
            set_workspace_id(server_workspace_id)
            # 写操作工具的 fail-closed 判据：只有【身份未解析出来】才该拒绝。
            # 不能复用 effective_user_id —— 它把 None 折成 "anonymous"，恰好丢掉了这个区分。
            set_server_uid(server_uid)

            # 认证门（不允许游客试用）：token 无效 / 业务层不可用 → server_uid 为 None。
            # 原先这里会降级成 "anonymous"，导致所有未认证请求共用 memory/anonymous.json 与
            # anonymous:default 会话：既是并发写冲突（add_facts 为 load→改→save 全量覆写，
            # 后写者抹掉前写者），也是**不同人之间互相注入长期记忆**。
            # ⚠️ 必须 yield 而不能 raise：query() 是 async generator，首帧前 raise 会让 Starlette
            # 先发 200 头 → 客户端拿到「200 + 空 body + 应用日志零输出」（P15 的 NameError 事故即为此）。
            if server_uid is None:
                yield f"data: {json.dumps({'type': 'error', 'message': '登录态校验失败，请重新登录'}, ensure_ascii=False)}\n\n"
                return

            # 走到这里 server_uid 必非空（门已挡）；保留 `or` 只为纵深防御——万一日后门被改动，
            # 记忆层也不会退化成「匿名共享一份记忆」。长期记忆归属只认服务端身份，不用前端透传值。
            effective_user_id = server_uid or ANONYMOUS_UID

            # State 只放会被图节点读写和合并的业务数据，外部工具对象不塞进 State
            state = DataAgentState(
                query=query,
                user_workspace_id=user_workspace_id,
                # 纵深防御：记忆层只认服务端身份，永不落匿名（门已保证 server_uid 非空；
                # 两个记忆节点都有「user_id 为空则跳过」分支，故此处退回空串即等于不读写记忆）
                user_id=server_uid or "",
                user_role=user_role,
                # 多轮（决策文档 §5）：每轮用户问句入 messages（add_messages 按 thread 累积），
                # original_query 本轮原文、rewrite_applied 置 False 由 rewrite_query 节点决定
                messages=[HumanMessage(content=query)],
                original_query=query,
                rewrite_applied=False,
            )
            # Context 保存本次图执行需要复用的外部依赖，节点通过 runtime.context 读取
            context = DataAgentContext(
                column_qdrant_repository=self.column_qdrant_repository,
                embedding_client=self.embedding_client,
                metric_qdrant_repository=self.metric_qdrant_repository,
                value_es_repository=self.value_es_repository,
                meta_mysql_repository=self.meta_mysql_repository,
                dw_mysql_repository=self.dw_mysql_repository,
                document_qdrant_repository=self.document_qdrant_repository,
                document_es_repository=self.document_es_repository,
                rerank_client_manager=self.rerank_client_manager,
            )
            # P8：checkpointer 的线程键必须与身份绑定（规则与理由见 normalize_thread_id）
            config = {"configurable": {"thread_id": normalize_thread_id(effective_user_id, thread_id)}}
            # ---- 决策链追踪所需：耗时、答案长度、错误标记（流结束后统一落盘）----
            started = time.time()
            answer_len = 0
            error_msg = None

            # ---- 重复提交识别（见 app/services/submit_dedup.py）----
            # 位置刻意放在**排队之前**：重复提交没必要先去排在别人后面等几十秒再被拒。
            # 与本层之下排队的职责不冲突 —— 这层只拒「内容重复」，排队管「并发执行」。
            # 检查与记录之间无 await（本模块全同步），单线程下原子，并发请求不会双双通过。
            remaining = check_and_record(server_uid, query)
            if remaining > 0:
                error_msg = "DuplicateSubmit"
                error = {
                    "type": "error",
                    "code": 409,
                    # 流式响应已经开始，改不了 HTTP 状态码，故把 409 语义放进消息里，
                    # 由前端按 code 区分"重复提交"与"服务端故障"
                    "message": f"这条消息刚发过，请 {remaining:.0f} 秒后再试",
                }
                yield f"data: {json.dumps(error, ensure_ascii=False, default=str)}\n\n"
                return

            # stream_mode="custom" 对应节点内部 writer(...) 写出的进度消息
            # subgraphs=True：让子图节点的 writer 消息也传播到父图（默认 False 会丢失子图消息）
            #
            # ---- 同 uid 串行化（理由与边界见 app/services/uid_lock.py 的模块 docstring）----
            # 实测：同 thread 并发两次 run，各自基于同一份旧 checkpoint 读取，后写覆盖前写——
            # reducer（add_messages / Annotated[list, add]）本应累积，最终只剩一份，静默丢数据。
            # 锁必须覆盖「读 checkpoint → 跑链路 → 写回」**全程**，故包住整个 astream 循环；
            # 只锁"写回"那一步等于白锁（另一个 run 早在锁外把 state 读走了）。
            # 键取 server_uid：thread 键 "<uid>:<tid>" 含 uid、长期记忆键就是 user_id，
            # 一把锁同时覆盖两条路径。等锁超时抛 QueueTimeout，由下方专门的 except 转成 SSE error。
            #
            # 注意本 async with 位于 try 之内（整个 setup 段都在 try 里）：锁若在 try 外获取，
            # 一旦抛异常就不会释放，该 uid 永久卡死。
            async with serialize_for(server_uid):
                async for chunk in graph_module.agent_graph.astream(
                    input=state, context=context, stream_mode="custom", config=config, subgraphs=True
                ):
                    # subgraphs=True 时子图消息是 (namespace, data) 元组，父图消息是普通 dict
                    if isinstance(chunk, tuple):
                        chunk = chunk[1]
                    # 顺手记录答案长度，供 trace 使用（不改变原有 SSE 语义）
                    if isinstance(chunk, dict) and chunk.get("type") == "result":
                        data = chunk.get("data")
                        if isinstance(data, dict) and isinstance(data.get("answer"), str):
                            answer_len = len(data["answer"])
                    # SSE 要求每条消息以 data: 开头，并以两个换行符结束
                    # ensure_ascii=False 保留中文进度文案，default=str 兜底处理日期等非 JSON 类型
                    yield f"data: {json.dumps(chunk, ensure_ascii=False, default=str)}\n\n"
        except QueueTimeout:
            # 排队等待超时：不是服务端故障，而是同一用户的另一条消息还在处理。
            # 必须放在 except Exception 之前 —— QueueTimeout 继承 RuntimeError，会被后者吞掉
            # 并显示成"执行出错"，前端无法区分"排队中"与"真出错"。
            logger.warning(f"同 uid 排队超时，放弃本次请求（thread_id={config.get('configurable', {}).get('thread_id')}）")
            error_msg = "QueueTimeout"
            error = {"type": "error", "message": "上一条消息仍在处理，请稍后再试"}
            yield f"data: {json.dumps(error, ensure_ascii=False, default=str)}\n\n"
        except Exception as e:
            # 流式接口已经开始返回后不能再改 HTTP 状态码，因此把异常也包装成一条 SSE 消息。
            # 不把原始异常 str(e) 回给客户端（可能泄露内部路径/依赖细节，security review MEDIUM），
            # 详细堆栈进服务端日志。
            logger.exception("问数执行异常")
            error_msg = type(e).__name__
            error = {"type": "error", "message": "执行出错，请稍后重试"}
            yield f"data: {json.dumps(error, ensure_ascii=False, default=str)}\n\n"
        finally:
            # 客户端断开（GeneratorExit）时同样会走到这里；落盘失败不影响主链路
            try:
                await self._dump_trace(config, query, answer_len, started, error_msg)
            except BaseException as e:  # noqa: BLE001
                logger.warning(f"trace 落盘跳过：{type(e).__name__}: {e}")
