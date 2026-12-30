"""店铺列表查询工具（参数与后端 /api/shop/list 契约对齐）

契约见 `contracts/shop_api.yaml`，由 `tests/contract/test_tool_api_contract.py` 守住。

背景（P0-2 实证）：本工具曾发送 `category` / `sortBy`，而后端 `/api/shop/list` 未接收 →
Spring 默认**静默忽略**未知参数，筛选"看起来生效、实际没有"。现在两侧对齐：
后端补上了 `category`（按 tb_shop_type 翻译成 type_id 过滤）与 `sortBy`（白名单 score|sold），
并新增 `name`。
"""

import json

import httpx
from app.agent.tools._http import request_json
from langchain_core.tools import tool

from app.conf.app_config import app_config
from app.core.user_context import get_user_token
from app.services.text_normalizer import core_keyword


@tool
def query_shops(
    category: str = "",
    min_score: int = 0,
    sort_by: str = "score",
    area: str = "",
    name: str = "",
) -> str:
    """按条件查询店铺列表，返回每家店的名称、商圈、评分、销量、人均价格。

    当用户想"推荐/筛选一批店铺"时使用，例如"推荐评分 4.0 以上的 KTV"、
    "附近评分高的火锅店"、"销量最高的奶茶店"。
    参数含义：
      category 店铺【类型】名称，如 "KTV"、"美食"（是类型不是店名——
               想按店名查单家店铺请用 query_shop）；
      min_score 最低评分（整数），如 4 表示评分 >= 4；
      sort_by 排序字段，只支持 "score"（按评分）或 "sold"（按销量）；
      area 商圈，为空表示不限；
      name 店名关键词（模糊匹配），仅在需要按名称筛选列表时使用。
    查询单家店铺详情请用 query_shop，不要用本工具。
    """
    # 只拼非空参数，URL 保持干净；sortBy 永远带默认值（Java 侧还有白名单兜底）
    params = {"sortBy": sort_by if sort_by in ("score", "sold") else "score"}
    if category:
        params["category"] = category
    if min_score > 0:
        params["minScore"] = min_score
    if area:
        params["area"] = area
    if name:
        # 归一化后再发给后端（与 Java util/TextNormalizer 同一套规则）
        params["name"] = core_keyword(name)

    # P3：走统一 HTTP 出口（原先只兜 HTTPStatusError，ConnectError 会穿透）
    ok, data, err = request_json(
        "GET", "/api/shop/list", params=params,
        not_found_msg="查询失败：店铺列表接口暂时不可用",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"查询失败：{data.get('errorMsg')}"

    shops = data.get("data") or []
    # 只回传 LLM 决策需要的核心字段，控制工具输出长度
    summary = [
        {
            "id": s.get("id"),
            "name": s.get("name"),
            "area": s.get("area"),
            "score": s.get("score"),
            "sold": s.get("sold"),
            "avgPrice": s.get("avgPrice"),
        }
        for s in shops
    ]
    return json.dumps(summary, ensure_ascii=False)
