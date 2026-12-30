"""工具层统一的 HTTP 出口（P3）

背景：`query_shop` 曾在 `GET /api/shop/{id}` 返回 404 时抛 `HTTPStatusError`、上层未兜住
→ **整条回复 0 字**（`RF-019/020/021` + `RH-066/067/070` 累计 6 例）。
根因不是某一行写错，而是**各工具的错误契约不统一**：有的返回 `success=false`、
有的返回空列表、有的直接抛异常 —— 上层无法用同一套逻辑降级。

本模块提供唯一出口：**任何失败都转成 `(False, None, err_msg)`，绝不抛给调用方**。
新工具一律走这里；老工具逐步迁移（迁移清单见 `learning/审查包/审查结果.md` 的 P3）。
"""

import httpx

from app.conf.app_config import app_config
from app.core.log import logger
from app.core.user_context import get_user_token


def base_url() -> str:
    """业务层基地址（hmdp）"""
    return f"http://{app_config.hmdp.host}:{app_config.hmdp.port}"


def auth_headers() -> dict:
    """带用户 token（业务层做登录态与行级权限校验）"""
    token = get_user_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def request_json(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json_body: object | None = None,
    not_found_msg: str = "查询失败：记录不存在",
    err_prefix: str = "查询失败",
) -> tuple[bool, object | None, str]:
    """统一 HTTP 出口，返回 `(ok, data, err_msg)`。

    - 404          → `not_found_msg`（业务语义由调用方决定文案）
    - 其它 4xx/5xx → 状态码文案
    - 连接/超时等  → 异常类名文案（附日志，便于定位是后端不可用还是网络问题）

    `err_prefix` 供写操作类工具改成「提交失败」（读操作默认「查询失败」）。
    """
    url = f"{base_url()}{path}"
    try:
        resp = httpx.request(
            method, url, params=params, json=json_body,
            timeout=10.0, trust_env=False, headers=auth_headers(),
        )
        if resp.status_code == 404:
            return False, None, not_found_msg
        resp.raise_for_status()
        return True, resp.json(), ""
    except httpx.HTTPStatusError as e:  # 4xx/5xx（404 已在上面拦掉）
        return False, None, f"{err_prefix}：服务返回 {e.response.status_code}"
    except Exception as e:  # noqa: BLE001  连接/超时/解析等一切失败
        logger.warning(f"工具调用失败 {method} {path}：{type(e).__name__}: {e}")
        return False, None, f"{err_prefix}：服务暂不可用（{type(e).__name__}）"
