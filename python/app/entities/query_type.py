"""L2 问句类型枚举（决策：⑤ query 意图预判）

独立成实体层，供 services（规则版）与 nodes（统一入口）共同引用，避免循环 import。
"""
from enum import Enum


class QueryType(str, Enum):
    POLICY = "policy"        # 制度问句：问规定/条件/时限/能不能
    OPERATION = "operation"  # 操作问句：问步骤/找谁/在哪/入口
    FACT = "fact"            # 兜底：陈述/闲聊/无法归类
