"""
订单退款工具（写操作，L3 高风险：HITL 双确认）

供 tool_call 子图通过 Function Calling 调用：LLM 决定调用本工具时，
ToolNode 执行 refund。本工具【不直接执行退款】，而是向 Java 业务层
（hmdp-app）创建 HITL 提议（POST /api/hitl/proposals）。用户在前端
确认两次后，Java 侧才按 params_json 快照执行真实退款。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.log import logger
from app.core.user_context import get_server_uid, get_user_token, get_workspace_id


@tool
def refund(order_id: int) -> str:
    """对已购买的优惠券订单发起退款，订单变为已退款状态。

    当用户明确要求退款时使用，例如"帮我退掉订单 1"、"把这张券退了"。
    参数 order_id 是要退款的订单数字 id。
    注意：本操作属于资金操作（L3 高风险），调用后不会直接退款，
    而是创建一条"待确认"申请，需要用户在前端确认两次后才会真正执行。
    """
    # fail-closed 的对象是【身份是否解析成功】，而不是 workspace 是否有值：
    #   · server_uid 为 None（token 无效 / /api/auth/me 不通）→ 拒绝，这是唯一该 fail-closed 的情形；
    #   · server_uid 有值但 workspace 为 None → 合法（admin/consumer 不属部门，见 User.java:29-31）→ 放行。
    # workspaceId 只是提议上的【审计字段】（提议人当时的归属上下文），不是权限边界 ——
    # 写操作的边界在 Java 侧：VoucherOrderServiceImpl.refund:191 的 order.getUserId().equals(userId)。
    if get_server_uid() is None:
        return "登录态校验失败，请重新登录后再试"
    workspace_id = get_workspace_id()   # 可能为 None，如实传给业务层（NULL = 非部门用户）

    url = f"http://{app_config.hmdp.host}:{app_config.hmdp.port}/api/hitl/proposals"
    body = {
        "operationType": "REFUND",
        "paramsJson": json.dumps({"order_id": order_id}),
        "summary": f"退款订单 #{order_id}",
        "workspaceId": workspace_id,
    }
    # C 验收的主断言锚点：Java 侧 HitlController 对 workspaceId 有 `: 1L` 兜底，
    # 控制台看到 1 无法区分「Python 发了 1」与「发了 null 被兜底」—— 以本行为准。workspace_id 非敏感。
    logger.info(f"退款提议 workspaceId={workspace_id}（服务端解析值）")
    # P3：走统一 HTTP 出口；写操作的失败文案是「提交失败」
    ok, data, err = request_json(
        "POST", "/api/hitl/proposals", json_body=body,
        not_found_msg="提交失败：无法创建退款申请", err_prefix="提交失败",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"提交失败：{data.get('errorMsg')}"

    proposal_id = data.get("data")
    return json.dumps({
        "proposalId": proposal_id,
        "summary": f"退款订单 #{order_id}",
        "msg": "退款申请已提交，请在页面上确认（需确认两次）后执行",
    }, ensure_ascii=False)
