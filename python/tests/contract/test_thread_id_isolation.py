"""P8 会话线程键隔离的契约测试（纯函数，免 LLM / 免 Docker）

背景：checkpointer 的线程键如果只做「带前缀才采信、否则丢弃成 <uid>:default」，
未认证请求（uid 恒为 anonymous）会把 alice:1 / bob:1 这类无前缀值统统改写成
anonymous:default —— 所有匿名请求共用同一线程、上下文互串。

本测试锁死 normalize_thread_id 的契约：
1. 合法前缀原样采信（幂等）；
2. 无前缀 → 补前缀保留，不同值仍互不干扰；
3. 跨身份不可读：伪造他人 thread_id 一定被加上自己的前缀。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.query_service import normalize_thread_id  # noqa: E402


def test_keeps_valid_prefixed_value():
    assert normalize_thread_id("5", "5:abc") == "5:abc"


def test_anonymous_keeps_its_own_thread_id():
    # 核心修复：无前缀值不再被丢弃成 anonymous:default
    assert normalize_thread_id("anonymous", "alice:1") == "anonymous:alice:1"


def test_anonymous_thread_ids_stay_distinct():
    # 两个不同的匿名 thread_id 必须落进不同线程（否则上下文互串）
    assert normalize_thread_id("anonymous", "alice:1") != normalize_thread_id("anonymous", "bob:1")


def test_blank_falls_back_to_default():
    assert normalize_thread_id("anonymous", None) == "anonymous:default"
    assert normalize_thread_id("anonymous", "") == "anonymous:default"
    assert normalize_thread_id("anonymous", "   ") == "anonymous:default"


def test_cannot_reach_another_users_thread():
    # 伪造他人的 thread_id → 只会得到 5:alice:1，读不到 alice 自己的线程
    forged = normalize_thread_id("5", "alice:1")
    assert forged == "5:alice:1"
    assert forged != normalize_thread_id("anonymous", "alice:1")


def test_similar_prefix_is_not_confused():
    # uid=1 传 "12:abc" 不能被当成「合法前缀」而原样采信
    assert normalize_thread_id("1", "12:abc") == "1:12:abc"


def test_cross_identity_same_value_differs():
    # 同一个 thread_id 值在不同身份下必须落到不同线程
    assert normalize_thread_id("7", "shared:1") != normalize_thread_id("anonymous", "shared:1")


def test_nested_prefix_is_preserved():
    assert normalize_thread_id("anonymous", "anonymous:alice:1") == "anonymous:alice:1"


def test_idempotent():
    once = normalize_thread_id("anonymous", "alice:1")
    assert normalize_thread_id("anonymous", once) == once


def test_strips_whitespace():
    assert normalize_thread_id("anonymous", "  alice:1  ") == "anonymous:alice:1"
