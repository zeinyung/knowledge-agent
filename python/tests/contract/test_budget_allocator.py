"""预算分配器契约测试（问题 1 · S3）

守住 5 条**不变式** + 4 个**边界**——这些是"每需求都有配额"这一承诺的可执行保证。
纯函数，无网络/LLM 依赖，应当秒级跑完。

运行（项目根）：
    .venv/Scripts/python.exe -m pytest tests/contract/test_budget_allocator.py -q
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.budget_allocator import allocate  # noqa: E402

BUDGET, FLOOR = 5, 2


def _cands():
    """两个需求，各自的候选按局部排名（d1 里有结算类；d2 里有发票类）"""
    return {
        "d1": ["A", "C", "G", "X"],     # 结算条件
        "d2": ["B", "D", "G", "Y"],     # 发票申请
    }


def _scores():
    """统一尺子（父 query 打的分）：A/B/G 高，X/Y 低，C/D 中"""
    return {"A": 0.90, "B": 0.87, "G": 0.85, "C": 0.72, "D": 0.65, "X": 0.30, "Y": 0.25}


# ---------------- 不变式 ----------------

class TestInvariants:
    def test_budget_not_exceeded(self):
        r = allocate(_cands(), _scores(), BUDGET, FLOOR)
        assert r.used <= BUDGET

    def test_final_subset_of_merged_pool(self):
        cands = _cands()
        merged = {c for ids in cands.values() for c in ids}
        r = allocate(cands, _scores(), BUDGET, FLOOR)
        assert set(r.final_ids) <= merged

    def test_no_duplicate_chunk(self):
        r = allocate(_cands(), _scores(), BUDGET, FLOOR)
        assert len(r.final_ids) == len(set(r.final_ids))

    def test_floor_and_contest_disjoint_and_complete(self):
        r = allocate(_cands(), _scores(), BUDGET, FLOOR)
        assert set(r.floor_ids) & set(r.contest_ids) == set()
        assert set(r.floor_ids) | set(r.contest_ids) == set(r.final_ids)

    def test_every_demand_reaches_floor(self):
        """核心承诺：每个需求至少拿到 min(floor_k, 自己的候选数) 条"""
        cands = _cands()
        r = allocate(cands, _scores(), BUDGET, FLOOR)
        for did, ids in cands.items():
            assert r.per_demand[did] >= min(FLOOR, len(ids)), f"{did} 未达到保底"


# ---------------- 边界 ----------------

class TestEdges:
    def test_floor_is_mark_not_truncate(self):
        """保底"标记"而非"截断"：G 各需求都排第 3，但统一分数高 → 应被竞争捞回

        （若召回阶段就只保留 top-k，G 根本不在池里，这个断言会失败）
        """
        r = allocate(_cands(), _scores(), BUDGET, FLOOR)
        assert "G" in r.final_ids, "G 应被竞争名额捞回"
        assert "G" in r.contest_ids, "G 只能来自竞争（它在两个需求里都排第 3）"

    def test_cross_demand_overlap_saves_budget(self):
        """跨需求重叠：同一片段被两个需求同时保底 → 去重后占用更少，剩余名额更多"""
        cands = {"d1": ["A", "C"], "d2": ["A", "D"]}     # A 被两个需求保底
        scores = {"A": 0.9, "C": 0.8, "D": 0.7, "E": 0.6}
        r = allocate({**cands, "d1": ["A", "C", "E"]}, scores, 4, 2)
        assert r.floor_ids.count("A") == 1               # 只占 1 个名额
        assert r.used == 4                               # 省下的名额给了竞争

    def test_floor_overflow_truncates_by_unified_score(self):
        """保底超额（k×需求数 > 预算）→ 按统一分数截断，且标记 truncated"""
        cands = {"d1": ["A", "C"], "d2": ["B", "D"], "d3": ["E", "F"]}   # 3×2=6 > 4
        scores = {"A": 0.9, "C": 0.8, "B": 0.7, "D": 0.6, "E": 0.5, "F": 0.4}
        r = allocate(cands, scores, 4, 2)
        assert r.truncated is True
        assert r.used == 4
        assert r.final_ids == ["A", "C", "B", "D"]       # 按统一分数保留前 4
        assert r.contest_ids == []

    def test_missing_score_goes_last_but_keeps_stability(self):
        """缺统一分数的候选排在最后（不影响保底），且顺序稳定"""
        cands = {"d1": ["A", "C"], "d2": ["B", "D"]}
        scores = {"A": 0.9}
        r = allocate(cands, scores, 5, 2)
        assert set(r.floor_ids) == {"A", "C", "B", "D"}
        assert r.contest_ids == []

    def test_per_doc_quota_does_not_squeeze_floor(self):
        """文档配额**只作用于竞争名额，不挤压保底**（修掉旧实现的薄弱点）

        旧行为：配额对最终集合整体生效 → 多个保底片段同属一份文档时，第 3 条保底会被丢弃
        —— 等价于"多样性打破了每需求保底"的承诺。现改为：保底无条件保留。
        """
        cands = {"d1": ["S1", "S2", "S3"], "d2": ["F1", "S4"]}
        scores = {"S1": 0.95, "S2": 0.94, "S3": 0.93, "S4": 0.92, "F1": 0.50}
        doc_of = {"S1": "结算.md", "S2": "结算.md", "S3": "结算.md",
                  "S4": "结算.md", "F1": "发票.md"}
        r = allocate(cands, scores, 5, 2, doc_of=doc_of, diversity="per_doc_quota", per_doc_max=2)
        # 保底 4 条（d1 → S1,S2；d2 → F1,S4）必须**全部保留**，即使"结算.md"占 3 条 > 配额 2
        assert set(r.floor_ids) == {"S1", "S2", "F1", "S4"}, f"保底被挤压：{r.floor_ids}"
        assert r.diversity_dropped >= 1, "竞争侧应被配额挤掉（S3 属结算.md 且配额已满）"

    def test_mmr_degrades_to_quota_with_notice(self):
        """mmr 缺片段向量 → 退化为 per_doc_quota，并如实上报（不假装支持）"""
        r = allocate(_cands(), _scores(), BUDGET, FLOOR, doc_of={"A": "x", "B": "y"},
                     diversity="mmr", per_doc_max=1)
        assert r.diversity_degraded is not None

    def test_empty_or_zero_budget_is_safe(self):
        assert allocate({}, {}, 0, 2).final_ids == []
        assert allocate({"d1": ["A"]}, {"A": 1.0}, 0, 2).final_ids == []
        assert allocate({"d1": []}, {}, 5, 2).final_ids == []


# ---------------- 补丁 1：保底三档（显式化） ----------------

class TestFloorPlan:
    """`floor_k × N` 与 `budget_total` 冲突时的三档处理（不再隐性截断）"""

    def test_full_when_budget_enough(self):
        """N=2 → 2×2=4 ≤ 5 → full，不抬高上限（绝大多数 query 属此档）"""
        r = allocate(_cands(), _scores(), 5, 2, budget_total_max=8)
        assert r.floor_plan == "full"
        assert r.floor_per_demand == 2
        assert r.budget_cap == 5
        assert r.truncated is False
        assert r.demand_count == 2

    def test_expanded_raises_cap_when_max_allows(self):
        """N=3 → 需要 6 ≤ 8 → **抬高上限**（比降级好：保住保底承诺）"""
        cands = {"d1": ["A"], "d2": ["B"], "d3": ["C"]}
        scores = {"A": 0.9, "B": 0.8, "C": 0.7}
        r = allocate(cands, scores, 5, 2, budget_total_max=8)
        assert r.floor_plan == "expanded"
        assert r.floor_per_demand == 2          # 保底不降级
        assert r.budget_cap == 7                # 6 + 1（给竞争留位）
        assert len(r.floor_ids) == 3            # 每需求各 1 条（候选只有 1 条）
        assert r.truncated is False

    def test_degraded_when_max_insufficient(self):
        """N=5 → 需要 10 > 8 → 封顶 + 降级为均分（承诺降到能兑现的水平，且显式标注）"""
        cands = {f"d{i}": [f"c{i}", f"c{i}b"] for i in range(5)}
        scores = {f"c{i}": 0.9 - i * 0.05 for i in range(5)}
        scores.update({f"c{i}b": 0.85 - i * 0.05 for i in range(5)})
        r = allocate(cands, scores, 5, 2, budget_total_max=8)
        assert r.floor_plan == "degraded"
        assert r.budget_cap == 8
        assert r.floor_per_demand == 1          # 8 // 5 = 1（均分）
        assert len(r.final_ids) <= 8

    def test_no_max_keeps_legacy_behaviour(self):
        """不给 budget_total_max → 保持旧行为（超额时截断、plan=full、truncated=True）"""
        cands = {"d1": ["A", "C"], "d2": ["B", "D"], "d3": ["E", "F"]}
        scores = {"A": 0.9, "C": 0.8, "B": 0.7, "D": 0.6, "E": 0.5, "F": 0.4}
        r = allocate(cands, scores, 4, 2)
        assert r.floor_plan == "full"
        assert r.truncated is True


# ---------------- 补丁 2：保底失效检测 ----------------

class TestFloorViolations:
    def test_violation_reported_when_candidate_lost(self):
        """有候选却没进最终集合 → 记入 floor_violations（供调用方按原因分级告警）"""
        cands = {"d1": ["A", "C"], "d2": ["B", "D"], "d3": ["E", "F"]}
        scores = {"A": 0.9, "C": 0.8, "B": 0.7, "D": 0.6, "E": 0.5, "F": 0.4}
        r = allocate(cands, scores, 4, 2)        # 旧路径：截断到 4 → d3 的两条消失
        ids = {v["demand_id"] for v in r.floor_violations}
        assert "d3" in ids, f"d3 应被报告为保底失效，实际 {r.floor_violations}"
        for v in r.floor_violations:
            assert v["demand_size"] > 0 and v["covered"] < v["expected"]

    def test_no_violation_when_all_fulfilled(self):
        r = allocate(_cands(), _scores(), 5, 2)
        assert r.floor_violations == []

    def test_empty_candidate_is_not_violation(self):
        """召回为空（候选 0 条）属数据问题，不算保底失效"""
        cands = {"d1": ["A", "B"], "d2": []}
        r = allocate(cands, {"A": 0.9, "B": 0.8}, 5, 2)
        assert all(v["demand_id"] != "d2" for v in r.floor_violations)


# ---------------- 补丁 3：token 预算前移 ----------------

class TestTokenBudget:
    def test_contest_stops_at_token_budget(self):
        """竞争名额受 token 约束：超预算即停（不再"选了却进不去"）"""
        cands = {"d1": ["A", "B"], "d2": ["C", "D"]}
        scores = {"A": 0.9, "B": 0.8, "C": 0.7, "D": 0.6}
        token_of = {"A": 100, "B": 100, "C": 100, "D": 100}
        # floor_k=1 → 保底 A,C（200 token）；竞争池 [B, D]，预算 350 → B 可进、D 被 token 挡住
        r = allocate(cands, scores, 5, 1, token_of=token_of, token_budget=350)
        assert r.token_used <= 350
        assert r.token_skipped >= 1
        assert r.token_budget == 350

    def test_floor_has_priority_over_token(self):
        """保底承诺优先于 token 预算：保底片段一定进（即使超预算，并如实标记）"""
        cands = {"d1": ["A", "B"], "d2": ["C", "D"]}
        scores = {"A": 0.9, "B": 0.8, "C": 0.7, "D": 0.6}
        token_of = {"A": 300, "B": 300, "C": 300, "D": 300}
        r = allocate(cands, scores, 5, 2, token_of=token_of, token_budget=500)
        assert set(r.floor_ids) == {"A", "B", "C", "D"}    # 保底 4 条全进
        assert r.token_over_budget is True                  # 且如实标记超预算

    def test_first_contest_picked_when_over_budget(self):
        """兜底：一条竞争片段都没选到时允许首条（借 FastGPT 的 max(1, …) 思路）"""
        cands = {"d1": ["A", "A2"], "d2": ["B"], "d3": ["C"]}
        scores = {"A": 0.9, "B": 0.8, "C": 0.7, "A2": 0.6}
        token_of = {"A": 10, "A2": 10, "B": 10, "C": 10}
        # floor_k=1 → 保底 A,B,C（30 token，已超 25）；竞争池 [A2] → 走兜底分支仍允许 1 条
        r = allocate(cands, scores, 5, 1, token_of=token_of, token_budget=25)
        assert "A2" in r.contest_ids, f"兜底未生效：{r.contest_ids}"
        assert r.token_over_budget is True

    def test_token_disabled_by_default(self):
        """不传 token_of → 不启用 token 约束（行为与旧版一致）"""
        r = allocate(_cands(), _scores(), 5, 2)
        assert r.token_budget is None
        assert r.token_used == 0
        assert r.token_skipped == 0
