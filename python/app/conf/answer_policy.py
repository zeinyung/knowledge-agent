"""答案策略配置加载器（conf/answer_policy.yaml）

把"是否允许推导 / 何时算证据足够 / 指标阈值"从代码里抽出来，供各节点与评测脚本读取。
读取失败时回退内置默认值，保证主链路不因配置缺失而中断。
"""

from pathlib import Path
from typing import Any

import yaml

from app.core.log import logger

_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "conf" / "answer_policy.yaml"

_DEFAULTS: dict[str, Any] = {
    "version": 0,
    "assess_evidence": {"enabled": True, "mode": "shadow", "skip_if_context_lt": 400, "enable_derivation": False},
    "tri_state": {"enabled": False, "require_citation": True},
    "metrics": {"over_refusal_target": 0.02, "partial_rate_warn": 0.30},
}


def _load() -> dict[str, Any]:
    try:
        with open(_POLICY_PATH, encoding="utf-8") as f:
            loaded = (yaml.safe_load(f) or {}).get("answer_policy")
        if not isinstance(loaded, dict):
            raise ValueError("answer_policy 段缺失或格式不对")
        return loaded
    except Exception as e:  # noqa: BLE001
        logger.warning(f"答案策略配置读取失败（{e}），使用内置默认值")
        return dict(_DEFAULTS)


ANSWER_POLICY: dict[str, Any] = _load()


def policy(path: str, default: Any = None) -> Any:
    """按点分路径读配置，例如 policy("assess_evidence.mode", "shadow")"""
    node: Any = ANSWER_POLICY
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node
