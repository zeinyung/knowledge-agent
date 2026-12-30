"""L2 规则版分类器（决策：⑤ 基线实现）

词表来自 conf/query_type_rules.yaml（改词不发版）。优先级由 yaml 的
priority 字段决定（v2=operation_first：动作执行词先判，制度追问词后判——
错例显示主题词不能区分制度/操作，动作词与追问词才能）。
"""
from pathlib import Path

import yaml

from app.entities.query_type import QueryType

_RULES_PATH = Path(__file__).resolve().parent.parent.parent / "conf" / "query_type_rules.yaml"


def _load_rules() -> dict:
    with open(_RULES_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)["query_type_rules"]


def classify_by_rules(query: str) -> QueryType:
    """纯规则分类：按 yaml priority 判定 → fact 兜底。永不抛异常。"""
    rules = _load_rules()
    hints = rules["hints"]
    if rules.get("priority") == "operation_first":
        if any(h in query for h in hints["operation"]):
            return QueryType.OPERATION
        if any(h in query for h in hints["policy"]):
            return QueryType.POLICY
        return QueryType.FACT
    # 兼容旧版 policy_first
    if any(h in query for h in hints["policy"]):
        return QueryType.POLICY
    if any(h in query for h in hints["operation"]):
        return QueryType.OPERATION
    return QueryType.FACT
