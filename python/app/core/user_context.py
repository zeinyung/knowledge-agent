"""
用户凭证上下文（contextvars）

用于在同一请求的异步链路中透传前端带来的用户 token：
前端 → FastAPI /api/query（body.authorization 字段）→ query_service 存入 contextvar
→ 工具执行时读取，调用业务层时带上（业务层据此做登录态与行级权限校验）。

用 contextvars 而非全局变量：每个请求独立上下文，asyncio 并发安全。
"""

from contextvars import ContextVar

# 默认空串：未携带 token 时工具仍可调公开接口，登录态接口返回 401
# 契约：本变量存【裸 token】（不含 "Bearer " 前缀）。`Authorization: Bearer <token>` 的拼装
# 由各 client 头构造处独家负责（app/agent/tools/_http.py::auth_headers）。
# 写入方（query_service.query）负责剥掉可选的 Bearer 前缀，见那里的归一化。
user_token_var: ContextVar[str] = ContextVar("user_token", default="")

# 未认证请求的占位 uid。**不认证即无身份**，因此它不是一个真实用户，也绝不能承载任何
# 归属到人的数据（长期记忆、画像等）——否则所有未登录用户会共用同一份 `memory/anonymous.json`：
# 既并发写冲突（last-writer-wins），也互相注入记忆。
# 现状：认证门（query_router / QueryService.query）已拒绝未认证请求，本常量只是**纵深防御的
# 判据**——记忆节点见到即跳过，确保门万一被放开也不会污染记忆层。
ANONYMOUS_UID = "anonymous"


def normalize_token(raw: str | None) -> str:
    """剥掉可选的 "Bearer " 前缀，返回**裸 token**（ContextVar 的契约，见上方注释）。

    大小写不敏感；退化输入（None / "" / 恰好只有前缀）一律返回空串 —— 语义都是"无凭证"。
    JWT 不可能以 "bearer " 合法开头，故剥前缀不会破坏合法值。

    注意 strip 的次序：先 strip 会把 "Bearer " 变成 "Bearer"，于是 startswith("bearer ")
    判不中、反而把 "Bearer" 当成了 token —— 所以单独处理「只有前缀」这种退化形态。
    （这条边界是契约测试 test_normalize_degenerate_inputs 抓出来的。）
    """
    t = (raw or "").strip()
    low = t.lower()
    if low == "bearer":
        return ""
    if low.startswith("bearer "):
        return t[7:].strip()
    return t


# P9：服务端解析出的工作空间（来自 /api/auth/me，**不是**请求体）——
# 写操作工具（refund / publish_blog）用它填 workspaceId，禁止硬编码或信任客户端。
workspace_id_var: ContextVar[int | None] = ContextVar("workspace_id", default=None)

# 身份是否解析成功（/api/auth/me 返回的 uid）。写操作工具的 fail-closed 只看这一个信号：
#   · None  → token 无效 / 业务层不可用 → 拒绝（唯一该 fail-closed 的情形）；
#   · 有值  → 身份已确认；此时 workspace 为 None 是【合法】的（admin/consumer 不属部门，
#              见 kava 侧 User.java:29-31），应当放行。
# 不要用 effective_user_id 代替 —— 它把 None 折成 "anonymous"，恰好丢掉这个区分。
server_uid_var: ContextVar[str | None] = ContextVar("server_uid", default=None)


def set_server_uid(uid: str | None) -> None:
    server_uid_var.set(uid)


def get_server_uid() -> str | None:
    return server_uid_var.get()


def set_user_token(token: str) -> None:
    user_token_var.set(token or "")


def get_user_token() -> str:
    return user_token_var.get()


def set_workspace_id(workspace_id: int | None) -> None:
    workspace_id_var.set(workspace_id)


def get_workspace_id() -> int | None:
    """取本次请求的工作空间；`None` 表示身份未解析成功 → 写操作必须 fail-closed。"""
    return workspace_id_var.get()
