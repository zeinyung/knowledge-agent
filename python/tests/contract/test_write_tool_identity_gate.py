"""P15 收尾：写操作工具的 fail-closed 判据是【身份是否解析成功】，不是 workspace 是否有值。

背景：`refund` / `publish_blog` 原先在 `get_workspace_id()` 为 None 时一律拒绝 —— 但
admin/consumer 不属部门、workspace 合法为 NULL（kava 侧 `User.java:29-31`），一刀切会挡住
他们退自己的订单，违反"任何角色只能退自己的订单"这条前提。修正后判据改为
`get_server_uid() is None`（身份没能从 /api/auth/me 解析出来）。

⚠️ 这个分支**端到端不可达**，只能在这里做单元测试：要让 `refund` 被调用就得订单查得到，
而订单查得到就意味着 token 有效、`server_uid` 必然有值。（原 e2e 的"无效 token"用例
实际停在 `query_order` 的 401 上，根本走不到 refund。）
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.agent.tools.refund import refund  # noqa: E402
from app.core.user_context import set_server_uid, set_workspace_id  # noqa: E402


def test_refund_rejects_when_identity_unresolved():
    """身份未解析（server_uid=None）→ 拒绝，且话术指向登录态而不是 workspace"""
    set_server_uid(None)
    set_workspace_id(None)
    out = refund.func(order_id=1)
    assert "登录态校验失败" in out, out


def test_refund_passes_when_identity_ok_but_workspace_is_null():
    """身份解析成功但 workspace 为 NULL（admin/consumer 的合法态）→ 不再被误挡。

    放行后它会去调 Java；本测试只断言"不是 fail-closed 那条话术"——不依赖 Java 可用。
    """
    set_server_uid("15")
    set_workspace_id(None)
    out = refund.func(order_id=1)
    assert "登录态校验失败" not in out, out
