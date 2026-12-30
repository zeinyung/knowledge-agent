"""契约测试：/api/query 的 token 取值顺序与「裸 token」归一化（P15 收尾）

背景：token 原先只从请求体字段取（`query_schema.authorization`），与 `document_router` 的
`Header(None)` 不一致 —— 只发标准 `Authorization` header 的客户端拿不到身份（实测 P9 收 403，
而 `/api/shop/list` 恰好是公开接口，把问题掩盖了）。

本文件锁死两件事：
1. `/api/query` 的取值顺序：**header 优先 → 请求体回退**（回退兼容尚未迁移的调用方）；
2. `normalize_token` 的**裸 token 契约** —— ContextVar 只存裸 token，`Bearer ` 前缀由
   `_http.auth_headers` 独家拼装（否则会拼出 `Bearer Bearer <jwt>`，Java `substring(7)` 直接失败）。

⚠️ 两条第一次写 API 测试的坑，记在这里备忘：
- 若要 spy `set_user_token`，必须打在**消费者模块** `app.services.query_service.set_user_token`。
  它是 `from ... import set_user_token`，名字在导入时就绑进了 query_service 的命名空间；
  打在 `app.core.user_context.set_user_token` 上**不会生效**。（`set_workspace_id` 同理。）
- `/api/query` 是 SSE，`query()` 是 async generator，`set_user_token` 在首次取件时才执行。
  这里用 `TestClient` 的**非 stream** 形式，它会读完整流，返回后即可断言。
"""

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.api.dependencies import get_query_service  # noqa: E402
from app.api.routers.query_router import query_router  # noqa: E402
from app.core.user_context import normalize_token  # noqa: E402


class _FakeService:
    """替身：不做任何真实工作，只记录路由层传下来的 authorization"""

    def __init__(self):
        self.received = None

    async def query(self, query, user_workspace_id=None, thread_id=None, user_id=None, authorization=None):
        self.received = authorization
        yield 'data: {"type": "result", "data": {"answer": "ok", "sources": []}}\n\n'


def _client() -> tuple[TestClient, _FakeService]:
    app = FastAPI()
    app.include_router(query_router)
    svc = _FakeService()
    app.dependency_overrides[get_query_service] = lambda: svc
    return TestClient(app), svc


# ---------------- ① 取值顺序：header 优先 → 请求体回退 ----------------

def test_header_takes_priority():
    client, svc = _client()
    r = client.post(
        "/api/query",
        json={"query": "x", "authorization": "BODY-TOKEN"},
        headers={"Authorization": "Bearer HEADER-TOKEN"},
    )
    assert r.status_code == 200
    assert svc.received == "Bearer HEADER-TOKEN", "header 应优先于请求体字段"


def test_header_name_is_case_insensitive():
    client, svc = _client()
    client.post("/api/query", json={"query": "x"}, headers={"authorization": "Bearer LOWER-HEADER"})
    assert svc.received == "Bearer LOWER-HEADER"


def test_body_fallback_for_unmigrated_callers():
    client, svc = _client()
    client.post("/api/query", json={"query": "x", "authorization": "BODY-TOKEN"})
    assert svc.received == "BODY-TOKEN"


def test_no_token_at_all_is_rejected():
    """契约变更（不允许游客试用）：无 token 不再放行，改为 401。

    原断言 `svc.received is None` 记录的是「降级放行」的旧契约（uid 会被折成 anonymous，
    于是所有匿名请求共用 memory/anonymous.json 与 anonymous:default 会话）。认证门已取代它，
    详见 test_query_auth_gate.py；保留此条以免旧行为被无声恢复。
    """
    client, svc = _client()
    r = client.post("/api/query", json={"query": "x"})
    assert r.status_code == 401
    assert svc.received is None, "401 应在路由层短路，请求不该到达 service"


# ---------------- ② normalize_token：裸 token 契约 ----------------

def test_normalize_strips_bearer_case_insensitively():
    assert normalize_token("Bearer abc") == "abc"
    assert normalize_token("bearer abc") == "abc"
    assert normalize_token("BEARER abc") == "abc"


def test_normalize_keeps_bare_token():
    assert normalize_token("abc.def.ghi") == "abc.def.ghi"


def test_normalize_degenerate_inputs():
    assert normalize_token(None) == ""
    assert normalize_token("") == ""
    assert normalize_token("   ") == ""
    assert normalize_token("Bearer ") == ""
