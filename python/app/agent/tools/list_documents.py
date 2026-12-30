"""
文档列表查询工具

供 tool_call 子图通过 Function Calling 调用：LLM 决定调用本工具时，
ToolNode 执行 list_documents，内部通过 HTTP 调用 Java 业务层（hmdp-app）
的 /api/document/overview 接口查询知识库文档清单（脱敏，不含全文）。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.user_context import get_user_token


@tool
def list_documents(
    workspace_id: int = 0,
    start_date: str = "",
    end_date: str = "",
) -> str:
    """查询知识库已上传的文档清单，返回文件名、类型、所属部门、上传时间。

    当用户想了解"有哪些文档/政策"时使用，例如"目前都上传了哪些文档"、
    "2026年1月1日到1月31日增加了哪些文档"、"列出昨天加入的文档"。
    参数含义：
      workspace_id 部门 id（1=运营部 等），0 或不填表示不限部门；
      start_date 起始日期，格式 yyyy-MM-dd，如 "2026-01-01"，空表示不限；
      end_date 截止日期，格式 yyyy-MM-dd，如 "2026-01-31"，空表示不限。
    时间范围按文档的上传（创建）时间过滤。只查清单，不返回文档正文。
    """
    params = {}
    if workspace_id:
        params["workspaceId"] = workspace_id
    if start_date:
        params["startDate"] = start_date
    if end_date:
        params["endDate"] = end_date

    # P3：走统一 HTTP 出口（原先只兜 HTTPStatusError，ConnectError 会穿透）
    ok, data, err = request_json(
        "GET", "/api/document/overview", params=params,
        not_found_msg="查询失败：文档清单接口暂时不可用",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"查询失败：{data.get('errorMsg')}"

    docs = data.get("data") or []
    summary = [
        {
            "id": d.get("id"),
            "title": d.get("title"),
            "fileType": d.get("fileType"),
            "workspaceId": d.get("workspaceId"),
            "createdAt": d.get("createdAt"),
            "updatedAt": d.get("updatedAt"),
        }
        for d in docs
    ]
    return json.dumps(summary, ensure_ascii=False)
