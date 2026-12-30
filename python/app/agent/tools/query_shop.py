"""店铺查询工具（双形态参数：数字编号 或 店铺名称）

供 tool_call 子图通过 Function Calling 调用。设计要点（P1-2 方案 A）：

- 参数支持 `shop_id` 或 `shop_name` **二选一**；
- 给了名称时：**先在本地别名资产解析**（`app/services/entity_resolver.py`），
  解析不到再调后端 `GET /api/shop/search` 兜底；
- **严禁从名称里"猜"数字编号**：`103茶餐厅` 的 103 不是店铺 id ——
  这类输入会被解析判为 not_found（`exact_id_unknown`），而不是直接去查一个不存在的记录
  （实测旧版工具会把 103 当成 id 传下去）；
- 名称对应多家店时**返回候选列表**，由 LLM 列给用户确认，而不是自行挑一个。

参数契约见 `contracts/shop_api.yaml`（由 `tests/contract/test_tool_api_contract.py` 守住）。
"""

import json

import httpx
from langchain_core.tools import tool

from app.agent.tools._http import request_json

from app.conf.app_config import app_config
from app.services.entity_resolver import entity_resolver


def _base_url() -> str:
    return f"http://{app_config.hmdp.host}:{app_config.hmdp.port}"


def _search_backend_by_name(name: str, limit: int = 5) -> list[dict]:
    """资产未命中时的远程兜底：GET /api/shop/search。失败返回空列表（不抛异常）"""
    # P3：走统一 HTTP 出口。原先的裸 raise_for_status + 裸 except 只保证了「不抛」，
    # 但失败原因（后端 500 / 网络不可用）全被丢掉，排查时无据可查。
    ok, data, _ = request_json(
        "GET", "/api/shop/search", params={"name": name, "limit": limit}
    )
    if not ok:
        return []
    return (data.get("data") or []) if isinstance(data, dict) and data.get("success") else []


def _candidate_brief(shop: dict) -> dict:
    """候选精简字段（只回传决策所需，控制工具输出长度）。

    兼容两种来源：后端返回的实体（name/area/score/openHours）与本地资产条目（canonical/aliases）。
    """
    return {
        "id": shop.get("id"),
        "name": shop.get("name") or shop.get("canonical"),
        "area": shop.get("area"),
        "score": shop.get("score"),
        "openHours": shop.get("openHours"),
    }


def _need_confirm_payload(shop_name: str, candidates: list[dict]) -> str:
    return json.dumps(
        {
            "need_confirm": True,
            "message": f"「{shop_name}」匹配到多家店铺，请让用户确认是哪一家",
            "candidates": candidates,
        },
        ensure_ascii=False,
    )


@tool
def query_shop(shop_id: int = 0, shop_name: str = "") -> str:
    """查询店铺详情，返回名称、地址、商圈、评分、销量、营业时间等。

    两个参数二选一（至少给一个）：
      - shop_id：店铺数字编号（用户说了"1 号店铺"这类编号时用）；
      - shop_name：店铺名称（用户只说了店名时用，如"海底捞"、"103茶餐厅"、"INLOVE KTV"）。

    重要：不要从名称里猜数字编号。"103茶餐厅"里的 103 不是店铺 id ——
    这种输入请用 shop_name 传参，由工具内部解析。

    若名称对应多家店（如同一连锁的不同分店），工具会返回候选列表；
    此时请把候选列给用户、让他确认是哪一家，不要自行选一个。
    """
    # ① 名称 → 编号：先本地别名资产解析，未命中再走后端搜索兜底
    if not shop_id and shop_name:
        resolution = entity_resolver.resolve("shop", shop_name)

        if resolution.is_ambiguous:
            # 资产条目只有 id/canonical；完整候选信息（商圈/评分/营业时间）走后端取，
            # 后端不可用时降级用资产条目（仍足以让用户确认"是哪一家"）
            hits = _search_backend_by_name(shop_name)
            candidates = [_candidate_brief(s) for s in hits] or [
                _candidate_brief(item) for item in resolution.candidates
            ]
            return _need_confirm_payload(shop_name, candidates)

        if resolution.found and resolution.entity_id:
            shop_id = int(resolution.entity_id)
        else:
            hits = _search_backend_by_name(shop_name)
            if not hits:
                return f"查询失败：库中没有匹配「{shop_name}」的店铺（请确认名称，或改用店铺编号查询）"
            if len(hits) > 1:
                return _need_confirm_payload(shop_name, [_candidate_brief(s) for s in hits])
            shop_id = int(hits[0]["id"])

    if not shop_id:
        return "查询失败：需要店铺编号或店铺名称，二者至少提供一个"

    # ② 按编号查详情（P3：走统一 HTTP 出口，404 返回文案而非抛异常 ——
    #    曾因裸 raise_for_status 导致 404 时异常穿透、整条回复 0 字，累计观测 6 例）
    ok, data, err = request_json(
        "GET", f"/api/shop/{shop_id}",
        not_found_msg=f"查询失败：库中没有编号为 {shop_id} 的店铺（请确认编号，或改用店铺名称查询）",
    )
    if not ok:
        return err
    if not data.get("success"):
        return f"查询失败：{data.get('errorMsg')}"
    return json.dumps(data["data"], ensure_ascii=False)
