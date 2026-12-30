"""需求分解节点（问题 1 · S1）

把（已改写的）用户问题拆成**原子信息需求**，作为全链路**唯一**的"需求"事实源：

- **问题 1（本方案）**：用需求分配检索配额（每需求保底 k 条 + 剩余名额全局按统一尺子竞争）
- **问题 9（已落地）**：用需求逐项判 `coverage` / `missing`（`partial` 的"缺什么"声明）

三层拆解（**规则先行 → LLM 补元数据 → 护栏校验**），任一步失败都降级而不是中断：

1. **规则切分**：按问号 / 分号 / 顿号 / 逗号 / 并列连词切出候选片段。
   - 切出 ≤ 1 段 → **直接返回单需求，不调 LLM**（单需求无需拆解，省一次调用）
2. **LLM 归一化 + 补元数据**：把规则片段作为提示交给 LLM，由它合并语义重复项、
   归一成简短名词短语、补 `need_type / entities / expected_output`。
3. **护栏**：数量上限 + 非空校验 + **扩张信号**（拆出的项数 > 问句标记数 → 可能把
   文档结构当成了需求结构，实测 `V3-140`「你们都收集我啥信息啊」被拆成 3 项）。
   扩张**只记 trace、不自动删除** —— 自动判据不可靠（"收集信息的目的"确实含原句字符），
   强行删除会误伤，所以留给人工核查。

S1 阶段（`retrieval_policy.decompose.mode = shadow`）：
`sub_questions` 正常写入 state 与 trace，但**检索链路不消费它** → 检索行为与改造前完全一致。
"""

import re
from typing import Any

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.conf.retrieval_policy import policy
from app.core.log import logger
from app.core.trace import make_event
from app.prompt.prompt_loader import load_prompt

# 规则切分：标点或并列连词
_SPLIT_PATTERN = re.compile(r"[？?；;，,、]|以及|还有|另外|同时|并且|而且|和")
# 问句标记（用于估算"应该拆几项"）
_QUESTION_MARKS = re.compile(r"[？?]")
_CONJ_MARKS = re.compile(r"以及|还有|另外|同时|并且|而且|和")
_MIN_PART_LEN = 3          # 过短的切分片段视为噪声
_VALID_NEED_TYPES = {"rule", "process", "fact", "list", "compare"}


def _rule_split(query: str) -> list[str]:
    """按标点/连词切分问句；去空白、去噪声短片段、去重（保序）"""
    parts = [p.strip() for p in _SPLIT_PATTERN.split(query or "")]
    out: list[str] = []
    for p in parts:
        if len(p) < _MIN_PART_LEN or p in out:
            continue
        out.append(p)
    return out


def _expected_n(query: str) -> int:
    """按问句标记估算"应该拆几项"：问句数 + 并列连词数（至少 1）

    用途：检测**扩张**——拆出的项数明显多于问句标记数时，模型可能把文档结构
    当成了需求结构（`V3-140` 实测：0 个问号却拆出 3 项）。
    """
    n = len(_QUESTION_MARKS.findall(query or "")) + len(_CONJ_MARKS.findall(query or ""))
    return max(1, n)


def _single(query: str) -> dict:
    """单需求（不调 LLM 时使用）"""
    return {
        "id": "d1",
        "text": (query or "").strip()[:30] or "用户问题",
        "need_type": "fact",
        "entities": [],
        "expected_output": "回答用户问题",
        "source": "single",
    }


def _normalize(raw: Any, max_n: int) -> list[dict]:
    """规范化 LLM 输出：形状不对就返回空列表（由调用方降级到规则切分）"""
    if not isinstance(raw, dict):
        return []
    items = raw.get("sub_questions")
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for it in items[:max_n]:
        if not isinstance(it, dict):
            continue
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        need_type = str(it.get("need_type") or "fact").strip()
        entities = it.get("entities")
        out.append({
            "id": f"d{len(out) + 1}",
            "text": text[:40],
            "need_type": need_type if need_type in _VALID_NEED_TYPES else "fact",
            "entities": [str(e) for e in entities] if isinstance(entities, list) else [],
            "expected_output": str(it.get("expected_output") or "")[:80],
            "source": "llm",
        })
    return out


async def decompose(state: DataAgentState, runtime: Runtime[DataAgentContext]) -> dict:
    """把用户问题拆成原子需求，写入 `state.sub_questions`（S1：只产出、不被检索消费）"""

    writer = runtime.stream_writer
    step = "需求分解"
    writer({"type": "progress", "step": step, "status": "running"})

    query = state.get("query") or ""
    mode = policy("decompose.mode", "shadow")

    if not query.strip() or not policy("decompose.enabled", True):
        subs = [_single(query)]
        writer({"type": "progress", "step": step, "status": "skipped"})
        return {"sub_questions": subs,
                "trace": [make_event("decompose", mode=mode, status="disabled_or_empty", n=len(subs))]}

    max_n = int(policy("decompose.max_sub_questions", 4))
    use_rules_first = bool(policy("decompose.use_rules_first", True))
    rule_parts = _rule_split(query) if use_rules_first else []
    source = "single"
    guard = None
    subs: list[dict] = []

    if len(rule_parts) <= 1:
        # ① 单段 → 不调 LLM
        subs = [_single(query)]
    else:
        # ② 多段 → LLM 归一化 + 补元数据
        try:
            prompt = PromptTemplate(
                template=load_prompt("decompose"),
                input_variables=["query", "rule_hint"],
            )
            chain = prompt | llm | JsonOutputParser()
            raw = await chain.ainvoke({"query": query, "rule_hint": " / ".join(rule_parts)})
            subs = _normalize(raw, max_n)
            source = "llm"
        except Exception as e:  # noqa: BLE001  分解失败不阻断主链路
            logger.warning(f"需求分解失败，回退规则切分：{e}")
            subs = []

        if not subs:
            # ③ 降级：直接用规则片段构造需求（保证"多需求"这一层结构不丢）
            subs = [{
                "id": f"d{i + 1}",
                "text": p[:40],
                "need_type": "fact",
                "entities": [],
                "expected_output": "",
                "source": "rules",
            } for i, p in enumerate(rule_parts[:max_n])]
            source = "rules"
            guard = "llm_failed_fallback_rules"

    # ④ 护栏：数量上限
    if len(subs) > max_n:
        subs = subs[:max_n]
        guard = guard or "truncated_by_max"

    expected = _expected_n(query)
    expansion_suspect = len(subs) > expected   # 扩张信号（只记录，不自动删除）

    logger.info(f"需求分解：{len(subs)} 项（source={source}，预期 {expected} 项）"
                f"{'（疑似扩张，需人工核查）' if expansion_suspect else ''}")
    writer({"type": "progress", "step": step, "status": "success"})
    return {
        "sub_questions": subs,
        "trace": [make_event(
            "decompose",
            mode=mode,                                    # shadow / enforce
            n=len(subs),
            expected_n=expected,
            expansion_suspect=expansion_suspect,          # 拆出项数 > 问句标记数
            source=source,                                # single / llm / rules
            guard=guard,
            subs=[s["text"] for s in subs],
            rule_parts=rule_parts,
        )],
    }
