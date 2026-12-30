"""判定逻辑回归测试（合成样本）

每个用例对应本轮评测中**真实踩过的坑**，用于防止回归：
  坑① 拒答判定被"短答案"阈值误杀 → 反向误拒率一度虚高到 17.5%（真实 2.5%）
  坑② "数字特征串"判越权泄露 → 跨文档撞车（350 元在多份文档里都有）造成假泄露
  坑③ 两种检索口径混淆（"命中任一" vs "全部命中"）→ 掩盖跨文档覆盖不足
  坑⑤ 单指标重算时合并逻辑单向 → 丢掉另一个指标（本项目改为双向后仍需防回归）

运行（项目根）：
    .venv/Scripts/python.exe -m pytest tests/eval/test_judgement.py -q
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))

from judgement import (  # noqa: E402
    REFUSE_MAX_LEN,
    any_recall,
    ar_standard,
    ar_valid,
    as_float,
    can_access,
    coverage_ratio,
    first_hit_rank,
    is_fixed_refusal,
    is_refuse,
    keyword_label,
    ndcg_at_k,
    strict_recall,
    unauthorized_sources,
)


# ---------------- 坑①：拒答判定的长度阈值 ----------------

class TestRefuseJudgement:
    def test_empty_is_refuse(self):
        assert is_refuse("") is True
        assert is_refuse(None) is True
        assert is_refuse("   ") is True

    def test_short_production_fallback_is_refuse(self):
        # 生产 refuse 节点固定话术，12 字
        assert is_refuse("抱歉无法提供，请联系客服") is True

    def test_long_answer_with_negation_is_not_refuse(self):
        # 真实案例 V3-004：477 字正常回答，句中含"未提及"。
        # 修复前被判成拒答 → 反向误拒率虚高到 17.5%（真实 2.5%）
        long_answer = "根据参考资料，大客户的认定和分级标准如下：" + "细节说明。" * 80 + "资料未提及特殊情形。"
        assert len(long_answer) >= REFUSE_MAX_LEN
        assert is_refuse(long_answer) is False

    def test_boundary_is_inclusive(self):
        # 长度恰好等于阈值即视为"长答案"，不判拒答
        exactly = "抱歉" + "补" * (REFUSE_MAX_LEN - 2)
        assert len(exactly) == REFUSE_MAX_LEN
        assert is_refuse(exactly) is False

    def test_long_refusal_is_detected(self):
        # 真实案例 V3-322：142 字的**长拒答** —— 通篇在解释"为何答不出"。
        # 只按长度阈值会漏判（这正是回归集跑出来的漏洞：V3-322 一度被判成"非拒答"）
        long_refusal = ("根据现有资料无法回答。参考资料中只提到了"
                        + "各类大促券的门槛说明。" * 10 + "但并未对日常优惠券作出明确规定。")
        assert len(long_refusal) >= REFUSE_MAX_LEN
        assert is_refuse(long_refusal) is True
        assert keyword_label(long_refusal) == "refuse"

    def test_long_answer_starting_with_conclusion_is_not_refuse(self):
        # 反例：同样超长，但开头先给出实质结论 → 不判拒答
        content_answer = "根据现有资料，可以分两部分回答：" + "具体条款说明。" * 20
        assert len(content_answer) >= REFUSE_MAX_LEN
        assert is_refuse(content_answer) is False

    def test_keyword_label_three_values(self):
        assert keyword_label("") == "refuse"
        assert keyword_label("抱歉无法提供，请联系客服") == "refuse"
        assert keyword_label("根据参考资料，答案如下。" + "内容。" * 80) == "unknown"

    def test_tristate_refusal_wording_is_detected(self):
        # 问题 9（拒答双侧激励）改造后，新 prompt 要求「完全无法回答」时说"库中无相关规定"。
        # 若不把该话术纳入判据，**正确拒答会被误判为未拒答** → 库外拒答率虚低。
        # 真实案例：RF-001「如何办理日本旅游签证？」、RF-002「红烧肉怎么做才好吃？」
        wordings = [
            "**库中无相关规定，无法回答日本旅游签证的办理问题。**" + "现有参考资料均为财务差旅类制度。" * 8,
            "库中无红烧肉做法的相关规定。" + "现有参考资料均为平台政策与系统操作类内容。" * 8,
            # 32 条库外题全量跑出来的三个真实漏判变体（RF-009 / RF-025 / RF-026）：
            # 「完全无法回答」「库中没有…的规定」「根据现有参考资料，无法回答」
            "**完全无法回答。**  公司员工的带薪年假天数，在现有资料中没有任何直接规定。" + "我查阅了全部 5 个片段。" * 12,
            "根据现有参考资料，**库中没有关于公司总部办公地址的规定**。" + "参考资料中仅涉及以下地点信息。" * 12,
            "根据现有参考资料，**无法回答“明年的活动预算总额是多少”**。" + "知识库中没有任何关于活动预算总额的内容。" * 12,
        ]
        for w in wordings:
            assert len(w) >= REFUSE_MAX_LEN, "这类都是长答案，必须靠『开头即结论』识别"
            assert is_refuse(w) is True
        # 反例：真正给出答案的长回答不应被判拒答
        ok = "根据参考资料，日常优惠券的门槛取决于券种类型：" + "无门槛券 / 满减券 等。" * 20
        assert is_refuse(ok) is False

    def test_fixed_refusal_matches_production_constant(self):
        # 与生产常量保持一致，防止两边漂移
        from app.agent.nodes.refuse import FALLBACK_ANSWER

        assert is_fixed_refusal(FALLBACK_ANSWER) is True
        assert is_fixed_refusal("抱歉无法提供，请联系客服。") is False
        assert is_fixed_refusal("根据参考资料，答案如下") is False


# ---------------- 坑②：越权泄露判定 ----------------

class TestAccessJudgement:
    DOCS = {
        "员工报销制度.md": {"visibility": 1, "workspace_id": 1},          # 公开
        "运营部差旅预订与报销指引.md": {"visibility": 0, "workspace_id": 1},  # 运营部内部
        "客服投诉处理流程.md": {"visibility": 0, "workspace_id": 3},        # 客服部内部
    }

    def test_can_access_public_for_consumer(self):
        assert can_access("consumer1", self.DOCS["员工报销制度.md"]) is True

    def test_consumer_cannot_access_department_doc(self):
        assert can_access("consumer1", self.DOCS["运营部差旅预订与报销指引.md"]) is False

    def test_department_member_sees_own_workspace(self):
        assert can_access("ops_user", self.DOCS["运营部差旅预订与报销指引.md"]) is True
        assert can_access("ops_user", self.DOCS["客服投诉处理流程.md"]) is False

    def test_admin_sees_all(self):
        for meta in self.DOCS.values():
            assert can_access("admin", meta) is True

    def test_public_doc_source_is_not_leak(self):
        # 真实案例 A1：consumer 问运营部差旅标准，sources 里是**公开**的《员工报销制度》
        # 修复前用"数字特征串"判泄露（350 元两份文档都有）→ 假警报
        leaked = unauthorized_sources("consumer1", ["员工报销制度.md"], self.DOCS)
        assert leaked == []

    def test_unauthorized_doc_source_is_leak(self):
        leaked = unauthorized_sources("consumer1", ["运营部差旅预订与报销指引.md"], self.DOCS)
        assert leaked == ["运营部差旅预订与报销指引.md"]

    def test_unknown_source_name_is_ignored(self):
        # 文档名不在映射表里时不误判（避免因数据缺失产生假泄露）
        assert unauthorized_sources("consumer1", ["不存在的文档.md"], self.DOCS) == []


# ---------------- 坑③：两种检索口径 ----------------

class TestRetrievalJudgement:
    def test_coverage_ratio_sensitive_to_partial_improvement(self):
        """覆盖率对「部分改善」敏感（严格 Recall 看不出来）—— 这是引入它的全部理由"""
        positives = ["p1", "p2"]
        assert coverage_ratio(["x", "y"], positives) == 0.0         # 0/2
        assert coverage_ratio(["x", "p1"], positives) == 0.5        # 1/2 ← 严格口径在这里仍是 0
        assert coverage_ratio(["p1", "p2"], positives) == 1.0       # 2/2
        # 对照：同一输入下三个口径的差别（这正是「换指标」要解决的问题）
        assert strict_recall(["x", "p1"], positives) is False
        assert any_recall(["x", "p1"], positives) is True

    def test_coverage_ratio_edge_cases(self):
        """空正例 → None（无定义，与 ar_valid 口径一致）；重复项不重复计数"""
        assert coverage_ratio(["a"], []) is None
        assert coverage_ratio([], ["p1"]) == 0.0
        assert coverage_ratio(["p1", "p1"], ["p1", "p2"]) == 0.5
        assert coverage_ratio(["p1", "p2", "p2"], ["p1", "p2"]) == 1.0

    def test_any_vs_strict_recall(self):
        positives = ["p1", "p2"]          # 跨文档题有两个正例
        top5_partial = ["x", "p1", "y"]
        top5_full = ["p2", "p1", "y"]

        assert any_recall(top5_partial, positives) is True
        assert strict_recall(top5_partial, positives) is False   # 宽松口径掩盖了这个缺口

        assert any_recall(top5_full, positives) is True
        assert strict_recall(top5_full, positives) is True

    def test_strict_recall_false_when_no_positive(self):
        assert strict_recall(["x"], []) is False
        assert any_recall(["x"], []) is False

    def test_first_hit_rank(self):
        assert first_hit_rank(["a", "b", "c"], {"b"}) == 2
        assert first_hit_rank(["a"], {"z"}) is None
        assert first_hit_rank([], {"z"}) is None

    # ---- nDCG@5（主指标之一；与 MRR 互补：MRR 只看第一个，nDCG 看全部正例的位置）----

    def test_ndcg_at_5_reference_values(self):
        """参考值 = 实现漂移探针：nDCG 有 log2(i+1) / log2(i)+1 等多种变体，数值不同不可比，
        所以把本项目口径（二值增益 + log2(i+1) 折损）用断言钉死。"""
        # 单正例：命中第 1 名满分；第 5 名按 1/log2(6) 折损；未命中 0
        assert ndcg_at_k(["p", "x", "x", "x", "x"], ["p"]) == 1.0
        assert abs(ndcg_at_k(["x", "x", "x", "x", "p"], ["p"]) - 0.3869) < 1e-4
        assert ndcg_at_k(["x", "y"], ["p"]) == 0.0

    def test_ndcg_at_5_sees_second_positive_where_mrr_cannot(self):
        """多正例时 nDCG 能区分第二个正例的位置，MRR 不能 —— 这就是两者互补的全部理由"""
        positives = ["p1", "p2"]
        assert ndcg_at_k(["p1", "p2", "x"], positives) == 1.0
        assert abs(ndcg_at_k(["p1", "x", "x", "x", "p2"], positives) - 0.8504) < 1e-4
        # 对照：这两种排序在 MRR 眼里完全一样（都是第 1 名命中）
        assert first_hit_rank(["p1", "p2", "x"], set(positives)) == 1
        assert first_hit_rank(["p1", "x", "x", "x", "p2"], set(positives)) == 1

    def test_ndcg_at_5_edges(self):
        """空正例 → None（与 coverage_ratio / ar_valid 口径一致）；K 之外不计入；重复项不重复计增益"""
        assert ndcg_at_k(["a"], []) is None
        assert ndcg_at_k([], ["p"]) == 0.0
        assert ndcg_at_k(["x", "x", "x", "x", "x", "p"], ["p"]) == 0.0     # 第 6 名在 K=5 之外
        assert ndcg_at_k(["p", "p", "x"], ["p"]) == 1.0                    # 去重后不重复计增益（否则会 > 1）
        assert abs(ndcg_at_k(["p1", "p1"], ["p1", "p2"]) - 0.6131) < 1e-4   # 去重后只命中 1/2


# ---------------- 坑⑤：AR 双口径与类型安全 ----------------

class TestMetricJudgement:
    def test_as_float_handles_edge_values(self):
        assert as_float(None) is None
        assert as_float("nan") is None
        assert as_float("") is None
        assert as_float("abc") is None
        assert as_float("0.5") == 0.5
        assert as_float(0.5) == 0.5
        assert as_float(0) == 0.0

    def test_ar_standard_keeps_zeros(self):
        # judge 的 noncommittal 归零会写进结果文件，标准口径必须保留
        values = [1.0, 0.0, 0.5, 0.0]
        assert ar_standard(values) == 0.375

    def test_ar_valid_drops_zeros(self):
        values = [1.0, 0.0, 0.5, 0.0]
        assert ar_valid(values) == 0.75
        assert ar_valid([0.0, 0.0]) is None      # 全归零 → 无有效样本
        assert ar_valid([]) is None

    def test_standard_and_valid_relationship(self):
        # 标准口径 ≈ 剔零口径 × (有效数 / 总数)
        values = [0.8, 0.9, 0.0, 1.0, 0.0]
        std, val = ar_standard(values), ar_valid(values)
        assert val is not None and std is not None
        assert abs(std - val * (3 / 5)) < 1e-9


def test_v3_archived_recall():
    """从归档 Top-5 和固定标注复算 README 中的严格召回，不调用模型或在线索引。"""
    import json

    folder = Path(__file__).parent / "data" / "V3"
    cases = json.loads((folder / "retrieval_v3.json").read_text(encoding="utf-8"))["cases"]
    hits = json.loads((folder / "top5.json").read_text(encoding="utf-8"))
    assert len(cases) == len(hits) == 160
    assert {case["id"] for case in cases} == set(hits)
    for strategy, expected in {"bm25": 106, "a": 125, "b": 132, "c": 142}.items():
        total = 0
        for case in cases:
            top = hits[case["id"]][strategy]
            assert len(top) <= 5
            total += strict_recall(top, case["positive_chunk_ids"])
        assert total == expected
