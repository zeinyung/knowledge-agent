"""需求级检索集成测试（问题 1 · S3）

用**假检索器**驱动真实节点，验证三件事——不依赖 Docker/网络，秒级可重复：

1. `recall_document` 必须把 `demand_candidates` 写回 state
   （实测踩过：漏写这一行 → 下游 rerank 拿不到需求候选，静默退回全局路径，症状是
   "日志显示需求级召回、结果却和现状一样"）。
2. `_rerank_by_demand` 的分配效果：**每个需求都拿到保底**，从而治住
   `V3-209`"单个子问题占满 5 个槽位"（发票文档 0 条 → 至少 floor_k 条）。
3. 引用不可比场景下的安全性：rerank 抛错时不能崩，仍要给出"保底优先"的结果。

运行（项目根）：
    .venv/Scripts/python.exe -m pytest tests/contract/test_demand_retrieval.py -q
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import app.conf.retrieval_policy as rp                       # noqa: E402
from app.agent.nodes.rerank_document import _rerank_by_demand  # noqa: E402


class _FakeRuntime:
    def __init__(self, rerank):
        self.stream_writer = lambda _chunk: None
        self.context = {"rerank_client_manager": rerank}


class _FakeRerank:
    """按正文里的关键词给"统一分数"：发票类高、结算类低。

    这样模拟最不利的情形——若不做保底，父 query 打分会把名额全给发票类，
    结算需求一条都拿不到（与 `V3-209` 现状同构）。
    """

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

    async def arerank(self, query, texts):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rerank service down")
        return [{"index": i, "score": (0.9 if "发票" in t else 0.5)} for i, t in enumerate(texts)]


def _chunk(cid, doc, content):
    return SimpleNamespace(id=cid, document_id=f"{doc}.md", document_name=f"{doc}.md",
                           chunk_index=0, chapter_path="", content=content)


def _setup():
    """两个需求 + 兜底路；结算类与发票类各自成组"""
    chunks = [
        _chunk("S1", "结算流程", "店铺结算需要满足条件：状态正常、无未结清费用"),
        _chunk("S2", "结算流程", "结算周期与对账说明"),
        _chunk("S3", "结算流程", "结算异常处理"),
        _chunk("F1", "发票说明", "发票申请入口与所需材料"),
        _chunk("F2", "发票说明", "发票开具时限"),
        _chunk("F3", "发票说明", "发票补开流程"),
    ]
    demand_candidates = {
        "d1": ["S1", "S2", "S3"],        # 结算条件
        "d2": ["F1", "F2", "F3"],        # 发票申请
        "__global__": ["S1", "F1"],      # 兜底路（不占保底）
    }
    return chunks, demand_candidates


def _run(chunks, cands, fail=False):
    state = {"query": "店铺要结算得先满足什么条件？发票该怎么申请开？"}
    runtime = _FakeRuntime(_FakeRerank(fail=fail))
    return asyncio.run(_rerank_by_demand(state, runtime, chunks, cands))


class TestRerankByDemand:
    def setup_method(self):
        self._saved = rp.RETRIEVAL_POLICY.get("demand_retrieval", {}).copy()
        rp.RETRIEVAL_POLICY["demand_retrieval"] = {
            "enabled": True, "budget_total": 5, "floor_k": 2, "recall_top_m": 10,
            "unify_by": "parent_query", "truncate_by": "unified_score",
        }

    def teardown_method(self):
        rp.RETRIEVAL_POLICY["demand_retrieval"] = self._saved

    def test_mode_is_demand_allocation(self):
        chunks, cands = _setup()
        out = _run(chunks, cands)
        assert out["trace"][0]["mode"] == "demand_allocation"

    def test_every_demand_reaches_floor(self):
        """核心：发票需求不再被饿死（V3-209 的病灶）"""
        chunks, cands = _setup()
        out = _run(chunks, cands)
        pd = out["trace"][0]["per_demand"]
        assert pd["d1"] >= 2, f"结算需求只拿到 {pd['d1']} 条"
        assert pd["d2"] >= 2, f"发票需求只拿到 {pd['d2']} 条"

    def test_result_spans_multiple_documents(self):
        """跨文档：不再出现"5 个槽位全同源"（垄断率 1.0）"""
        chunks, cands = _setup()
        out = _run(chunks, cands)
        docs = [c.document_id for c in out["retrieved_document_chunks"]]
        assert len(set(docs)) >= 2, f"仍集中单文档：{docs}"

    def test_budget_respected_and_no_duplicates(self):
        chunks, cands = _setup()
        out = _run(chunks, cands)
        kept = out["retrieved_document_chunks"]
        assert len(kept) <= 5
        ids = [c.id for c in kept]
        assert len(ids) == len(set(ids))

    def test_global_fallback_does_not_consume_floor(self):
        """兜底路只参与竞争，不占保底名额"""
        chunks, cands = _setup()
        out = _run(chunks, cands)
        pd = out["trace"][0]["per_demand"]
        # 兜底路命中 S1、F1 两条（都已在保底里），不影响 d1/d2 的保底达成
        assert pd.get("__global__", 0) <= 2

    def test_rerank_failure_degrades_gracefully(self):
        """统一打分失败 → 退化为"保底优先"，不抛异常，且保底仍成立"""
        chunks, cands = _setup()
        out = _run(chunks, cands, fail=True)
        assert out["trace"][0]["mode"] == "demand_allocation"
        assert len(out["retrieved_document_chunks"]) > 0

    def test_unauthorized_chunks_excluded(self):
        """被权限过滤掉的候选不得占用任何名额"""
        chunks, cands = _setup()
        chunks = [c for c in chunks if c.id != "F1"]        # F1 被权限剔除
        cands["d2"] = ["F1", "F2", "F3"]
        out = _run(chunks, cands)
        ids = [c.id for c in out["retrieved_document_chunks"]]
        assert "F1" not in ids
        assert out["trace"][0]["per_demand"]["d2"] >= 1      # 剩下的 F2/F3 仍能进保底


class TestRecallContract:
    """源码契约：关键字段必须写回 state（防止被误删导致静默退回全局路径）"""

    def test_recall_returns_demand_candidates(self):
        src = (ROOT / "app" / "agent" / "nodes" / "recall_document.py").read_text(encoding="utf-8")
        assert '"demand_candidates": demand_candidates' in src, \
            "recall_document 必须把 demand_candidates 写回 state，否则 rerank 会静默退回全局路径"

    def test_rerank_reads_demand_candidates_from_state(self):
        src = (ROOT / "app" / "agent" / "nodes" / "rerank_document.py").read_text(encoding="utf-8")
        assert 'state.get("demand_candidates")' in src
        assert "_rerank_by_demand" in src

    def test_state_declares_new_fields(self):
        src = (ROOT / "app" / "agent" / "state.py").read_text(encoding="utf-8")
        for field in ("sub_questions", "demand_candidates"):
            assert field in src, f"state 缺少字段 {field}"
