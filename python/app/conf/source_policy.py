"""来源策略配置加载器（conf/source_policy.yaml）

与 `app/conf/answer_policy.py` / `retrieval_policy.py` 同构：点分路径读取 + 内置默认值兜底。
读取失败时**回退内置默认值**（默认值 = 改造前行为），保证主链路不因配置缺失而中断。

用法：
    from app.conf.source_policy import policy
    policy("injection.enabled", False)
    policy("injection.style", "doc_chapter")
"""

from pathlib import Path
from typing import Any

import yaml

from app.core.log import logger

_POLICY_PATH = Path(__file__).resolve().parent.parent.parent / "conf" / "source_policy.yaml"

# 内置默认值 = **改造前行为**（关闭 + rank_only），确保配置缺失时零行为变化
_DEFAULTS: dict[str, Any] = {
    "version": 0,
    "injection": {
        "enabled": False,
        "style": "rank_only",
        "include": ["document_name", "chapter_path"],
        "max_header_chars": 60,
        "on_missing": "skip",
    },
    "emit": {"style": "rank_only", "excerpt_chars": 100},
}


def _load() -> dict[str, Any]:
    try:
        with open(_POLICY_PATH, encoding="utf-8") as f:
            loaded = (yaml.safe_load(f) or {}).get("source_policy")
        if not isinstance(loaded, dict):
            raise ValueError("source_policy 段缺失或格式不对")
        return loaded
    except Exception as e:  # noqa: BLE001
        logger.warning(f"来源策略配置读取失败（{e}），使用内置默认值（= 改造前行为）")
        return dict(_DEFAULTS)


SOURCE_POLICY: dict[str, Any] = _load()


def policy(path: str, default: Any = None) -> Any:
    """按点分路径读配置，例如 policy("injection.style", "rank_only")"""
    node: Any = SOURCE_POLICY
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def injection_style() -> str:
    """生成 prompt 的来源形态（开关关闭时恒为 rank_only —— 与改造前一致）"""
    if not bool(policy("injection.enabled", False)):
        return "rank_only"
    return str(policy("injection.style", "rank_only"))


def injection_include() -> list:
    v = policy("injection.include", ["document_name", "chapter_path"])
    return list(v) if isinstance(v, (list, tuple)) else []


def emit_style() -> str:
    """对外 sources / Trace 的形态（默认 rank_only = 沿用改造前对外契约）"""
    return str(policy("emit.style", "rank_only"))
