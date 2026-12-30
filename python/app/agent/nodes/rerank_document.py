"""
文档重排节点

对召回节点产出的候选文档片段，调用本地 Rerank 服务（Cross-Encoder 交叉编码器）
按 (query, chunk) 的语义相关度重新排序，并截断保留 Top-K，
实现 RAG 标准链路"宽召回 + 精排"中的精排环节。

问题 1（S3）：当 `conf/retrieval_policy.yaml` 的 `demand_retrieval.enabled` 打开、
且上游产出了需求级候选（`state.demand_candidates`）时，改走**按需求分配**路径：

    最终集合 = 保底（每需求列内前 k 条） ∪ 剩余名额（按**统一尺子**全局竞争）

**统一尺子** = 用**父 query** 对合并池统一 rerank —— 可比性来自"同一个 query"，
不是"同一个池"（各子需求各自的 rerank 分不能跨需求比，那是"数学班 95 分 vs 语文班 88 分"）。
保底则相反：在每个需求**自己的列内**排序，**不需要**跨需求可比。

Trace：原路径记录候选数、分数明细与"文档扎堆"（distinct_docs）；
需求级路径额外记录 `per_demand`（每需求最终覆盖几条）、保底/竞争划分、是否保底超额截断、
多样性丢弃数 —— 这些是验收"每需求都有配额"的直接证据。
"""

from langgraph.runtime import Runtime
from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.conf.retrieval_policy import policy
from app.core.log import logger
from app.core.trace import make_event
from app.services.budget_allocator import allocate
from app.services.provenance import render_rerank_text

# 精排后保留给答案生成的片段数量（全局路径；需求级路径由 budget_total 控制）
RERANK_TOP_K = 5
# 相对阈值：rerank 分数低于 top-1 的该比例视为明显尾部噪声（分数跨 query 不可比，用相对不用绝对）
#LOW_SCORE_RATIO = 0.3
# 下限保护：过滤后至少保留的片段数（防"正确仅 2 个却过滤到只剩 1 个"伤 Recall）
#MIN_KEEP = 3

# trace 里最多记录多少条候选的分数（避免超长）
_TRACE_TOP_N = 10


def _score_trace(chunks, scores_sorted) -> list[dict]:
    """把 rerank 分数整理成可读的 trace 记录（文档名 + chunk 序号 + 分数）"""
    out = []
    for item in scores_sorted[:_TRACE_TOP_N]:
        idx = item.get("index")
        if not isinstance(idx, int) or idx < 0 or idx >= len(chunks):
            continue
        c = chunks[idx]
        out.append({
            "doc": c.document_name,
            "chunk_index": c.chunk_index,
            "score": round(float(item.get("score", 0.0)), 4),
        })
    return out


def _chunk_text(chunk) -> str:
    """Rerank 服务的输入文本 —— 由 `app/services/provenance.py` **统一渲染**。

    与生成侧上下文、对外 sources、trace 同源（问题 5「来源注入」的单一事实源）；
    输出与改造前逐字一致（契约测试 `tests/contract/test_provenance.py` 守住）。
    """
    return render_rerank_text(chunk)


def _dedup(seq) -> list[str]:
    out: list[str] = []
    seen: set = set()
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


async def _rerank_by_demand(state, runtime, chunks, demand_candidates) -> dict:
    """需求级路径：统一 rerank（父 query 打分）+ 预算分配（保底 ∪ 竞争）"""

    writer = runtime.stream_writer
    step = "文档重排"
    query = state["query"]
    rerank_client_manager = runtime.context["rerank_client_manager"]

    # check_permission 已剔除越权片段 → 只保留仍存活的候选（越权片段不得占用任何名额）
    chunk_by_id = {c.id: c for c in chunks}
    valid = set(chunk_by_id)
    cands = {d: [i for i in ids if i in valid] for d, ids in demand_candidates.items()}
    cands = {d: ids for d, ids in cands.items() if ids}

    if not cands:
        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_document_chunks": [],
                "trace": [make_event("rerank", mode="demand_allocation", candidates=0, kept=0,
                                     note="需求级候选全部被权限过滤")]}

    merged_ids = _dedup([i for ids in cands.values() for i in ids])

    # 统一尺子：对合并池用**父 query** 打分（同一个 query → 分数才可比）
    unified: dict[str, float] = {}
    try:
        scores = await rerank_client_manager.arerank(
            query, [_chunk_text(chunk_by_id[i]) for i in merged_ids])
        unified = {
            merged_ids[item["index"]]: float(item["score"])
            for item in scores
            if isinstance(item.get("index"), int) and 0 <= item["index"] < len(merged_ids)
        }
    except Exception as e:  # noqa: BLE001
        # 重排是增强环节：失败时按"候选顺序 + 保底优先"分配（不阻断主链路）
        logger.warning(f"需求级重排失败，退化为按候选顺序分配（保底优先）：{e}")

    budget_total = int(policy("demand_retrieval.budget_total", 5))
    budget_total_max = policy("demand_retrieval.budget_total_max", None)
    floor_k = int(policy("demand_retrieval.floor_k", 2))
    diversity = str(policy("diversity.strategy", "none"))
    per_doc_max = int(policy("diversity.per_doc_max", 2))

    # 补丁 3：token 预算前移 —— 让"选出来的 = 真能进 prompt 的"
    # （局部导入 llm，保持本次改动集中；token 计算与 generate_answer 用同一个分词口径）
    token_of = None
    token_budget = None
    if bool(policy("demand_retrieval.enforce_token_budget", True)):
        from app.agent.llm import llm
        token_of = {i: llm.get_num_tokens(chunk_by_id[i].content) for i in merged_ids}
        token_budget = int(policy("context.max_tokens", 3000))

    result = allocate(
        cands, unified, budget_total, floor_k,
        doc_of={i: str(chunk_by_id[i].document_id) for i in merged_ids},
        diversity=diversity, per_doc_max=per_doc_max,
        budget_total_max=(int(budget_total_max) if budget_total_max is not None else None),
        token_of=token_of, token_budget=token_budget,
    )
    final_chunks = [chunk_by_id[i] for i in result.final_ids]

    # 补丁 2：保底失效**分级告警** —— "承诺每需求保底"却没兑现时，说清原因
    # （这类问题契约测试测不到：它用的是假检索器，覆盖不了权限过滤/截断/多样性配额的真实干扰）
    for v in result.floor_violations:
        did = v["demand_id"]
        avail = len(cands.get(did) or [])
        if result.floor_plan == "degraded":
            logger.debug(f"保底降级（预算不足，已知行为）：{v}")
        elif result.diversity_dropped > 0:
            logger.warning(f"保底可能被多样性配额挤压（实现薄弱点，配额不应作用于保底）：{v}")
        elif avail < v["expected"]:
            logger.info(f"保底受候选不足限制（权限过滤或召回为空）：{v}")
        else:
            logger.error(f"保底失效且无解释，疑似 bug：{v}")

    top_trace = sorted(merged_ids, key=lambda i: unified.get(i, float("-inf")), reverse=True)[:_TRACE_TOP_N]
    score_trace = [{"doc": chunk_by_id[i].document_name, "chunk_index": chunk_by_id[i].chunk_index,
                    "score": round(float(unified.get(i, 0.0)), 4)} for i in top_trace]
    distinct_docs = len({c.document_id for c in final_chunks})
    logger.info(f"需求级分配：{len(cands)} 路 → 合并 {len(merged_ids)} 条 → 最终 {len(final_chunks)} 条"
                f"（plan={result.floor_plan} 保底 {len(result.floor_ids)} / 竞争 {len(result.contest_ids)}"
                f" 上限 {result.budget_cap}"
                f"{'，保底超额截断' if result.truncated else ''}"
                f"{f'，token {result.token_used}/{result.token_budget}' if result.token_budget else ''}"
                f"{'（超预算）' if result.token_over_budget else ''}）")
    writer({"type": "progress", "step": step, "status": "success"})
    return {
        "retrieved_document_chunks": final_chunks,
        "trace": [make_event(
            "rerank",
            mode="demand_allocation",               # 与全局路径区分，便于对比两种口径
            candidates=len(merged_ids),
            kept=len(final_chunks),
            distinct_docs=distinct_docs,            # 1 = 全来自同一文档（文档扎堆）
            floor_k=floor_k,
            budget_total=budget_total,
            unify_by=policy("demand_retrieval.unify_by", "parent_query"),
            per_demand=result.per_demand,           # 每个需求最终覆盖几条（核心验收字段）
            floor_count=len(result.floor_ids),
            contest_count=len(result.contest_ids),
            truncated=result.truncated,             # 保底超额 → 按统一分数截断
            diversity=result.diversity_degraded or diversity,
            diversity_dropped=result.diversity_dropped,
            demand_sizes={d: len(ids) for d, ids in cands.items()},
            scores=score_trace,
            # ---- 补丁 1：保底三档（显式化，取代"隐性截断"）----
            floor_plan=result.floor_plan,           # full / expanded / degraded
            floor_per_demand=result.floor_per_demand,
            budget_cap=result.budget_cap,           # 本次生效上限（expanded 时 > budget_total）
            demand_count=result.demand_count,
            # ---- 补丁 2：保底未兑现清单（供质量门/离线聚合）----
            floor_violations=result.floor_violations,
            # ---- 补丁 3：token 预算（前移到选择阶段）----
            token_used=result.token_used,
            token_budget=result.token_budget,
            token_over_budget=result.token_over_budget,
            token_skipped=result.token_skipped,
        )],
    }


async def rerank_document(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """用 Rerank 模型精排候选 chunk，截断 Top-K 后交给答案生成"""

    writer = runtime.stream_writer
    step = "文档重排"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]
        chunks = state["retrieved_document_chunks"]

        # 权限过滤后可能为空：直接透传，交给 generate_answer 输出兜底话术
        if not chunks:
            writer({"type": "progress", "step": step, "status": "success"})
            return {
                "retrieved_document_chunks": chunks,
                "trace": [make_event("rerank", candidates=0, kept=0, note="召回为空（可能被权限过滤）")],
            }

        # 问题 1（S3）：需求级路径（开关关闭 / 无需求候选时自动走下面的全局路径）
        demand_candidates = state.get("demand_candidates") or {}
        if policy("demand_retrieval.enabled", False) and demand_candidates:
            return await _rerank_by_demand(state, runtime, chunks, demand_candidates)

        rerank_client_manager = runtime.context["rerank_client_manager"]

        # 第 1 步：把每个候选片段的正文交给 Rerank 服务，和 query 配对打分
        texts = [_chunk_text(chunk) for chunk in chunks]
        scores = await rerank_client_manager.arerank(query, texts)

        # 第 2 步：按分数降序重排（不依赖 TEI 的返回顺序，防御性显式排序）
        scores_sorted = sorted(scores, key=lambda item: item["score"], reverse=True)
        reranked_chunks = [chunks[item["index"]] for item in scores_sorted]

        # 第 3 步：Top-K 上限
        top_chunks = reranked_chunks[:RERANK_TOP_K]

        distinct_docs = len({c.document_id for c in top_chunks})
        logger.info(f"Rerank 后保留 {len(top_chunks)} 个片段")
        writer({"type": "progress", "step": step, "status": "success"})
        return {
            "retrieved_document_chunks": top_chunks,
            "trace": [make_event(
                "rerank",
                candidates=len(chunks),
                kept=len(top_chunks),
                distinct_docs=distinct_docs,        # 1 = top-K 全来自同一文档（文档扎堆）
                scores=_score_trace(chunks, scores_sorted),
            )],
        }

    except Exception as e:
        # Rerank 是增强节点：失败时回退 RRF 原始顺序的 Top-K，保证主链路不断
        logger.warning(f"文档重排失败，回退 RRF 顺序：{e}")
        chunks = state["retrieved_document_chunks"]
        writer({"type": "progress", "step": step, "status": "success"})
        return {
            "retrieved_document_chunks": chunks[:RERANK_TOP_K],
            "trace": [make_event("rerank", error=f"{type(e).__name__}: {e}", fallback="rrf_order")],
        }
