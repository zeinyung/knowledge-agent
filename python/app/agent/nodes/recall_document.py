"""
文档召回节点

负责根据关键词从文档向量库和全文索引中召回候选文档切块。
和 recall_column 的区别：同时检索 Qdrant（语义相似）和 ES（关键词匹配），
两路结果按 chunk.id 去重合并（RRF）。

多轮双级回退（决策文档 §5）：
- 改写发生（rewrite_applied）且召回为空，或改写版向量 top-1 相似度 < 0.5
  → 判定"改写召回低质"，自动用 original_query 原文重召（原文永不丢弃）。

Trace：记录关键词数、候选规模、是否触发原文回退。这是判断「召回规模是否正常/
改写回退是否被触发」的依据，也用于排查"命中正例但同文档前提未召回"这类覆盖问题。
"""

from langgraph.runtime import Runtime
from app.agent.context import DataAgentContext
from app.agent.nodes.query_type import classify_query_type
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.trace import make_event
from app.entities.document_chunk import DocumentChunk
from app.services.document_visibility import build_document_filter, DocumentVisibilityFilter
from app.services.rrf_weight import resolve_rrf_weight

EMBEDDING_WEIGHT = 0.5   # 默认（静态）权重；③ 动态权重按问句类型覆盖
RRF_K = 60
RERANK_CANDIDATE_K = 20
# 改写版召回低分阈值（决策文档 §5 双级回退②）
LOW_SCORE_THRESHOLD = 0.5
# ③ RRF 动态权重开关：冒烟证伪（trap 无改善）后回退为 False=静态 0.5/0.5
DYNAMIC_RRF_WEIGHT_ENABLED = False


async def _rrf_recall(
    keywords: list[str],
    embedding_client,
    qdrant_repo,
    es_repo,
    visibility_filter: DocumentVisibilityFilter,
    embedding_weight: float = EMBEDDING_WEIGHT,
) -> list[DocumentChunk]:
    """复刻 RRF：逐 keyword 双路（Qdrant 向量 + ES BM25）累计，按 chunk.id 去重，返回降序列表。
    embedding_weight：语义路权重（③ 动态权重按问句类型传入；默认 0.5 静态）"""
    chunk_map: dict[str, DocumentChunk] = {}
    rrf_scores: dict[str, float] = {}
    for keyword in keywords:
        embedding = await embedding_client.aembed_query(keyword)
        qdrant_chunks = await qdrant_repo.search(embedding, visibility_filter=visibility_filter)
        es_chunks = await es_repo.search(keyword, visibility_filter=visibility_filter)
        for rank, chunk in enumerate(qdrant_chunks):
            if chunk.id not in chunk_map:
                chunk_map[chunk.id] = chunk
            rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + embedding_weight / (RRF_K + rank + 1)
        for rank, chunk in enumerate(es_chunks):
            if chunk.id not in chunk_map:
                chunk_map[chunk.id] = chunk
            rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + (1 - embedding_weight) / (RRF_K + rank + 1)
    sorted_ids = sorted(rrf_scores, key=rrf_scores.get, reverse=True)
    return [chunk_map[chunk_id] for chunk_id in sorted_ids]


async def recall_document(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """召回和用户问题语义相关的文档切块（含多轮双级回退）"""

    writer = runtime.stream_writer
    step = "召回文档片段"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        keywords = state["keywords"]
        user_workspace_id = state["user_workspace_id"]
        user_role = state.get("user_role")   # 口径 B：按角色决定可见性（consumer 仅公开 / department_member 本部门+公开 / admin 全量）
        document_qdrant_repository = runtime.context["document_qdrant_repository"]
        document_es_repository = runtime.context["document_es_repository"]
        embedding_client = runtime.context["embedding_client"]

        # 可见性过滤（单一事实源 document_visibility）：检索阶段直接下推，权限不进候选集
        visibility_filter = build_document_filter(user_role, user_workspace_id)

        # ③ RRF 动态权重：按问句类型（policy/operation/fact）调整语义路权重
        # 失败安全：分类异常回退 FACT → w=0.5（等于静态，无害）；开关关闭同样退化为 0.5
        embed_w = EMBEDDING_WEIGHT
        if DYNAMIC_RRF_WEIGHT_ENABLED:
            try:
                query_type = await classify_query_type(state["query"], mode="auto")
                embed_w = resolve_rrf_weight(query_type)
                logger.info(f"RRF 动态权重：{state['query'][:24]} -> {query_type.value} w={embed_w}")
            except Exception as e:  # noqa: BLE001  分类失败不阻断，退化为静态权重
                logger.warning(f"RRF 动态权重分类失败，退化为静态 0.5：{e}")

        # 问题 1（S3）：开关打开时走"需求级召回" —— 每个需求**独立检索**，产出 demand_candidates。
        # 约定：键 "__global__" 是全局关键词兜底路（只参与竞争、不占保底），
        # 用于需求拆分不完美时仍能捞回相关片段。
        from app.conf.retrieval_policy import policy   # 局部导入，保持本次改动集中
        demand_candidates: dict[str, list[str]] = {}
        if policy("demand_retrieval.enabled", False) and (state.get("sub_questions") or []):
            top_m = int(policy("demand_retrieval.recall_top_m", 10))
            chunk_by_id: dict[str, DocumentChunk] = {}
            pool: list[DocumentChunk] = []
            for sq in state["sub_questions"]:
                hits = await _rrf_recall(
                    [str(sq.get("text") or state["query"])],
                    embedding_client, document_qdrant_repository,
                    document_es_repository, visibility_filter, embedding_weight=embed_w,
                )
                demand_candidates[str(sq.get("id"))] = [c.id for c in hits[:top_m]]
                for c in hits[:top_m]:
                    if c.id not in chunk_by_id:
                        chunk_by_id[c.id] = c
                        pool.append(c)
            global_hits = await _rrf_recall(
                keywords, embedding_client, document_qdrant_repository,
                document_es_repository, visibility_filter, embedding_weight=embed_w,
            )
            demand_candidates["__global__"] = [c.id for c in global_hits[:RERANK_CANDIDATE_K]]
            for c in global_hits[:RERANK_CANDIDATE_K]:
                if c.id not in chunk_by_id:
                    chunk_by_id[c.id] = c
                    pool.append(c)
            retrieved_chunks = pool
            logger.info(f"需求级召回：{len(demand_candidates) - 1} 个需求 + 全局兜底路，"
                        f"合并池 {len(pool)} 条（各需求 {top_m} 条上限）")
        else:
            retrieved_chunks = await _rrf_recall(
                keywords, embedding_client, document_qdrant_repository, document_es_repository,
                visibility_filter, embedding_weight=embed_w,
            )
        candidates_after_rrf = len(retrieved_chunks)
        if not demand_candidates:
            # 全局路径才做 20 条截断；需求级路径需保留合并池（保底要能"标记"而非"被截断"）
            retrieved_chunks = retrieved_chunks[:RERANK_CANDIDATE_K]

        # ---- 多轮双级回退（决策文档 §5）----
        rewrite_applied = state.get("rewrite_applied", False)
        fallback_applied = False
        fallback_reason = None
        if rewrite_applied:
            original_query = state.get("original_query") or ""
            query_now = state.get("query", "")
            fallback_needed = not retrieved_chunks  # ① 空召回
            if fallback_needed:
                fallback_reason = "empty"
            if not fallback_needed and original_query and original_query != query_now:
                # ② top-1 低分：改写版 query 向量单路探测（score_threshold=0 拿全量最高分）
                try:
                    probe_emb = await embedding_client.aembed_query(query_now)
                    probe = await document_qdrant_repository.search(
                        #score_threshold=0.0 不做分数过滤，只limit=1 取分数top1
                        probe_emb, visibility_filter=visibility_filter, score_threshold=0.0, limit=1
                    )
                    if probe and probe[0].score < LOW_SCORE_THRESHOLD:
                        fallback_needed = True
                        fallback_reason = f"low_top1({round(float(probe[0].score), 3)})"
                except Exception as e:  # noqa: BLE001  探测失败不阻断（保持改写版结果）
                    logger.warning(f"改写低分探测失败：{e}")
            if fallback_needed and original_query and original_query != query_now:
                original_chunks = await _rrf_recall(
                    [original_query], embedding_client, document_qdrant_repository,
                    document_es_repository, visibility_filter, embedding_weight=embed_w,
                )
                if original_chunks:
                    retrieved_chunks = original_chunks[:RERANK_CANDIDATE_K]
                    fallback_applied = True
                    logger.info(f"改写召回低质（空或 top1<{LOW_SCORE_THRESHOLD}），已回退原文召回 {len(retrieved_chunks)} 条")

        # 改写回退用的是"原文整体重召"，与需求级候选不是同一口径 → 放弃需求级候选，避免混用
        if fallback_applied and demand_candidates:
            logger.info("改写回退已触发，放弃需求级候选（避免两种口径混用）")
            demand_candidates = {}

        logger.info(f"RRF 融合后召回 {len(retrieved_chunks)} 个文档片段")

        writer({"type": "progress", "step": step, "status": "success"})
        return {
            "retrieved_document_chunks": retrieved_chunks,
            # 问题 1（S3）：需求级候选 {需求id: [chunk_id...]}（保序 = 该需求内局部排名）。
            # ★必须写回 state★ —— 否则下游 rerank 拿不到它、只能退回全局路径（实测踩过这个坑）。
            "demand_candidates": demand_candidates,
            "trace": [make_event(
                "recall",
                keywords=len(keywords),
                after_rrf=candidates_after_rrf,       # RRF 后候选规模（截断前）
                candidates=len(retrieved_chunks),     # 进入重排的候选数
                rewrite_applied=bool(rewrite_applied),
                fallback_applied=fallback_applied,    # 是否走了"改写低质 → 原文重召"
                fallback_reason=fallback_reason,
                demand_mode=bool(demand_candidates),  # 是否走了需求级召回
                demand_sizes={d: len(v) for d, v in demand_candidates.items()},
            )],
        }

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
