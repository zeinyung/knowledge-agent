"""
工具注册表

统一登记 Agent 可用的全部业务工具。tool_call 子图从本列表自动构建
bind_tools 与 ToolNode，新增工具只需在这里登记，子图代码零改动。
"""

from app.agent.tools.query_order import query_order
from app.agent.tools.query_shop import query_shop
from app.agent.tools.query_voucher import query_voucher
from app.agent.tools.query_shops import query_shops
from app.agent.tools.list_documents import list_documents
from app.agent.tools.refund import refund
from app.agent.tools.publish_blog import publish_blog

TOOLS = [
    query_shop,       # 查店铺（hmdp GET /shop/{id}）
    query_shops,      # 查店铺列表（hmdp GET /shop/list，支持类型/评分/排序）
    query_order,      # 查订单（hmdp GET /voucher-order/{id}）
    query_voucher,    # 查优惠券（hmdp GET /voucher/{id}）
    list_documents,   # 查知识库文档清单（hmdp GET /document/overview，含时间范围）
    refund,           # 退款（POST /api/hitl/proposals，等待用户确认）
    publish_blog,     # 发布点评（POST /api/hitl/proposals，等待用户确认）
]
