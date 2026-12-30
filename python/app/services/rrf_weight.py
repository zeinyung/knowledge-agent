"""RRF 动态权重解析（决策：③ RRF 动态权重，两阶段验证）

按 query 类型给出 RRF 融合的向量路权重 w（语义路 w / 关键词路 1-w）。
失败安全：enable=False 或未知类型 → 0.5（等于现状，天然可回滚）。

阶段1：粗档位冒烟（本文件当前 WEIGHT_MAP）；阶段3：判据定稿后在 dev 集搜参精调。
"""
from app.entities.query_type import QueryType

# 阶段1粗档位（冒烟验证方向）；阶段3判据定稿后可精调
WEIGHT_MAP = {
    QueryType.POLICY: 0.7,      # 制度问句：信语义路，压 BM25 词面干扰
    QueryType.OPERATION: 0.3,   # 操作问句：信 BM25 精确术语
    QueryType.FACT: 0.5,        # 默认
}


def resolve_rrf_weight(query_type: QueryType, enable: bool = True) -> float:
    """返回向量路权重 w（0~1）。enable=False 或未知类型 → 0.5（等于现状）"""
    if not enable:
        return 0.5
    return WEIGHT_MAP.get(query_type, 0.5)
