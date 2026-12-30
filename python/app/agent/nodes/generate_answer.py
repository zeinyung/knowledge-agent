"""
答案生成节点（问题 9：把"拒答单向激励"改为"双侧约束 + 三态输出"）

改动要点：
1. **prompt 外置**：system 文案从代码硬编码搬到 `prompts/generate_answer.prompt`，可迭代不发版；
   并从"只罚幻觉"改为**双向硬约束**（既禁止编造，也禁止有依据却拒答）。
2. **证据注入**（S2）：`conf/answer_policy.yaml` 的 `assess_evidence.enable_derivation` 打开后，
   把上游 `assess_evidence` 产出的【可推导结论】【资料未覆盖】注入提示词 ——
   这是让"材料齐了却答不出"转好的关键（`V3-322`）。
3. **三态判定**（S3）：`tri_state.enabled` 打开后，给答案打 `complete / partial / refuse` 标签。
4. **引用可追溯性只是"标记"，不改判形态**：`citation_missing` 表示"有推导链、但答案里的引用
   未被正则识别"。**不能**用它覆盖 `answer_state` —— 实测 V3-217 答案 854 字、引用规范
   （「依据片段1 第6.1条」），若按引用格式改判，会把"该答的答了"标成 `refuse`（误降级）。
   形态描述与质量属性必须分开。
5. 行为可控：开关关闭时，本节点行为与改造前**完全一致**（灰度/回滚用配置，不改代码）。

Trace：原有字段保留，新增 `answer_state / evidence_used / derivable_count / missing_declared /
has_citation / citation_missing`。

注：判定"是否拒答"的**口径**与评测保持一致（见 tests/eval/judgement.py 的 is_refuse），
此处只做轻量判定用于打标签，不替代评测口径。
"""

from langchain_core.prompts import ChatPromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.conf.answer_policy import policy
from app.conf.retrieval_policy import policy as retrieval_policy
from app.conf.source_policy import emit_style, injection_include, injection_style
from app.conf.source_policy import policy as source_policy
from app.core.log import logger
from app.core.trace import make_event
from app.prompt.prompt_loader import load_prompt
from app.services.citation import has_citation, verify_citations
from app.services.refusal import is_refuse_lead_strict
from app.services.provenance import (STYLE_RANK_ONLY, has_source_header,
                                     render_context_block, source_dict, trace_ref)

# 拒答口径：**单一事实源在生产侧** app/services/refusal.py（P2）。
# 改造前这里手抄了 7 条短语，与评测的 16 条不一致 → 「完全无法回答」开头的长答案
# 评测判 refuse、生产判 partial，两种口径无法互校。

# 引用识别：**实现已收敛到 app/services/citation.py（单一事实源）**。
# 改造前这里硬编码了一份正则，而 conf/answer_policy.yaml 里又有一份（且缺"第6.1条"）
# —— 两套口径不一致。现在只有配置一处（含三种写法），下面的 _has_citation 只是薄封装。

# 答案里"声明了缺失"的迹象词（用于判定 partial 是否**声明**到位）
_MISSING_DECLARED_HINTS = ("未能回答", "未覆盖", "没有覆盖", "缺少", "未提及", "建议查询", "建议向", "无相关规定")


def _build_evidence_section(evidence: dict) -> str:
    """把证据评估结果拼成提示词片段（S2）：明确告诉模型"哪些必须答、哪些必须声明缺" """
    if not evidence:
        return ""
    parts = []
    derivable = evidence.get("derivable") or []
    missing = evidence.get("missing") or []
    coverage = evidence.get("coverage") or {}
    if derivable:
        parts.append("[可推导的结论（必须纳入回答，并写出依据）]\n" + "\n".join(f"- {d}" for d in derivable))
    if missing:
        parts.append("[资料未覆盖的部分（必须在回答里明确声明，不要静默省略）]\n" + "\n".join(f"- {m}" for m in missing))
    if coverage:
        parts.append("[子问题覆盖情况]\n" + "\n".join(f"- {k}：{'有依据' if v else '无依据'}" for k, v in coverage.items()))
    return "\n\n".join(parts) + "\n\n" if parts else ""


def _has_citation(text: str) -> bool:
    """答案里是否出现可识别的条款/片段引用（用于 `citation_missing` 质量标记）"""
    return has_citation(text)


def _resolve_answer_state(answer: str, evidence: dict) -> tuple[str, bool]:
    """三态判定，返回 (answer_state, missing_declared)。

    - 开头即拒答结论 → refuse
    - 证据评估提示有未覆盖部分，或答案里主动声明了缺失 → partial
    - 否则 → complete
    """
    text = (answer or "").strip()
    if not text:
        return "refuse", False
    if is_refuse_lead_strict(text):   # P2：生产侧**窄**口径（只认完整拒答句）
        return "refuse", False
    declared = any(k in text for k in _MISSING_DECLARED_HINTS)
    # P7：只在"确实做了评估"时采信 missing —— 快路径（上下文过短）用 skipped/reason 表达"未评估"，
    # 不能与"证据缺失"混为一谈（否则 partial 会被污染）。
    skipped = bool(evidence.get("skipped")) or str(evidence.get("reason") or "").startswith("skip:")
    missing = [] if skipped else [m for m in (evidence.get("missing") or []) if str(m).strip()]
    if missing or declared:
        return "partial", declared
    return "complete", False


async def generate_answer(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """基于召回的文档 chunks 生成回答（双侧约束 + 三态输出）"""

    writer = runtime.stream_writer
    step = "生成答案"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]
        chunks = state["retrieved_document_chunks"]

        if not chunks:
            no_result_msg = "抱歉，没有找到与您问题相关的文档。"
            writer({"type": "progress", "step": step, "status": "success"})
            writer({"type": "result", "data": {"answer": no_result_msg, "sources": []}})
            return {
                "answer": no_result_msg,
                "answer_sources": [],
                "answer_state": "refuse",
                "trace": [make_event("generate", context_chunks=0, answer_len=len(no_result_msg),
                                     answer_state="refuse", note="无上下文（空 chunks 兜底话术）")],
            }

        # ① 拼接上下文（来源由 app/services/provenance.py 统一渲染 = 单一事实源）
        #    灰度：injection.enabled=false 时 style=rank_only → 输出与改造前**逐字一致**
        # P11：常量的单一事实源在 conf/retrieval_policy.yaml（避免配置注释用硬编码值推导）
        MAX_CONTEXT_TOKENS = int(retrieval_policy("context.max_tokens", 3000))
        src_style = injection_style()
        src_include = injection_include()
        src_max_header = int(source_policy("injection.max_header_chars", 60))
        src_on_missing = str(source_policy("injection.on_missing", "skip"))
        context_parts = []
        used_chunks = []
        sourced = 0
        total_tokens = 0
        for i, chunk in enumerate(chunks):
            part = render_context_block(chunk, i + 1, style=src_style, include=src_include,
                                        max_header_chars=src_max_header, on_missing=src_on_missing)
            part_tokens = llm.get_num_tokens(part)
            if i > 0 and total_tokens + part_tokens > MAX_CONTEXT_TOKENS:
                break
            context_parts.append(part)
            used_chunks.append(chunk)
            if src_style != STYLE_RANK_ONLY and has_source_header(part, chunk):
                sourced += 1
            total_tokens += part_tokens
        context = "\n\n".join(context_parts)
        logger.info(f"上下文截断：用了 {len(context_parts)} 个片段，共 {total_tokens} tokens")

        # 长期记忆注入：recall_memory 写入 user_facts / user_interactions
        user_facts = state.get("user_facts", [])
        user_interactions = state.get("user_interactions", [])
        memory_parts = []
        if user_facts:
            memory_parts.append("[用户画像]\n" + "\n".join(f"- {f}" for f in user_facts))
        if user_interactions:
            memory_parts.append("[近期交互]\n" + "\n".join(f"- {s}" for s in user_interactions))
        memory_section = "\n\n".join(memory_parts) + "\n\n" if memory_parts else ""

        # 问题 9（S2）：证据评估结果注入（默认关闭，行为与改造前一致）
        evidence = state.get("evidence") or {}
        enable_derivation = bool(policy("assess_evidence.enable_derivation", False))
        evidence_section = _build_evidence_section(evidence) if enable_derivation else ""

        # ② 组装提示词：system 外置到 prompts/generate_answer.prompt（双侧约束 + 三态要求）
        prompt = ChatPromptTemplate.from_messages([
            ("system", load_prompt("generate_answer")),
            ("user", "用户问题：{question}\n\n{memory_section}{evidence_section}参考资料：\n{context}\n\n请回答："),
        ])

        # ③ 调 LLM
        chain = prompt | llm
        response = await chain.ainvoke({
            "question": query,
            "memory_section": memory_section,
            "evidence_section": evidence_section,
            "context": context,
        })

        answer = response.content

        # ④ 问题 9（S3）：三态判定 + 引用可追溯性标记（默认关闭）
        #complete / partial / refuse
        answer_state: str | None = None
        #答案里有没有主动声明缺什么
        missing_declared = False
        #反映“引用格式对不对”
        citation_missing = False
        tri_state_on = bool(policy("tri_state.enabled", False))
        if tri_state_on:
            answer_state, missing_declared = _resolve_answer_state(answer, evidence)
            # 引用可追溯性 —— **只记质量标记，不改判 answer_state**（见模块 docstring 第 4 点）。
            # 用途：统计"有推导链但引用未被识别"的比例，供人工抽检这类推导。
            citation_missing = bool(
                answer_state != "refuse"
                and (evidence.get("derivable") or [])
                and bool(policy("tri_state.require_citation", True))
                and not _has_citation(answer)
            )
            if citation_missing:
                logger.warning("推导链引用未被识别（citation_missing）——只记标记，不改判 answer_state")

        # ⑤ 问题 5（第 4 层）：引用闭环 —— 把答案里的引用映射回**本次上下文**
        #    只写 trace、只记标记，**不改 answer_state**（与 citation_missing 同原则）；
        #    能抓到"引用了上下文里不存在的文档"（悬空引用 = 幻觉引用红线）
        citation_report = verify_citations(answer, used_chunks)

        # 对外 sources：形态由 emit.style 单独控制（它是**对外契约**，默认 rank_only 不变）
        emit = emit_style()
        emit_excerpt = int(source_policy("emit.excerpt_chars", 100))
        sources = [source_dict(chunk, style=emit, excerpt=emit_excerpt) for chunk in used_chunks]

        writer({"type": "progress", "step": step, "status": "success"})
        logger.info(f"答案生成成功，长度：{len(answer)}，state={answer_state}")
        writer({"type": "result", "data": {"answer": answer, "sources": sources}})
        return {
            "answer": answer,
            "answer_sources": sources,
            "answer_state": answer_state or "",
            "trace": [make_event(
                "generate",
                context_chunks=len(used_chunks),          # 实际进入提示词的片段数
                candidates=len(chunks),                   # 重排后交给生成的候选数
                context_tokens=total_tokens,              # 是否逼近 3000 上限
                truncated=len(used_chunks) < len(chunks), # 是否发生截断
                answer_len=len(answer),
                sources=[trace_ref(c, style=emit) for c in used_chunks],
                # ---- 问题 9 新增 ----
                answer_state=answer_state,                       # complete / partial / refuse / None(未启用)
                evidence_used=bool(evidence_section),            # 是否注入了证据评估
                derivable_count=len(evidence.get("derivable") or []),
                missing_count=len(evidence.get("missing") or []),
                missing_declared=missing_declared,               # partial 是否声明到位
                has_citation=_has_citation(answer),              # 引用是否可识别
                citation_missing=citation_missing,               # 有推导链但引用未被识别（质量标记）
                # ---- 问题 5（来源注入）----
                citations=citation_report.as_dict(),  # 引用闭环：总数/可溯源/悬空/无锚点 + 两比率
                source_style=src_style,           # rank_only(未启用) / doc_chapter / full
                sourced_chunks=sourced,           # 实际带来源头的片段数（验收用）
                emit_style=emit,                  # 对外 sources 的形态
            )],
        }

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
