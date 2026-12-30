"""
订单查询工具

供 tool_call 子图通过 Function Calling 调用：LLM 决定调用本工具时，
ToolNode 执行 query_order，内部通过 HTTP 调用 Java 业务层（hmdp-app）查询订单详情。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.user_context import get_user_token


@tool
def query_order(order_id: int) -> str:
    """查询订单信息，返回订单状态、支付方式、下单/支付时间等。

    当用户询问某笔订单的详情时使用，例如"帮我查一下订单 1"。
    参数 order_id 是订单的数字 id。
    """
    # P3：走统一 HTTP 出口 —— 原先只兜 HTTPStatusError，ConnectError（后端不可用）会穿透到上层
    ok, data, err = request_json(
        "GET", f"/api/voucher-order/{order_id}",
        not_found_msg=f"查询失败：订单 {order_id} 不存在或无权查看",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"查询失败：{data.get('errorMsg')}"
    return json.dumps(data["data"], ensure_ascii=False)
