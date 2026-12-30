"""工具 ↔ 后端接口 契约一致性测试（CI 门禁）

断言三件事（契约声明在 `contracts/shop_api.yaml`）：
  ① 每个工具对 LLM 暴露的 `accepts` == 其函数签名参数集
     —— 工具改了参数却不更新契约 → 失败；
  ② 每个工具调用接口时发送的参数 ⊆ 该接口声明的 `params`
     —— 工具发了后端不认的参数（曾发生：category/sortBy 被 Spring 静默忽略）→ 失败；
  ③ 契约登记的接口都被某个工具使用（防僵尸契约）；
  ④ 归一化用例：Python 侧实现与契约声明一致
     （Java 侧由 TextNormalizerTest 读同一份 cases 校验，见 kava 项目测试）。

运行：
    .venv/Scripts/python.exe -m pytest tests/contract/test_tool_api_contract.py -q
"""

import inspect
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.agent.tools import TOOLS  # noqa: E402
from app.services.text_normalizer import core_keyword, normalize  # noqa: E402

CONTRACT = yaml.safe_load(
    (ROOT / "contracts" / "shop_api.yaml").read_text(encoding="utf-8")
)["contracts"]["shop"]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}
ENDPOINTS = {e["path"]: e for e in CONTRACT["endpoints"]}


def test_every_contract_tool_exists():
    """契约里声明的工具必须真实存在于工具注册表"""
    missing = [t["name"] for t in CONTRACT["tools"] if t["name"] not in TOOLS_BY_NAME]
    assert not missing, f"契约声明了工具但工具集里没有：{missing}"


def test_tool_accepts_match_signature():
    """① 工具的契约参数集 == 函数签名参数集"""
    mismatches = []
    for spec in CONTRACT["tools"]:
        actual = list(inspect.signature(TOOLS_BY_NAME[spec["name"]].func).parameters)
        if set(actual) != set(spec["accepts"]):
            mismatches.append(f"{spec['name']}: 契约={spec['accepts']} 实际={actual}")
    assert not mismatches, "工具参数与契约不一致：\n" + "\n".join(mismatches)


def test_tool_sends_subset_of_endpoint_params():
    """② 工具发送的参数必须是后端接口声明过的（防静默忽略）"""
    problems = []
    for spec in CONTRACT["tools"]:
        for call in spec["calls"]:
            path = call["path"]
            if path not in ENDPOINTS:
                problems.append(f"{spec['name']} 调用了未登记的接口 {path}")
                continue
            unknown = set(call["sends"]) - set(ENDPOINTS[path]["params"])
            if unknown:
                problems.append(f"{spec['name']} → {path} 发送了后端未声明的参数 {unknown}")
    assert not problems, "工具与后端接口参数不匹配：\n" + "\n".join(problems)


def test_every_endpoint_used_by_some_tool():
    """③ 反向检查：契约里登记的接口都应被某个工具使用（防僵尸契约）"""
    used = {call["path"] for spec in CONTRACT["tools"] for call in spec["calls"]}
    unused = [path for path in ENDPOINTS if path not in used]
    assert not unused, f"契约登记的接口没有工具使用：{unused}"


def test_sort_by_enum_consistent():
    """排序字段白名单必须与工具/后端一致"""
    assert set(CONTRACT["enums"]["sortBy"]) == {"score", "sold"}


@pytest.mark.parametrize("case", CONTRACT["normalization"]["cases"])
def test_normalization_python_matches_contract(case):
    """④ 归一化：Python 实现必须与契约用例逐条一致"""
    assert normalize(case["raw"]) == case["normalize"], f"normalize 不一致：raw={case['raw']!r}"
    assert core_keyword(case["raw"]) == case["core_keyword"], f"core_keyword 不一致：raw={case['raw']!r}"


# ---------------- ⑤ 错误契约：工具失败必须返回文案，不得抛异常（P3）----------------
# 背景：query_shop 曾在 GET /api/shop/{id} 返回 404 时抛 HTTPStatusError、上层未兜住
# → 整条回复 0 字（RF-019/020/021 + RH-066/067/070 累计 6 例）。
# 约定：所有工具的网络 / HTTP 失败都返回字符串文案（统一出口 app/agent/tools/_http.py）。
# P3 迁移已于 2026-10-02 完成：7 个工具全部走 `tools/_http.py`。
# 按 P13 定下的原则，这里**不留 xfail** —— xfail 会让套件保持绿色，
# 使"新增缺口"与"已知缺口"不可区分。断言是硬的。

_PROBE_ARGS = {
    "query_shop": {"shop_id": 1},
    "query_shops": {},
    "query_order": {"order_id": 1},
    "query_voucher": {"voucher_id": 1},
    "list_documents": {},
    "refund": {"order_id": 1},
    "publish_blog": {"shop_id": 1, "title": "t", "content": "c"},
}


def test_probe_args_cover_all_tools():
    """新增工具必须登记探测参数，否则错误契约测试会静默漏过它"""
    missing = set(TOOLS_BY_NAME) - set(_PROBE_ARGS)
    assert not missing, f"新增工具未在 _PROBE_ARGS 登记：{missing}"


@pytest.mark.parametrize("tool_name", sorted(TOOLS_BY_NAME))
def test_tools_never_raise_on_transport_error(tool_name, monkeypatch):
    """⑤ 传输层异常时，工具必须返回文案，而不是把异常抛给调用方"""
    import httpx as _httpx

    def _boom(*args, **kwargs):
        raise _httpx.ConnectError("simulated backend down")

    monkeypatch.setattr(_httpx, "request", _boom, raising=False)
    monkeypatch.setattr(_httpx, "get", _boom, raising=False)
    monkeypatch.setattr(_httpx, "post", _boom, raising=False)

    out = TOOLS_BY_NAME[tool_name].func(**_PROBE_ARGS[tool_name])
    assert isinstance(out, str), f"{tool_name} 应返回文案，实际返回 {type(out).__name__}"
    assert "失败" in out or "取消" in out, f"{tool_name} 返回了非失败文案：{out!r}"


def test_no_tool_calls_httpx_directly():
    """P3 防回归：工具层不得再直接调用 httpx（必须走 `_http.request_json`）

    这条挡住"以后新加的工具又写一遍裸 `raise_for_status`" —— 传输层异常穿透会导致
    整条回复 0 字（RF-019/020/021 + RH-066/067/070 累计 6 例就是这么来的）。
    """
    import re

    tools_dir = ROOT / "app" / "agent" / "tools"
    offenders = []
    for path in sorted(tools_dir.glob("*.py")):
        if path.name in {"_http.py", "__init__.py"}:
            continue
        src = path.read_text(encoding="utf-8")
        if re.search(r"httpx\.(get|post|put|delete|request)\(", src):
            offenders.append(path.name)
    assert not offenders, f"这些工具仍直接调用 httpx，未走统一出口：{offenders}"
