"""
点评发布工具（写操作，L2 中风险：HITL 单点确认）

供 tool_call 子图通过 Function Calling 调用：LLM 决定调用本工具时，
ToolNode 执行 publish_blog。本工具【不直接发布】，而是向 Java 业务层
（hmdp-app）创建 HITL 提议（POST /api/hitl/proposals）。用户在前端
确认一次后，Java 侧才按 params_json 快照执行真实发布。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.user_context import get_server_uid, get_user_token, get_workspace_id


@tool
def publish_blog(shop_id: int, title: str, content: str) -> str:
    """为某家店铺发布一条点评。

    当用户想发布/写一条店铺点评时使用，例如"帮我给 1 号店铺写条好评"。
    参数含义：
      shop_id 店铺数字 id；
      title 点评标题；
      content 点评正文（可多行）。
    注意：本操作会公开发布点评（L2 中风险），调用后不会直接发布，
    而是创建一条"待确认"申请，需要用户在前端确认一次后才会真正发布。
    """
    # fail-closed 的对象是【身份是否解析成功】，而不是 workspace 是否有值：
    #   · server_uid 为 None（token 无效 / /api/auth/me 不通）→ 拒绝，这是唯一该 fail-closed 的情形；
    #   · server_uid 有值但 workspace 为 None → 合法（admin/consumer 不属部门）→ 放行。
    # workspaceId 只是提议上的【审计字段】，不是权限边界（写操作边界在 Java 侧的订单归属校验）。
    if get_server_uid() is None:
        return "登录态校验失败，请重新登录后再试"
    workspace_id = get_workspace_id()   # 可能为 None，如实传给业务层（NULL = 非部门用户）

    url = f"http://{app_config.hmdp.host}:{app_config.hmdp.port}/api/hitl/proposals"
    body = {
        "operationType": "PUBLISH_BLOG",
        "paramsJson": json.dumps({"shop_id": shop_id, "title": title, "content": content}),
        "summary": f"发布点评《{title}》到店铺 #{shop_id}",
        "workspaceId": workspace_id,
    }
    # P3：走统一 HTTP 出口；写操作的失败文案是「提交失败」
    ok, data, err = request_json(
        "POST", "/api/hitl/proposals", json_body=body,
        not_found_msg="提交失败：无法创建点评发布申请", err_prefix="提交失败",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"提交失败：{data.get('errorMsg')}"

    proposal_id = data.get("data")
    return json.dumps({
        "proposalId": proposal_id,
        "summary": f"发布点评《{title}》到店铺 #{shop_id}",
        "msg": "点评已提交，请在页面上确认后发布",
    }, ensure_ascii=False)
