"""P12 槽位注入的契约测试（纯函数，免 LLM / 免 Docker）

背景：`router._check_slots` 把槽位归一化后写进 `state["slots"]`，但子图此前**从不消费**它，
LLM 只能拿原始 query 二次解析（可能猜出与路由不同的结果）。

本文件锁死三件事：
1. `known_slots_text` 只注入**已归一化**（int）的值 —— 这是防"注入说谎"的核心；
2. `_check_slots` 的形态契约：纯十进制数字 → int；`resolve_by` 本地未收录 → **保留 str 原文**
   （放行给工具层远端兜底，既不反问用户也不伪造成 id）；
3. tool_call 子图 schema 带上 slots（否则父图投影不进来，注入永远拿不到值）。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agent.nodes.router import _check_slots  # noqa: E402
from app.agent.nodes.tool_call_graph import ToolCallState  # noqa: E402
from app.agent.slots import known_slots_text  # noqa: E402


# ---------------- known_slots_text：只注入 int ----------------

def test_injects_normalized_int():
    assert known_slots_text({"shop_id": 1}) == "shop_id=1"


def test_excludes_bool():
    # isinstance(True, int) 为 True，但 bool 不是"已归一化 id"；用 type(v) is int 严格排除
    assert known_slots_text({"shop_id": True}) is None
    assert known_slots_text({"shop_id": False}) is None


def test_excludes_unresolved_original_text():
    # not_found 放行的原文（"海底捞"）本就该由工具拿名称走远端兜底，注入会说谎
    assert known_slots_text({"shop_id": "海底捞"}) is None


def test_excludes_str_typed_id():
    # 旧的 P6 快速路径曾写 str 型 id；这类值也一律不注入（现已改为 int）
    assert known_slots_text({"shop_id": "2"}) is None


def test_empty_and_none():
    assert known_slots_text({}) is None
    assert known_slots_text(None) is None


def test_mixed_only_int_survives():
    assert known_slots_text({"shop_id": 1, "note": "海底捞", "flag": True}) == "shop_id=1"


# ---------------- _check_slots：形态契约 ----------------

def test_plain_number_becomes_int():
    slots = {"shop_id": "1"}
    missing, info = _check_slots("query_shop", slots)
    assert missing is None and info == {}
    assert slots["shop_id"] == 1, "纯十进制数字必须被归一化成 int（形态契约）"


def test_not_found_keeps_original_text():
    """本地未收录的店铺名必须原样保留（str）：不当 missing 反问，也不伪造成 id"""
    slots = {"shop_id": "不存在的店名xyz"}
    missing, _ = _check_slots("query_shop", slots)
    assert missing is None, "resolve_by 未收录应放行给工具层远端兜底，不算 missing"
    assert slots["shop_id"] == "不存在的店名xyz", "必须保留原文（str），供工具拿名称去远端搜"


def test_isdigit_trap_does_not_raise():
    """isdigit() 对 "①" 为 True 但 int() 抛 ValueError —— isdecimal 下应安静走实体解析分支"""
    slots = {"shop_id": "①"}
    missing, _ = _check_slots("query_shop", slots)
    assert slots["shop_id"] == "①", "不该被 int() 崩掉，也不该被当成已归一化的 id"
    assert missing is None


# ---------------- 子图 schema ----------------

def test_tool_call_state_declares_slots():
    assert "slots" in ToolCallState.__annotations__, "子图 schema 不带 slots 的话，父图投影不进来"
