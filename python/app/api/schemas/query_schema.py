"""
问数接口请求体定义

集中声明 API 层输入输出的数据结构，让路由函数只处理业务流程，
字段校验和 OpenAPI 文档生成交给 Pydantic 与 FastAPI 完成。
"""

from pydantic import BaseModel


class QuerySchema(BaseModel):
    """`/api/query` 请求体，承载用户输入的自然语言问题"""

    # 前端请求体中的 query 字段，例如 {"query": "统计华北地区销售额"}
    query: str
    thread_id: str | None = None  # 追问时传；**必须以服务端下发的 "<uid>:" 前缀开头**才被采信，
                                  # 否则服务端一律用 "<uid>:default"（P8：防跨用户读 / 污染会话）
    user_workspace_id: int | None = None  # 兼容旧调用：服务端 /api/auth/me 解析后覆盖，不信任客户端值（security review）
    user_id: str | None = None  # 已废弃（P10）：长期记忆归属改由服务端 /api/auth/me 解析，本字段被忽略
    authorization: str | None = None  # 【已废弃，改用 Authorization header】/api/query 现按 header 优先取值，
                                      # 本字段仅作回退（兼容尚未迁移的调用方）；终态是 token 只走 header
    # 注意：user_role 已从请求体移除——身份（role/workspace）只取服务端 /api/auth/me 解析结果，
    # 杜绝客户端伪造 admin/department_member 越权读取文档（security review CRITICAL）。
