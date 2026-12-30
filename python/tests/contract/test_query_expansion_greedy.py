"""查询扩展「贪心选择」的回归用例（P1）

背景（真 bug）：曾把**未过滤**的 `candidate_embs` 传给 `_greedy_select`，却用其返回下标
去索引**已过滤**的 `kept_candidates` —— 余弦过滤只要丢掉任一候选就会"静默选错检索词"；
下标越界时 `IndexError` 被外层 `except Exception` 吞掉、**整条 LLM 扩展回退 jieba**。

本文件锁定契约：**`_greedy_select` 返回的下标必须落在"传给它的那个向量列表"上**，
调用方只能用同一个列表去索引。纯函数、不依赖 LLM / Docker。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.agent.nodes.query_expansion import _greedy_select  # noqa: E402


def _vec(x: float, y: float) -> list[float]:
    """二维向量即可表达"相近/相远"，避免依赖 embedding 服务"""
    return [x, y]


def test_indices_stay_inside_input_space():
    """返回下标必须落在传入的 candidate_embs 范围内，且不重复"""
    original = _vec(1.0, 0.0)
    cands = [_vec(1.0, 0.0), _vec(0.9, 0.1), _vec(0.0, 1.0)]

    idx = _greedy_select(original, cands, k=2)

    assert len(idx) == 2
    assert len(set(idx)) == 2
    assert all(0 <= i < len(cands) for i in idx)


def test_filtered_pool_is_addressable_without_misalignment():
    """P1 回归：过滤后只用 kept_embs 参与贪心 → 返回下标必落在 kept_candidates 内。

    旧写法（`_greedy_select(original, candidate_embs, k=min(TOP_K, len(candidates)))`）
    在过滤掉候选后，下标空间（全量）与索引空间（已过滤）不一致，会取到错误的检索词。
    """
    original = _vec(1.0, 0.0)
    candidates = [f"c{i}" for i in range(4)]
    all_embs = [_vec(1.0, 0.0), _vec(0.0, 1.0), _vec(0.95, 0.05), _vec(0.0, -1.0)]

    # 模拟 query_expansion.py:156-159 的余弦下限过滤（只保留与原 query 相近的）
    kept = [(c, e) for c, e in zip(candidates, all_embs) if e[0] >= 0.4]
    kept_candidates = [c for c, _ in kept]
    kept_embs = [e for _, e in kept]
    assert len(kept_candidates) < len(candidates), "本用例需要真的发生过滤，否则测不到错位"

    # 修复后的写法：向量空间与索引空间都是「已过滤」
    selected_idx = _greedy_select(original, kept_embs, k=min(3, len(kept_candidates)))
    selected_queries = [kept_candidates[i] for i in selected_idx]

    assert set(selected_queries) <= set(kept_candidates)


def test_empty_pool_is_safe():
    """全部候选被过滤时 k=0：应返回空列表，且不抛 IndexError"""
    assert _greedy_select(_vec(1.0, 0.0), [], k=0) == []
