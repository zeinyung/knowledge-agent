"""judge 面板策略配置加载器（conf/judge_policy.yaml）

与 `app/conf/answer_policy.py` / `source_policy.py` 同构：点分路径读取 + 内置默认值兜底。
额外提供两个便利函数：

- `judges()`：返回**已解析凭据**的 judge 列表（缺 key/base 的 judge 会被跳过并给出原因）；
- `resolve(j)`：把配置里的一条 judge 记录解析成 `{name, model, api_key, base_url, role, caveat}`。

⚠️ 密钥只从环境变量读，本模块**不打印**任何密钥值。
"""

import os
from pathlib import Path
from typing import Any

import yaml

try:  # 评测环境（.venv-eval312）可能未装 loguru；配置加载器不应因此不可用
    from app.core.log import logger
except Exception:  # noqa: BLE001
    import logging
    logger = logging.getLogger(__name__)

_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "conf" / "judge_policy.yaml"

# 内置默认值 = 单 judge（与改造前一致），保证配置缺失时行为不变
_DEFAULTS: dict[str, Any] = {
    "version": 0,
    "judges": [{"name": "qwen_plus", "model": "qwen-plus",
                "env_key": "JUDGE_API_KEY", "env_base": "JUDGE_BASE_URL",
                "role": "primary", "caveat": None}],
    "panel": {"metrics": ["faithfulness"], "repeats": 1},
    "consistency": {"binarize_threshold": 0.8, "kappa_min": 0.6, "disagree_gap": 0.2},
    "sampling": {"per_category": 0},
}


def _load() -> dict[str, Any]:
    try:
        with open(_POLICY_PATH, encoding="utf-8") as f:
            loaded = (yaml.safe_load(f) or {}).get("judge_policy")
        if not isinstance(loaded, dict):
            raise ValueError("judge_policy 段缺失或格式不对")
        return loaded
    except Exception as e:  # noqa: BLE001
        logger.warning(f"judge 面板配置读取失败（{e}），使用内置默认值（单 judge）")
        return dict(_DEFAULTS)


JUDGE_POLICY: dict[str, Any] = _load()


def policy(path: str, default: Any = None) -> Any:
    """按点分路径读配置，例如 policy("consistency.kappa_min", 0.6)"""
    node: Any = JUDGE_POLICY
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def resolve(entry: dict) -> dict | None:
    """解析一条 judge 记录 → 带凭据的 dict；缺凭据返回 None（调用方负责告知原因）"""
    key = os.environ.get(str(entry.get("env_key") or ""), "")
    if not key:
        logger.warning(f"judge[{entry.get('name')}] 缺环境变量 {entry.get('env_key')}，已跳过")
        return None
    base_env = entry.get("env_base")
    base = os.environ.get(str(base_env), "") if base_env else ""
    if not base:
        base = str(entry.get("base_url") or "")
    return {
        "name": str(entry.get("name") or entry.get("model") or "judge"),
        "model": str(entry.get("model") or ""),
        "api_key": key,
        "base_url": base,
        "role": str(entry.get("role") or "judge"),
        "caveat": entry.get("caveat"),
    }


def judges() -> list[dict]:
    """面板里**可用**的 judge 列表（凭据齐全的）"""
    out = []
    for entry in (policy("judges", []) or []):
        if not isinstance(entry, dict):
            continue
        j = resolve(entry)
        if j:
            out.append(j)
    return out
