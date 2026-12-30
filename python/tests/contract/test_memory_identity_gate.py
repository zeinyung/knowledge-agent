"""契约测试：长期记忆节点只认服务端身份，`user_id` 为空时绝不读写磁盘

背景：认证门（test_query_auth_gate.py）已保证未认证请求进不来。本文件是**纵深防御的锁**：
万一日后门被改动或放开游客，记忆层也不能退化成「所有匿名共用 memory/anonymous.json」——
那既会并发写冲突（last-writer-wins），也会让 A 的偏好被读给 B。

两个节点都已有「user_id 为空则跳过」的分支，本测试把它**锁死**：

- `recall_memory`：空 → 返回空注入结果，**不调用 store.load**；
- `extract_memory`：空 → 返回 `{}`，**不调用 store.load**（更不会写）。

断言方式是「`store.load` 一旦被调用就抛 AssertionError」，比检查返回值更强：它证明磁盘
确实没被碰过，而不是碰了之后又返回了空结果。
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.agent.nodes import extract_memory as extract_mod  # noqa: E402
from app.agent.nodes import recall_memory as recall_mod  # noqa: E402


def _runtime() -> SimpleNamespace:
    """节点用 `writer = runtime.stream_writer` 后直接调用，故 stream_writer 是可调用对象"""
    return SimpleNamespace(stream_writer=lambda event: None)


def _forbid_disk_access():
    """store.load 被调用即失败——证明节点在空 user_id 下没读过记忆文件"""
    return patch.object(
        recall_mod.store, "load", side_effect=AssertionError("空 user_id 时不应读记忆文件")
    )


# ---------------- recall_memory：空 → 不注入、不读盘 ----------------

def test_recall_skips_without_reading_disk():
    with _forbid_disk_access():
        result = asyncio.run(recall_mod.recall_memory({"user_id": ""}, _runtime()))
    assert result == {"user_facts": [], "user_interactions": []}, "空 user_id 应返回空注入结果"


def test_recall_skips_when_user_id_missing():
    """字段缺失（老 State 无该字段）与空串同义，都不阻断主链路"""
    with _forbid_disk_access():
        result = asyncio.run(recall_mod.recall_memory({}, _runtime()))
    assert result == {"user_facts": [], "user_interactions": []}


def test_recall_skips_when_user_id_is_anonymous_literal():
    """🔒 纵深防御的核心：字面量 "anonymous" 也必须被当成"无身份"处理。

    认证门之前，未认证请求的 user_id 恰好就是这个字面量；若日后门被放开而此处仍按普通
    uid 处理，所有匿名用户会重新共用一份记忆。这里先钉死"绝不落匿名"。
    """
    with _forbid_disk_access():
        result = asyncio.run(recall_mod.recall_memory({"user_id": "anonymous"}, _runtime()))
    assert result == {"user_facts": [], "user_interactions": []}


# ---------------- recall_memory：非空 → 正常读（防误伤） ----------------

def test_recall_reads_when_user_id_present(tmp_path):
    """正常路径不能被门误伤：真 uid 必须走到 store.load"""
    recalled = {
        "user_facts": ["用户偏好无糖"],
        "user_interactions": [],
    }
    with patch.object(recall_mod.store, "load", return_value=SimpleNamespace(
        facts=[SimpleNamespace(content="用户偏好无糖")], interaction_summaries=[]
    )) as mock_load:
        result = asyncio.run(recall_mod.recall_memory({"user_id": "7"}, _runtime()))
    mock_load.assert_called_once_with("7"), "真 uid 必须查记忆"
    assert result == recalled


# ---------------- extract_memory：空 → 不提取、不读盘 ----------------

def test_extract_skips_without_reading_disk():
    with patch.object(
        extract_mod.store, "load", side_effect=AssertionError("空 user_id 时不应读记忆文件")
    ):
        result = asyncio.run(extract_mod.extract_memory({"user_id": ""}, _runtime()))
    assert result == {}, "空 user_id 应直接返回，不提取"


def test_extract_skips_when_user_id_missing():
    with patch.object(
        extract_mod.store, "load", side_effect=AssertionError("空 user_id 时不应读记忆文件")
    ):
        result = asyncio.run(extract_mod.extract_memory({}, _runtime()))
    assert result == {}


def test_extract_skips_when_user_id_is_anonymous_literal():
    """🔒 同 recall：字面量 "anonymous" 不得写入任何记忆文件"""
    with patch.object(
        extract_mod.store, "load", side_effect=AssertionError("空 user_id 时不应读记忆文件")
    ):
        result = asyncio.run(extract_mod.extract_memory({"user_id": "anonymous"}, _runtime()))
    assert result == {}
