"""技能 ↔ 工具 ↔ 子图 的对齐检查（P13 机制层）

背景：`query_shops` / `refund` / `publish_blog` / `list_documents` 这四个工具**有实现**，
但**路由层没有入口**（`query_shops` 因此 0/10 可达）—— 而**没有任何测试会发现这件事**。
本文件把"对齐关系"变成可检查的断言：

- ①③④ 是**硬断言**（不用 xfail —— xfail 会让套件保持绿色，使"新增未挂入口"与
  "已知缺口"不可区分，也没有收敛压力）；
- ② 用"只许收缩的白名单"显式登记已知缺口：新增缺口 → 硬失败；
  白名单里的工具一旦被覆盖却没删 → 也硬失败（给缺口收敛压力）。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.agent.graph import agent_graph  # noqa: E402
from app.agent.skills.skills import SKILL_REGISTRY  # noqa: E402
from app.agent.tools import TOOLS  # noqa: E402

# 已知「有工具实现、但路由层无入口」的工具 —— **只许收缩**：
#   list_documents / refund / publish_blog 视为**未交付功能**（见 learning/审查包/审查结果.md 的 P13）。
#   ⚠️ 补上任何一个技能的 tools 声明后，必须同时把它从这里删掉（② 会强制）。
ALLOWED_UNCOVERED = {"list_documents", "refund", "publish_blog"}


def _covered_tools() -> set[str]:
    """所有技能声明覆盖的工具名"""
    return {t for s in SKILL_REGISTRY for t in s.get("tools", [])}


def test_no_newly_uncovered_tool():
    """① 新增工具又漏挂路由入口 → 硬失败"""
    uncovered = {t.name for t in TOOLS} - _covered_tools()
    newly = uncovered - ALLOWED_UNCOVERED
    assert not newly, (
        f"以下工具没有路由入口，且不在已知白名单里：{sorted(newly)}。"
        "要么在 skills.py 补一个声明了 tools 的技能，要么显式加进 ALLOWED_UNCOVERED（并说明原因）"
    )


def test_allowlist_has_no_stale_entries():
    """② 白名单只许收缩：已被覆盖的工具必须从白名单移除"""
    stale = ALLOWED_UNCOVERED & _covered_tools()
    assert not stale, f"这些工具已有技能入口，请从 ALLOWED_UNCOVERED 移除：{sorted(stale)}"


def test_every_skill_maps_to_an_existing_subgraph():
    """③ 技能声明的子图必须是父图真实节点（防拼写错误 / 漏挂载）"""
    nodes = set(agent_graph.get_graph().nodes)
    missing = [
        (s["name"], s.get("subgraph") or s["name"])
        for s in SKILL_REGISTRY
        if (s.get("subgraph") or s["name"]) not in nodes
    ]
    assert not missing, f"以下技能指向了不存在的子图：(技能, 目标) = {missing}"


def test_tool_call_skills_declare_subgraph():
    """④ 声明了 tools 的技能必须走 tool_call 子图（否则工具其实不可达）"""
    bad = [
        s["name"] for s in SKILL_REGISTRY
        if s.get("tools") and (s.get("subgraph") or s["name"]) != "tool_call"
    ]
    assert not bad, f"以下技能声明了 tools 却没走 tool_call 子图：{bad}"
