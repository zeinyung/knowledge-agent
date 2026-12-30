"""
查询扩展节点（文档图专用）

1. LLM 把用户问题改写成最多 10 个候选检索词
2. 用贪心 + 余弦相似度从中挑出最多 3 个（既贴题、又彼此不重复）：
3. 和原 query 合并去重后交给 recall_document 逐个检索


"""

import math
import re

import jieba.analyse
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt

# 边际收益公式里「相关性」项的权重，多样性项权重隐式为 1（对齐 FastGPT 的 alpha）
ALPHA = 0.3
# 贪心挑选最终保留的检索词数量上限
TOP_K = 3
# 候选检索词与原 query 的余弦相似度下限：低于该值的候选偏离原题，不进入贪心选择池
MIN_CANDIDATE_RELEVANCE = 0.4


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """两个向量的余弦相似度，越接近 1 越相似"""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _marginal_gain(
    candidate_emb: list[float],
    selected_embs: list[list[float]],
    original_emb: list[float],
    alpha: float = ALPHA,
) -> float:
    """候选的边际收益 = 相关性 + 多样性

    相关性 = alpha * 候选和原问题的余弦（越像原问题越好）
    多样性 = 1 - max(候选和每个已选的余弦)（和已选里最像的那个越像，越该被罚）
    """
    if not selected_embs:
        # 已选为空时没有参照物，只算相关性；所以第一个选出的一定是最贴原题的
        return alpha * _cosine_similarity(original_emb, candidate_emb)

    max_similarity = max(_cosine_similarity(candidate_emb, s) for s in selected_embs)
    relevance = alpha * _cosine_similarity(original_emb, candidate_emb)
    diversity = 1 - max_similarity
    return relevance + diversity


def _greedy_select(
    original_emb: list[float],
    candidate_embs: list[list[float]],
    k: int,
    alpha: float = ALPHA,
) -> list[int]:
    """贪心挑 k 个边际收益最大的候选，返回它们的下标---在每一轮选择时，必须固定当前的已选集合，对所有候选进行评估，选出最优后再更新集合

    ⚠️ 契约：**返回的下标是 `candidate_embs` 的下标** —— 调用方必须用"同一个列表"去索引。
    若传入的是过滤后的子集，返回下标也只在该子集内有意义；混用两个不同的列表会静默取错元素。

    这里用朴素贪心（每轮遍历所有未选候选重算 gain）。
    FastGPT 用 lazy greedy + 优先队列做剪枝，但候选只有 ≤10 个，
    朴素贪心结果与 lazy greedy 完全一致，且无需优先队列的复杂度。
    """
    n = len(candidate_embs)
    chosen = [False] * n
    selected_embs: list[list[float]] = []
    selected_idx: list[int] = []

    for _ in range(min(k, n)):
        best_idx = -1
        best_gain = -1.0
        for i in range(n):
            if chosen[i]:
                continue
            gain = _marginal_gain(candidate_embs[i], selected_embs, original_emb, alpha)
            if gain > best_gain:
                best_gain = gain
                best_idx = i
        if best_idx == -1:
            break
        chosen[best_idx] = True
        selected_idx.append(best_idx)
        selected_embs.append(candidate_embs[best_idx])

    return selected_idx


def _dedup_ignore_punct(queries: list[str]) -> list[str]:
    """去重时忽略标点和空白，但保留原始文本（对齐 FastGPT 的 filterSameQuery）"""
    seen: set[str] = set()
    result: list[str] = []
    for q in queries:
        q = q.strip()
        if not q:
            continue
        # 删掉所有非字母非数字字符，只对文本比较（中文属于 \w，会被保留）
        key = re.sub(r"[^\w]", "", q)
        if key in seen:
            continue
        seen.add(key)
        result.append(q)
    return result


def _extract_with_jieba(query: str) -> list[str]:
    """jieba 兜底：TF-IDF 抽取关键词，原始问题一并保留作为兜底检索入口"""
    allow_pos = (
        "n", "nr", "ns", "nt", "nz", "v", "vn", "a", "an", "eng", "i", "l",
    )
    keywords = jieba.analyse.extract_tags(query, allowPOS=allow_pos)
    return list(set(keywords + [query]))


async def expand_keywords(query: str, embedding_client) -> list[str]:
    """查询扩展核心（评估与生产节点共用单一事实源）：
    ① LLM 生成 ≤10 候选检索词 → ② 批量向量化 → 贪心+余弦挑 ≤3
    → ③ 原 query+候选去重合并；任一失败回退 jieba。返回最终检索词列表（含原 query）。"""
    try:
        # 第 1 步：LLM 生成 ≤10 个候选检索词（复用 recall_column 的 LCEL 范式）
        prompt = PromptTemplate(
            template=load_prompt("extend_query_for_document_recall"),
            input_variables=["query"],
        )
        output_parser = JsonOutputParser()
        chain = prompt | llm | output_parser

        result = await chain.ainvoke({"query": query})

        # 防御：模型可能返回单个字符串而非数组
        if isinstance(result, str):
            result = [result]
        candidates = [str(x).strip() for x in result if str(x).strip()]
        if not candidates:
            raise ValueError("LLM 未生成候选检索词")

        # 第 2 步：把 [原 query, *候选] 一次批量转成向量
        vectors = await embedding_client.aembed_documents([query] + candidates)
        original_emb = vectors[0]
        candidate_embs = vectors[1:]

        # 余弦下限过滤：候选与原 query 语义方向偏差太大（<0.4）的直接丢弃，不进入贪心选择池
        kept_candidates = []
        kept_embs = []
        for cand, cand_emb in zip(candidates, candidate_embs):
            if _cosine_similarity(original_emb, cand_emb) >= MIN_CANDIDATE_RELEVANCE:
                kept_candidates.append(cand)
                kept_embs.append(cand_emb)

        # 贪心 + 余弦相似度挑 ≤3 个（P1：必须传**已过滤**的 kept_embs ——
        # 否则返回下标属于全量空间、却用来索引 kept_candidates → 静默错位 / IndexError）
        selected_idx = _greedy_select(
            original_emb, kept_embs, k=min(TOP_K, len(kept_candidates))
        )
        selected_queries = [kept_candidates[i] for i in selected_idx]

        # 第 3 步：原 query + 挑出的候选合并去重（忽略标点空白）
        queries = _dedup_ignore_punct([query] + selected_queries)

        logger.info(f"查询扩展成功: {queries}")
        return queries

    except Exception as e:
        # LLM 调用 / 解析 / embedding 任一失败，都回退 jieba，保证检索链路不断
        logger.warning(f"查询扩展失败，回退 jieba：{e}")
        return _extract_with_jieba(query)


async def query_expansion(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """用 LLM 生成候选检索词，贪心 + 余弦挑出最优子集，失败时回退 jieba"""

    step = "扩展查询"
    writer = runtime.stream_writer
    writer({"type": "progress", "step": step, "status": "running"})

    query = state["query"]
    embedding_client = runtime.context["embedding_client"]
    queries = await expand_keywords(query, embedding_client)

    writer({"type": "progress", "step": step, "status": "success"})
    return {"keywords": queries}
