"""
优惠券查询工具

供 tool_call 子图通过 Function Calling 调用：LLM 决定调用本工具时，
ToolNode 执行 query_voucher，内部通过 HTTP 调用 Java 业务层（hmdp-app）查询优惠券详情。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.user_context import get_user_token


@tool
def query_voucher(voucher_id: int) -> str:
    """查询优惠券信息，返回标题、副标题、使用规则、支付金额、抵扣金额、状态等。

    当用户询问某张具体优惠券的详情或使用规则时使用，例如"帮我查一下 1 号优惠券"。
    参数 voucher_id 是优惠券的数字 id。
    """
    # P3：走统一 HTTP 出口（原先只兜 HTTPStatusError，ConnectError 会穿透）
    ok, data, err = request_json(
        "GET", f"/api/voucher/{voucher_id}",
        not_found_msg=f"查询失败：优惠券 {voucher_id} 不存在或不可用",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"查询失败：{data.get('errorMsg')}"
    return json.dumps(data["data"], ensure_ascii=False)
