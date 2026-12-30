"""检索策略配置加载器（conf/retrieval_policy.yaml）

与 `app/conf/answer_policy.py` 同构：点分路径读取 + 读取失败回退内置默认值，
保证主链路不因配置缺失而中断。

职责边界：
- `answer_policy`  管"答案怎么给"（证据评估、三态输出、拒答口径）
- `retrieval_policy` 管"证据怎么找"（需求分解、配额分配、多样性）
两者分开，避免一个文件里塞两种关注点。
"""

from pathlib import Path
from typing import Any

import yaml

from app.core.log import logger

_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "conf" / "retrieval_policy.yaml"

_DEFAULTS: dict[str, Any] = {
    "version": 0,
    "decompose": {"enabled": True, "mode": "shadow", "max_sub_questions": 4, "use_rules_first": True},
    "demand_retrieval": {
        "enabled": False, "budget_total": 5, "floor_k": 2, "recall_top_m": 10,
        "unify_by": "parent_query", "truncate_by": "unified_score",
    },
    "diversity": {"strategy": "none", "per_doc_max": 2, "mmr_lambda": 0.7},
    "context": {"max_tokens": 3000, "per_demand_min_tokens": 400},
}


def _load() -> dict[str, Any]:
    try:
        with open(_POLICY_PATH, encoding="utf-8") as f:
            loaded = (yaml.safe_load(f) or {}).get("retrieval_policy")
        if not isinstance(loaded, dict):
            raise ValueError("retrieval_policy 段缺失或格式不对")
        return loaded
    except Exception as e:  # noqa: BLE001
        logger.warning(f"检索策略配置读取失败（{e}），使用内置默认值")
        return dict(_DEFAULTS)


RETRIEVAL_POLICY: dict[str, Any] = _load()


def policy(path: str, default: Any = None) -> Any:
    """按点分路径读配置，例如 policy("demand_retrieval.floor_k", 2)"""
    node: Any = RETRIEVAL_POLICY
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node
