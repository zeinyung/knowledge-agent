"""契约测试：/api/query 的认证门（不允许游客试用）

背景：原先 `/api/query` 对未带 token 的请求不拒绝，只把 uid 降级成 "anonymous"
（`query_service.py:187` 的 `effective_user_id = server_uid or "anonymous"`），于是所有未登录
请求共用 `memory/anonymous.json` 与 `anonymous:default` 会话 —— 既是**并发写冲突**
（`add_facts` 是 `load → 改 → save` 全量覆写，后写者抹掉前写者），也是**不同人之间互相注入
长期记忆**（A 的偏好被读给 B）。

产品决定：**不允许游客试用**，未认证一律拒绝。本文件锁死两件事：

1. 【路由层】无 token / 空白 token → **401**。不是 200，也不是降级放行。
2. 【服务层】有 token 但业务层解析不出身份（`server_uid is None`）→ **首帧一条 type=error**。
   ⚠️ 不能 raise：`query()` 是 async generator，首帧前 raise 会让 Starlette 先发 200 头，
   客户端拿到「200 + 空 body + 应用日志零输出」（P15 那次 NameError 事故即为此）。

⚠️ 第一次写 API 测试的坑（沿用 test_query_auth.py 的备忘）：spy `set_user_token` 必须打在
**消费者模块** `app.services.query_service.set_user_token`。这里不需要 spy，故不涉及。
"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.api.dependencies import get_query_service  # noqa: E402
from app.api.routers.query_router import query_router  # noqa: E402
from app.services.query_service import QueryService  # noqa: E402


class _FakeService:
    """替身：只记录路由层是否放行，不执行真实链路"""

    def __init__(self):
        self.called = False
        self.received = None

    async def query(self, query, user_workspace_id=None, thread_id=None, user_id=None, authorization=None):
        self.called = True
        self.received = authorization
        yield 'data: {"type": "result", "data": {"answer": "ok", "sources": []}}\n\n'


def _client() -> tuple[TestClient, _FakeService]:
    app = FastAPI()
    app.include_router(query_router)
    svc = _FakeService()
    app.dependency_overrides[get_query_service] = lambda: svc
    return TestClient(app), svc


# ---------------- ① 路由层：未认证必须 401 ----------------

def test_no_token_returns_401():
    """不带任何 token → 401，且**不进入 service**（快速失败，省一次 /api/auth/me 往返）"""
    client, svc = _client()
    r = client.post("/api/query", json={"query": "x"})
    assert r.status_code == 401, "未认证必须 401，不能降级放行（不允许游客试用）"
    assert not svc.called, "401 应在路由层短路，不应把请求交给 service"


def test_blank_token_returns_401():
    """空白 token 等同未认证（normalize_token 会把 "   " 归一成空串）"""
    client, svc = _client()
    for blank in ("", "   "):
        r = client.post("/api/query", json={"query": "x", "authorization": blank})
        assert r.status_code == 401, f"空白 token {blank!r} 必须 401"
    assert not svc.called


# ---------------- ② 路由层：有 token 必须放行（回归保护） ----------------

def test_header_token_passes_through():
    """带 token → 200，且原样透传给 service（取值顺序见 test_query_auth.py）"""
    client, svc = _client()
    r = client.post("/api/query", json={"query": "x"}, headers={"Authorization": "Bearer GOOD-TOKEN"})
    assert r.status_code == 200
    assert svc.received == "Bearer GOOD-TOKEN"


def test_body_token_passes_through():
    """兼容尚未迁移的调用方：请求体字段里的 token 也算已认证"""
    client, svc = _client()
    r = client.post("/api/query", json={"query": "x", "authorization": "BODY-TOKEN"})
    assert r.status_code == 200
    assert svc.received == "BODY-TOKEN"


# ---------------- ③ 服务层：身份解析失败 → 首帧 type=error（不是 raise） ----------------

def _bare_service() -> QueryService:
    """绕过 __init__（9 个仓储依赖与本次断言无关），只装 _resolve_identity。

    门位于 `query()` 的 setup 段，在构造 state/context（会碰 self.*_repository）之前，
    所以不需要任何真实依赖。
    """
    return object.__new__(QueryService)


def _frames(service: QueryService, question: str) -> list[str]:
    async def _collect():
        return [f async for f in service.query(question)]

    return asyncio.run(_collect())


def test_unresolved_identity_yields_error_first_frame():
    """server_uid 为 None（token 无效 / 业务层不可用）→ 首帧就是 error，且不跑图"""
    svc = _bare_service()
    svc._resolve_identity = AsyncMock(return_value=(None, None, None))

    frames = _frames(svc, "问题")

    assert len(frames) == 1, f"应只产出一帧错误，实际 {len(frames)} 帧"
    payload = json.loads(frames[0].removeprefix("data: ").strip())
    assert payload["type"] == "error", "身份未解析必须产出 type=error"
    assert "登录" in payload["message"], "话术要提示重新登录，便于前端跳登录页"


def test_error_frame_is_sse_shaped():
    """SSE 帧格式契约：以 'data: ' 开头、以两个换行结束（前端按帧解析的前提）"""
    svc = _bare_service()
    svc._resolve_identity = AsyncMock(return_value=(None, None, None))

    frame = _frames(svc, "问题")[0]

    assert frame.startswith("data: ")
    assert frame.endswith("\n\n")
