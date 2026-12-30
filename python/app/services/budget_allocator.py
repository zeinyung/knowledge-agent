"""需求级预算分配（问题 1 · S3；补丁 1/2/3）

把"最终给生成层哪些片段"从**全局固定 top-5** 改成**按需求分配**：

    最终集合 = 每需求保底  ∪  剩余名额（按统一尺子全局竞争）

## 为什么需要"两把尺子"

- **保底**：在每个需求**自己的候选列内**取前 k 条。分数只在列内可比（"片段 vs 该需求"），
  **不需要跨需求可比**。作用：防弱需求被饿死（实测 `V3-209` 的 top5 全被《店铺结算与对账流程》占满）。
- **竞争**：剩余名额在**合并池 − 保底**里按 `unified_scores` 取前 N。
  **可比性来自"同一个 query"**（父 query 统一 rerank），不是"同一个池"。
  作用：把"各需求都排第 3、但整体最相关"的片段捞回来。

## 三条不可违背的约束

1. **保底是"标记"不是"截断"**：调用方必须按 `top-M（M > k）` 召回；
2. **保底片段不参与竞争**；
3. **三个边界必须处理**：跨需求重叠（去重后省名额）、保底超额（见补丁 1）、token 超预算（见补丁 3）。

## 补丁 1：保底降级显式化（三档）

"每需求保底 `floor_k` 条"（需要 `floor_k × N` 个名额）与"总额不超过 `budget_total`"
是一对**可能冲突的承诺**。冲突时**不再悄悄截断**，而是按三档显式处理：

| 档 | 条件 | 做法 | `floor_plan` |
|---|---|---|---|
| 1 | `floor_k × N ≤ budget_total` | 不动作 | `full` |
| 2 | `≤ budget_total_max` | **抬高中额上限**（`需要保底 + 1`，留 1 个竞争位） | `expanded` |
| 3 | `> budget_total_max` | 封顶 + **降级为均分** `cap // N` | `degraded` |

档 2 是"能调大就调大"（比降级更好：保住保底承诺）；档 3 才是真的降级，
但**必须显式**（`floor_per_demand` 是均分值 = 承诺降到预算能兑现的水平），而不是假装承诺了再偷偷截断。

## 补丁 2：保底失效检测

`floor_violations` 列出"有候选却没按预期进最终集合"的需求 —— 供调用方**按原因分级告警**
（`degraded` / 权限过滤 / 多样性挤压 / 无解释→真 bug）。

## 补丁 3：token 预算前移（借鉴 FastGPT）

原先"选几条"与"token 能装几条"分在两层：分配器选 N 条（不看 token），
生成层再用 `MAX_CONTEXT_TOKENS` 截一刀 → **可能"选了却进不去"，令保底承诺落空**。

现改为：调用方传入 `token_of` + `token_budget` 时，**在选择阶段就按 token 累加**：

- **保底无条件进**（保底承诺优先于 token 预算，即使略微超预算）；
- **竞争受 token 约束**（超预算即停），但保留一条兜底（借 `max(1, …)` 思路）；
- 回报 `token_used / token_over_budget / token_skipped` 供观测。

**兼容性**：`token_of=None` 时不启用 token 约束（走原路径），因此历史行为与既有契约测试完全不变。

## 设计取舍

本模块是**纯函数**（不碰网络/LLM/向量库），可完整单测 —— 见 `tests/contract/test_budget_allocator.py`。
多样性的 `mmr` 需"片段间相似度"（chunk 向量），当前链路未传递 → 退化为 `per_doc_quota` 并上报。
"""

from dataclasses import dataclass, field


@dataclass
class AllocResult:
    """分配结果（`*_ids` 均为 chunk_id 列表，保序 = 最终进入上下文的顺序）"""

    final_ids: list[str]                 # 保底 + 竞争胜出
    floor_ids: list[str]                 # 保底锁定
    contest_ids: list[str]               # 竞争胜出
    per_demand: dict[str, int] = field(default_factory=dict)   # 每个需求最终覆盖几条
    truncated: bool = False              # 兼容字段：= (floor_plan == "degraded")
    diversity_dropped: int = 0           # 被多样性约束挤掉的数量
    diversity_degraded: str | None = None  # 多样性策略降级说明（如 mmr → per_doc_quota）

    # ---- 补丁 1：保底三档（显式化）----
    floor_plan: str = "full"             # full / expanded / degraded
    floor_per_demand: int = 0            # 本次每需求实际保底条数（degraded 时为均分值）
    budget_cap: int = 0                  # 本次生效的名额上限（expanded 时会高于 budget_total）
    demand_count: int = 0                # 参与保底的需求数（不含 __ 兜底路）

    # ---- 补丁 2：保底失效 ----
    floor_violations: list[dict] = field(default_factory=list)  # [{demand_id, demand_size, expected, covered}]

    # ---- 补丁 3：token 预算 ----
    token_used: int = 0
    token_budget: int | None = None
    token_over_budget: bool = False      # 保底导致超预算（有意为之，需观测）
    token_skipped: int = 0               # 因 token 预算未能入选的候选数

    @property
    def used(self) -> int:
        return len(self.final_ids)


def _dedup(seq) -> list[str]:
    """保序去重"""
    out: list[str] = []
    seen: set[str] = set()
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _rank_by_score(ids, scores) -> list[str]:
    """按统一分数降序；缺分记为 -inf（排最后），同分保持原顺序（稳定排序）"""
    return sorted(ids, key=lambda cid: float(scores.get(cid, float("-inf"))), reverse=True)


def _apply_diversity(ranked, n, doc_of, strategy, per_doc_max) -> tuple[list[str], int]:
    """按文档级多样性挑前 n 个（无 token 约束时使用），返回 (选中, 被挤掉数)"""
    if strategy != "per_doc_quota" or not doc_of or per_doc_max <= 0:
        return ranked[:n], 0
    picked: list[str] = []
    doc_count: dict[str, int] = {}
    dropped = 0
    for cid in ranked:
        if len(picked) >= n:
            break
        doc = doc_of.get(cid)
        if doc is not None and doc_count.get(doc, 0) >= per_doc_max:
            dropped += 1
            continue
        picked.append(cid)
        if doc is not None:
            doc_count[doc] = doc_count.get(doc, 0) + 1
    return picked, dropped


def _plan_budget(n: int, floor_k: int, budget_total: int, budget_total_max: int | None) -> tuple[int, int, str]:
    """补丁 1：按三档决定 (名额上限 cap, 每需求保底数, 档位名)

    - full     : `floor_k × n ≤ budget_total` → 不动作
    - expanded : 需要保底超过基准、但 token/上限还能容纳 → **抬高上限**（比降级更好）
    - degraded : 连上限都装不下 → 封顶 + 降级为均分
    """
    need = floor_k * max(0, n)
    if need <= budget_total or budget_total_max is None:
        return budget_total, floor_k, "full"
    if need <= budget_total_max:
        # 抬高到"够保底 + 1"（+1 给竞争留位），但仍不超上限
        return min(need + 1, budget_total_max), floor_k, "expanded"
    # 连上限都不够：封顶，保底降级为均分（承诺降到能兑现的水平）
    per = max(1, budget_total_max // max(1, n)) if n else floor_k
    return budget_total_max, per, "degraded"


def _select_contest_with_token(ranked, remain, doc_of, strategy, per_doc_max,
                               token_of, token_budget, token_used, doc_count0):
    """补丁 3：带 token 约束的竞争选择（同时受名额、token、多样性约束）

    返回 (选中, 多样性挤掉数, token 跳过数, 累计 token)
    """
    picked: list[str] = []
    doc_count = dict(doc_count0)
    dropped_div = 0
    skipped_tok = 0
    for cid in ranked:
        if len(picked) >= remain:
            break
        if strategy == "per_doc_quota" and doc_of:
            doc = doc_of.get(cid)
            if doc is not None and doc_count.get(doc, 0) >= per_doc_max:
                dropped_div += 1
                continue
        t = int((token_of or {}).get(cid, 0))
        if token_budget is not None and token_of is not None and token_used + t > token_budget:
            if picked:
                skipped_tok += 1
                break          # 分数已降序，后面的也进不了
            # 兜底：一条都没选到 → 允许这条（借用 FastGPT 的 max(1, …) 思路）
            picked.append(cid)
            token_used += t
            if doc_of and doc_of.get(cid) is not None:
                doc_count[doc_of[cid]] = doc_count.get(doc_of[cid], 0) + 1
            break
        picked.append(cid)
        token_used += t
        if doc_of and doc_of.get(cid) is not None:
            doc_count[doc_of[cid]] = doc_count.get(doc_of[cid], 0) + 1
    return picked, dropped_div, skipped_tok, token_used


def _floor_violations(demand_candidates, demand_keys, floor_per_demand, per_demand) -> list[dict]:
    """补丁 2：找出"有候选却没按预期进最终集合"的需求（保底承诺未兑现）"""
    out: list[dict] = []
    for did in demand_keys:
        size = len(demand_candidates.get(did) or [])
        if size == 0:
            continue                       # 召回为空 → 属数据问题，不是保底失效
        expect = min(floor_per_demand, size)
        covered = int(per_demand.get(did, 0))
        if covered < expect:
            out.append({"demand_id": did, "demand_size": size, "expected": expect, "covered": covered})
    return out


def allocate(
    demand_candidates: dict[str, list[str]],
    unified_scores: dict[str, float],
    budget_total: int,
    floor_k: int,
    *,
    doc_of: dict[str, str] | None = None,
    diversity: str = "none",
    per_doc_max: int = 2,
    budget_total_max: int | None = None,
    token_of: dict[str, int] | None = None,
    token_budget: int | None = None,
) -> AllocResult:
    """按需求分配预算。

    参数：
      demand_candidates : {demand_id: [chunk_id, ...]}，保序 = 该需求内的局部排名
      unified_scores    : {chunk_id: float} 统一尺子（父 query 的 rerank 分 / 跨需求 RRF 分）
      budget_total      : 基准名额上限
      floor_k           : 每个需求保底条数
      doc_of            : {chunk_id: document_id}，用于文档级多样性
      budget_total_max  : 补丁 1 允许抬高的上限（None = 不启用，行为同旧版）
      token_of          : 补丁 3 {chunk_id: token 数}（None = 不启用 token 约束，行为同旧版）
      token_budget      : 补丁 3 token 预算（与 token_of 同时给才生效）
    """
    demand_candidates = {d: _dedup(ids or []) for d, ids in (demand_candidates or {}).items()}
    unified_scores = unified_scores or {}
    budget_total = max(0, int(budget_total))
    floor_k = max(0, int(floor_k))
    use_token = token_of is not None and token_budget is not None

    # 约定：demand_id 以 "__" 开头的是兜底路（如 __global__），只参与竞争、不占保底
    demand_keys = [d for d in demand_candidates if not d.startswith("__")]

    # 合并池（各需求候选 ∪ 兜底路的并集）
    merged = _dedup([cid for ids in demand_candidates.values() for cid in ids])

    degraded = None
    if diversity == "mmr":
        # 缺少 chunk 向量（片段间相似度）→ 退化为硬配额，并如实上报
        diversity, degraded = "per_doc_quota", "mmr_requires_chunk_vectors→per_doc_quota"

    # ---- 补丁 1：三档决定名额上限与每需求保底数 ----
    cap, floor_per_demand, floor_plan = _plan_budget(
        len(demand_keys), floor_k, budget_total, budget_total_max)

    # ① 保底：每个需求在自己的候选列内取前 floor_per_demand 条（★标记，不截断）
    floor_ids = _dedup([cid for did in demand_keys for cid in (demand_candidates.get(did) or [])[:floor_per_demand]])

    # 补丁 3：保底无条件进 → 先算它占掉的 token（保底承诺优先于 token 预算）
    token_used = sum(int(token_of.get(c, 0)) for c in floor_ids) if use_token else 0
    token_over = bool(use_token and token_used > token_budget)

    # ② 边界：保底超额（去重后仍超 cap）→ 按统一分数截断
    if len(floor_ids) > cap:
        ranked = _rank_by_score(floor_ids, unified_scores)
        final_ids, dropped = _apply_diversity(ranked, cap, doc_of, diversity, per_doc_max)
        per = _per_demand(final_ids, demand_candidates)
        return AllocResult(
            final_ids=final_ids, floor_ids=final_ids, contest_ids=[], per_demand=per,
            # 走到这个分支 = 保底**确实**被截断了：未启用档位调整时属旧行为；
            # 启用后若仍到这里，说明连 degraded 档也没兜住
            truncated=True, diversity_dropped=dropped, diversity_degraded=degraded,
            floor_plan=floor_plan, floor_per_demand=floor_per_demand, budget_cap=cap,
            demand_count=len(demand_keys),
            floor_violations=_floor_violations(demand_candidates, demand_keys, floor_per_demand, per),
            token_used=(sum(int(token_of.get(c, 0)) for c in final_ids) if use_token else 0),
            token_budget=token_budget if use_token else None, token_over_budget=token_over,
        )

    # ③ 竞争池 = 合并池 − 保底
    floor_set = set(floor_ids)
    contest_pool = [cid for cid in merged if cid not in floor_set]
    remain = cap - len(floor_ids)
    ranked = _rank_by_score(contest_pool, unified_scores)

    # ④ 剩余名额竞争（补丁 3：启用 token 时同时受 token 约束）
    if use_token:
        doc_count0: dict[str, int] = {}
        if diversity == "per_doc_quota" and doc_of:
            for cid in floor_ids:
                d = doc_of.get(cid)
                if d is not None:
                    doc_count0[d] = doc_count0.get(d, 0) + 1
        picked_contest, dropped_div, skipped_tok, token_used = _select_contest_with_token(
            ranked, remain, doc_of, diversity, per_doc_max,
            token_of, token_budget, token_used, doc_count0)
        final_ids = floor_ids + picked_contest
        floor_loss = 0
        if diversity == "per_doc_quota" and doc_of:
            # 保底优先：多样性配额**不作用于保底**（避免把保底片段挤掉）
            final_ids, floor_loss = _enforce_quota_keep_floor(final_ids, floor_set, doc_of, per_doc_max, cap)
    else:
        picked_contest, dropped_div = _apply_diversity(ranked, remain, doc_of, diversity, per_doc_max)
        final_ids = floor_ids + picked_contest
        skipped_tok = 0
        floor_loss = 0
        if diversity == "per_doc_quota" and doc_of:
            final_ids, floor_loss = _enforce_quota_keep_floor(final_ids, floor_set, doc_of, per_doc_max, cap)

    final_ids = final_ids[:cap]
    per = _per_demand(final_ids, demand_candidates)
    return AllocResult(
        final_ids=final_ids,
        floor_ids=[cid for cid in final_ids if cid in floor_set],
        contest_ids=[cid for cid in final_ids if cid not in floor_set],
        per_demand=per,
        truncated=(floor_plan == "degraded"),
        diversity_dropped=dropped_div + floor_loss, diversity_degraded=degraded,
        floor_plan=floor_plan, floor_per_demand=floor_per_demand, budget_cap=cap,
        demand_count=len(demand_keys),
        floor_violations=_floor_violations(demand_candidates, demand_keys, floor_per_demand, per),
        token_used=(sum(int(token_of.get(c, 0)) for c in final_ids) if use_token else 0),
        token_budget=token_budget if use_token else None, token_over_budget=token_over,
        token_skipped=skipped_tok,
    )


def _enforce_quota_keep_floor(ids, floor_set, doc_of, per_doc_max, cap) -> tuple[list[str], int]:
    """文档配额**只作用于竞争片段**，保底片段无条件保留（修掉"配额挤压保底"的薄弱点）"""
    picked = [cid for cid in ids if cid in floor_set]
    doc_count: dict[str, int] = {}
    for cid in picked:
        d = doc_of.get(cid)
        if d is not None:
            doc_count[d] = doc_count.get(d, 0) + 1
    dropped = 0
    for cid in ids:
        if cid in floor_set:
            continue
        d = doc_of.get(cid)
        if d is not None and doc_count.get(d, 0) >= per_doc_max:
            dropped += 1
            continue
        picked.append(cid)
        if d is not None:
            doc_count[d] = doc_count.get(d, 0) + 1
    return picked[:cap], dropped


def _per_demand(final_ids, demand_candidates) -> dict[str, int]:
    """每个需求在最终集合里覆盖到几条（一个片段可同时满足多个需求，故求和可能 > len(final_ids)）"""
    out: dict[str, int] = {}
    for did, ids in demand_candidates.items():
        out[did] = len(set(ids) & set(final_ids))
    return out
