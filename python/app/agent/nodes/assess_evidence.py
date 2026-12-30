"""证据评估节点（问题 9 · S1 ；问题 1 · S2 起改为**消费**上游需求）

把"资料够不够回答"从模型的**隐式判断**变成**显式判定**，并**授权可推导**：

    产出 {can_answer, coverage, coverage_items, derivable, missing, reason} → state.evidence + trace

为什么需要它（问题 9 的病灶）：原 prompt 只写"资料不足就说无法回答"，
**没定义"何时算足够"**，模型于是退化成"字面没提到就拒答"——`V3-322` 材料里明明有
2.1–2.6 门槛规则，仍答"无法回答"。本节点把判据显式化，并要求 derivable 写出推导链。

**问题 1 · S2 的改造（本文件）**：原先由本节点"顺手拆子问题"（写在 prompt 规则 4 里），
实测有三个弱点：粒度不稳、键名不可聚合（无法统计"哪类子问题最常缺失"）、会按文档结构
向用户没问的方向扩张（`V3-140`）。现在改为**消费上游 `decompose` 产出 `state.sub_questions`**：

- 有需求列表 → prompt 里给出**编号 + 名称**，coverage 的键**必须使用该编号**（d1/d2/…）
  → 键名可聚合、与检索侧共用同一份需求（单一事实源）；
- 无需求列表（分解关闭/失败/单需求）→ 回退到"自行拆分"的旧行为，保证不劣化。

行为约定（`conf/answer_policy.yaml`）：`assess_evidence.mode: shadow` 时只评估、只写 trace；
上下文为空/过短走保守快路径，不浪费一次 LLM 调用。

Trace：`can_answer / coverage / coverage_items / derivable / missing / mode / demand_source`，
用于①与人工判断比对；②统计"库内题被判不可答"的比例（over_refusal 的输入）。
"""

from typing import Any

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.conf.answer_policy import policy
from app.core.log import logger
from app.core.trace import make_event
from app.prompt.prompt_loader import load_prompt


def _build_demand_block(sub_questions: list) -> str:
    """构造 prompt 里的"需求清单"段落。

    有需求 → 给出编号 + 名称（coverage 的键必须用编号，从而可聚合）；
    无需求 → 要求模型自行拆分（旧行为，保证 decompose 关闭时不劣化）。
    """
    demands = [s for s in (sub_questions or []) if isinstance(s, dict) and str(s.get("text") or "").strip()]
    if not demands:
        return ("## 需要判定的信息需求\n"
                "本次没有预先给定需求清单 —— 请**把用户问题拆成子问题**（只有一个就写一项），"
                "coverage 的键用该子问题的简短名词短语。")
    lines = ["## 需要逐项判定的信息需求（coverage 的键**必须**使用下面的编号）"]
    for s in demands:
        lines.append(f"{s.get('id')}: {s.get('text')}")
    return "\n".join(lines)


def _normalize(raw: Any) -> dict:
    """规范化 LLM 输出：字段类型不对就退回安全默认值（与 LLM 对接不假设严格守约）"""
    if not isinstance(raw, dict):
        return {"can_answer": None, "coverage": {}, "derivable": [], "missing": [],
                "reason": f"输出形状异常:{type(raw).__name__}"}
    coverage = raw.get("coverage")
    if not isinstance(coverage, dict):
        coverage = {}
    derivable = raw.get("derivable")
    if not isinstance(derivable, list):
        derivable = [str(derivable)] if derivable else []
    missing = raw.get("missing")
    if not isinstance(missing, list):
        missing = [str(missing)] if missing else []
    can_answer = raw.get("can_answer")
    if isinstance(can_answer, str):
        can_answer = can_answer.strip().lower() in ("true", "yes", "1")
    return {
        "can_answer": can_answer if isinstance(can_answer, bool) else None,
        "coverage": {str(k): bool(v) for k, v in coverage.items()},
        "derivable": [str(d) for d in derivable],
        "missing": [str(m) for m in missing],
        "reason": str(raw.get("reason") or ""),
    }


def _resolve_coverage(evidence: dict, sub_questions: list) -> dict:
    """把 coverage 的键从"需求编号"翻译回"需求名称"，并补一份结构化明细。

    输出两个字段：
    - `coverage`        : {需求名称: true/false} —— 便于人工阅读与既有消费方（missing 生成）使用
    - `coverage_items`  : [{id, text, supported}] —— **结构化**，供"子问题覆盖率"等指标聚合
    若模型没按编号返回（用了文本或自定义键），原样保留，不强行改名。
    """
    subs = [s for s in (sub_questions or []) if isinstance(s, dict) and str(s.get("id") or "").strip()]
    raw_cov = evidence.get("coverage") or {}
    if not subs:
        evidence["coverage_items"] = [
            {"id": f"d{i + 1}", "text": str(k), "supported": bool(v)} for i, (k, v) in enumerate(raw_cov.items())
        ]
        return evidence

    id_to_text = {str(s.get("id")): str(s.get("text") or "") for s in subs}
    resolved: dict[str, bool] = {}
    items: list[dict] = []
    for s in subs:                                   # 以需求清单为准，保证"每项都有判定"
        sid = str(s.get("id"))
        text = str(s.get("text") or "")
        if sid in raw_cov:
            supported = bool(raw_cov[sid])
        else:
            # 模型可能改用名称做键；都取不到则视为未判定（None 语义用 False 表达，并记在 reason 侧）
            name_hit = next((k for k in raw_cov if text and (text in k or k in text)), None)
            supported = bool(raw_cov[name_hit]) if name_hit else False
        resolved[text or sid] = supported
        items.append({"id": sid, "text": text, "supported": supported})
    # 模型额外给出的、不在需求清单里的键（理论上不该有）也保留，便于发现"扩张"
    for k, v in raw_cov.items():
        if k not in id_to_text and not any(k == it["text"] for it in items):
            resolved[str(k)] = bool(v)
            items.append({"id": "", "text": str(k), "supported": bool(v), "extra": True})
    evidence["coverage"] = resolved
    evidence["coverage_items"] = items
    return evidence


async def assess_evidence(state: DataAgentState, runtime: Runtime[DataAgentContext]) -> dict:
    """评估当前上下文能否回答各需求；结果写入 state.evidence"""

    writer = runtime.stream_writer
    step = "证据评估"
    writer({"type": "progress", "step": step, "status": "running"})

    # 读取 yaml 中的"证据评估"开关；未打开则跳过
    if not policy("assess_evidence.enabled", True):
        writer({"type": "progress", "step": step, "status": "skipped"})
        return {"trace": [make_event("assess_evidence", status="disabled_by_policy")]}

    query = state.get("query", "")
    chunks = state.get("retrieved_document_chunks") or []
    mode = policy("assess_evidence.mode", "shadow")
    # 问题 1（S2）：消费上游需求（单一事实源），不再自己顺手拆
    sub_questions = state.get("sub_questions") or []
    demand_source = "upstream" if sub_questions else "self_split"

    # 快路径①：没有任何召回 → 直接判不可答（与 generate_answer 的空上下文兜底口径一致）
    if not chunks:
        evidence = {"can_answer": False, "coverage": {}, "coverage_items": {}, "derivable": [],
                    "missing": ["无任何召回片段"], "reason": "检索结果为空"}
        writer({"type": "progress", "step": step, "status": "success"})
        return {"evidence": evidence,
                "trace": [make_event("assess_evidence", mode=mode, chunks=0,
                                     demand_source=demand_source, **evidence)]}

    context = "\n\n".join(f"[参考片段{i + 1}]\n{c.content}" for i, c in enumerate(chunks))

    # 快路径②：上下文过短，不值得多花一次调用 → 给保守结论（依据不足），保持旧行为
    min_tokens = int(policy("assess_evidence.skip_if_context_lt", 400))
    if llm.get_num_tokens(context) < min_tokens:
        # P7：`missing` 只表示"用户需求未被证据覆盖"；"未评估"必须用 skipped/reason 表达，
        # 否则下游 _resolve_answer_state 会把"没做评估"误判成"证据缺失" → 污染 partial。
        evidence = {"can_answer": None, "coverage": {}, "coverage_items": [], "derivable": [],
                    "missing": [], "reason": "skip:context_too_short", "skipped": True}
        writer({"type": "progress", "step": step, "status": "success"})
        return {"evidence": evidence,
                "trace": [make_event("assess_evidence", mode=mode, chunks=len(chunks),
                                     demand_source=demand_source,
                                     context_tokens=llm.get_num_tokens(context), **evidence)]}

    try:
        prompt = PromptTemplate(
            template=load_prompt("assess_evidence"),
            input_variables=["query", "context", "demand_block"],
        )
        chain = prompt | llm | JsonOutputParser()
        out = await chain.ainvoke({
            "query": query,
            "context": context,
            "demand_block": _build_demand_block(sub_questions),
        })
        evidence = _resolve_coverage(_normalize(out), sub_questions)
    except Exception as e:  # noqa: BLE001
        # 评估失败不影响主链路：给 None（"未判定"），由下游按保守策略处理
        logger.warning(f"证据评估失败：{e}")
        evidence = {"can_answer": None, "coverage": {}, "coverage_items": [], "derivable": [],
                    "missing": [], "reason": f"评估失败:{type(e).__name__}"}

    logger.info(f"证据评估：can_answer={evidence.get('can_answer')} "
                f"coverage={evidence.get('coverage')} "
                f"derivable={len(evidence.get('derivable') or [])} missing={evidence.get('missing')}")
    writer({"type": "progress", "step": step, "status": "success"})
    return {
        "evidence": evidence,
        "trace": [make_event("assess_evidence", mode=mode, chunks=len(chunks),
                             demand_source=demand_source, **evidence)],
    }
