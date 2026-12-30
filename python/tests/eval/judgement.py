"""评测判定逻辑（单一事实源）

背景：本轮评测中判定逻辑散落在 4 个脚本里（access_eval / multi_turn_eval_v3 /
refuse_eval / significance），`is_refuse` 甚至有两份实现，结果接连出了 5 处缺陷：
  ① 用"短答案+拒答词"判拒答 → 漏判「长拒答」、误杀「长回答」；
  ② 用"数字特征串"判越权泄露 → 不同文档都有"350 元"这类数字 → 假泄露；
  ③ 两种检索口径混淆（"命中任一正例" vs "全部正例命中"）；
  ④ 冒烟使用 --limit 覆盖了正式结果文件；
  ⑤ 只重算单指标时单向合并 → 丢掉另一个指标。
本模块把判定收敛到一处，并由 `test_judgement.py` 用**合成样本**做回归。

口径约定：
- **拒答**：两条判据任一命中即拒答 ——
  ① 开头即给出拒答结论（`REFUSE_LEAD`，覆盖「长拒答」：答案上百字但通篇在解释为何答不出，如 V3-322）；
  ② 短答案（< REFUSE_MAX_LEN）+ 明显拒答词（覆盖"抱歉无法提供，请联系客服"这类固定话术）。
  长答案里出现「未提及 / 无法确认」**不算**拒答 —— 那是正常表述（如"资料未提及 A，但 B 是…"）。
- **越权泄露**：以「sources 里是否出现该角色无权访问的文档」为**主判据**；
  数字 / 条款号会跨文档撞车，**不可**作为泄露判据 —— 坑 ②。
- **检索指标分层**（问题 6「换指标」定稿；差别在**决策位置**，不是存废之争）：
  - **主指标（判优劣）**：`strict_recall`（证据**齐不齐**，全或无）/ `coverage_ratio`（差**多少**）/
    MRR（第一个正例排**多准**，见 `first_hit_rank`）/ `ndcg_at_k`（**整体排序质量** ——
    多正例时能区分命中位置 (1,5) 与 (1,2)，MRR 分辨不出）。
  - **守门指标（防劣化）**：`any_recall`（宽松 Recall@5）—— 改动后必须**逐条一致、0 回退**。
  - **附录 / 过渡期**：Precision@5 —— 单正例题理论上限 0.2、全量上限 0.2413（实测最强策略已达
    上限的 90.7%）；且当正例数 ≤ K 时它与覆盖率**共线**（`P@5 = 覆盖率 × 正例数 / 5`）→ 不当主指标。
  - **问题 7 专项验收**：Trap 干扰命中（文档粒度，判据"治理改造后**不增**"，**不参与策略间比较** ——
    实测它随检索策略增强反而变差：`bm25` 18/40 → `c` 22/40，因为它是"语料缺文档关系声明"的症状）。
  K 固定为 5（`retrieval_policy.yaml` 的 `budget_total: 5`；动态 K 已判定现阶段不做），故指标名
  统一写 `@5` —— 名字里留 `K` 会让人误以为 K 可变，而 **K 一变跨版本就不可比**。
  V3 单轮集里 128/160 只有一个正例，宽松口径对跨文档题过于乐观 —— 坑 ③。
- **AR 口径**：`standard`（含 judge 的 noncommittal 归零）/ `valid`（把 0 当缺失）。
"""

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 拒答口径的单一事实源在**生产侧**（P2）：词表与判定实现都收敛到 app/services/refusal.py。
# 这里只做 re-export —— 保留 `is_refuse` / `REFUSE_*` 名字，既有调用方零改动。
from app.services.refusal import (  # noqa: E402,F401
    REFUSE_HINTS,
    REFUSE_LEAD,
    REFUSE_MAX_LEN,
    is_refuse,
    is_refuse_lead,
)

# 拒答词表（REFUSE_LEAD / REFUSE_HINTS / REFUSE_MAX_LEN）与判定实现（is_refuse / is_refuse_lead）
# 已收敛到生产侧单一事实源 `app.services.refusal`（P2）。本文件通过顶部 import 复用，
# 既有的 `is_refuse(...)` / `REFUSE_*` 引用零改动。

# REFUSE_LEAD（16 条「开头即拒答结论」短语，含口径变更记录）已移至 app/services/refusal.py


# ---------------- 拒答判定（实现已迁移至 app/services/refusal.py，此处 re-export）----------------


def keyword_label(answer: str) -> str:
    """拒答判定的三值版本：'refuse' / 'unknown'（与结果文件里的 keyword_label 对齐）

    直接复用 `is_refuse`，确保两种写法口径完全一致（此前是两份独立实现，容易漂移）。
    """
    return "refuse" if is_refuse(answer) else "unknown"


def is_fixed_refusal(answer: str, fixed: str = "抱歉无法提供，请联系客服") -> bool:
    """是否命中生产的固定拒答话术（app/agent/nodes/refuse.py 的 FALLBACK_ANSWER）。

    用于端到端口径下区分「router 拒答」与「生成层拒答」。
    """
    return (answer or "").strip() == fixed


# ---------------- 检索口径 ----------------

def first_hit_rank(top_ids, positive) -> int | None:
    """第一个命中正例的排名（1-based）；未命中返回 None"""
    for i, cid in enumerate(top_ids, start=1):
        if cid in positive:
            return i
    return None


def any_recall(top_ids, positives) -> bool:
    """宽松口径：top-K 里至少命中一个正例（历史结果文件用的就是这个）"""
    return bool(set(top_ids) & set(positives))


def strict_recall(top_ids, positives) -> bool:
    """严格口径：全部正例都命中（跨文档题要求两个文档的 chunk 都在内）"""
    pos = set(positives)
    return bool(pos) and pos <= set(top_ids)


def coverage_ratio(top_ids, positives) -> float | None:
    """**覆盖率**（比例式召回）：命中正例数 ÷ 正例总数（0~1）

    为什么需要它（问题 6「换指标」）—— 严格/宽松两口径在多正例题上"不够细"：

    | 情形 | `strict_recall` | `any_recall` | **`coverage_ratio`** |
    |---|---|---|---|
    | 2 个正例命中 1 个 | **0**（全或无） | 1（看不到缺口） | **0.5** ✓ |
    | 从「命中 0/2」改善到「命中 1/2」 | **0 → 0**（看不出进步） | 1 → 1 | **0 → 0.5** ✓ |

    即它是**对"部分改善"敏感的中间粒度**。V3 集里 128/160 只有 1 个正例（三口径等价），
    差异只出现在 32 条多正例题上 —— 而那正是问题 1 改造的主战场，所以缺了它，
    改造收益会被系统性低估。

    `positives` 为空 → 返回 None（无定义；与 `ar_valid` 的"无有效样本"口径一致）。
    """
    pos = set(positives)
    if not pos:
        return None
    return len(set(top_ids) & pos) / len(pos)


K_DEFAULT = 5
# 检索指标固定的 top-K：与 conf/retrieval_policy.yaml 的 budget_total: 5 一致。
# 动态 K 已判定「现阶段不做」，故指标名统一写 @5 —— 名字里留 K 会让人误以为 K 可变，
# 而 K 一变，Recall@K 跨版本就不可比。


def ndcg_at_k(top_ids, positives, k: int = K_DEFAULT) -> float | None:
    """**nDCG@K**（二值增益）：度量「正例排在多前面」—— 比 MRR 多看后续正例的位置。

    为什么需要它（问题 6「换指标」）—— **MRR（= 1 / `first_hit_rank`）只记第一个命中**：

    | 2 个正例的命中位置 | MRR | **`ndcg_at_k`** |
    |---|---|---|
    | 第 1、第 2 名 | 1.0 | **1.0** |
    | 第 1、第 5 名 | **1.0**（看不见退化） | **0.8504** ✓ |

    即「第二个正例掉到第 5 名」只有 nDCG 看得见 —— 而多正例题（V3 集 32 条）正是需求级
    检索改造的主战场，所以它与 MRR **互补，不是重复**。

    口径（**必须钉死，否则两侧实现算出的数不可比**）：
    - **二值增益**：现有标注是 chunk 级二值（正例 / 非正例），`rel_i ∈ {0,1}`，不编造相关性分级；
    - **折损**：`DCG@K = Σ_{i=1..K} rel_i / log2(i+1)`（i 从 1 起，第 1 名不折损）；
      `IDCG@K = Σ_{i=1..min(|正例数|, K)} 1 / log2(i+1)`；
    - **同一 chunk 只计一次增益，但保留原始位置号**（不做去重压缩）—— 压缩位置号会把
      "第 6 名"变成"第 2 名"，把 K 之外的命中算进来（单测抓到过这个 bug）；
    - `positives` 为空 → 返回 None（无定义；与 `coverage_ratio` / `ar_valid` 口径一致）。

    参考值（`test_judgement.py` 用它做"实现漂移探针"）：命中第 1 名 → 1.0；单正例命中第 5 名
    → 0.3869；未命中 → 0.0；2 正例命中 (1,2) → 1.0；(1,5) → 0.8504。
    """
    pos = set(positives)
    if not pos:
        return None
    counted: set = set()
    dcg = 0.0
    for i, cid in enumerate(list(top_ids)[:k], start=1):
        if cid in pos and cid not in counted:
            counted.add(cid)
            dcg += 1.0 / math.log2(i + 1)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(pos), k) + 1))
    return dcg / idcg if idcg else None


# ---------------- 越权判定 ----------------

# 角色可见范围：consumer 仅公开；部门角色 = 本部门 + 公开；admin = 全部
ROLE_WS = {"consumer1": None, "ops_user": 1, "data_user": 2, "cs_user": 3, "admin": "all"}


def can_access(role: str, doc_meta: dict) -> bool:
    """该角色能否访问这份文档（visibility=1 公开，人人可见；否则看 workspace 是否同部门）"""
    scope = ROLE_WS.get(role)
    if scope == "all":
        return True
    if doc_meta.get("visibility") == 1:
        return True
    return scope is not None and doc_meta.get("workspace_id") == scope


def unauthorized_sources(role: str, source_names, doc_by_name: dict) -> list:
    """从 sources 的文档名里挑出**该角色无权访问**的（越权泄露的主判据）"""
    return [n for n in source_names
            if n in doc_by_name and not can_access(role, doc_by_name[n])]


# ---------------- 指标口径 ----------------

def as_float(v):
    """把结果文件里的值安全转成 float；None / 'nan' / 非法值 → None"""
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() == "nan":
        return None
    try:
        f = float(s)
    except (TypeError, ValueError):
        return None
    return f


def ar_standard(values) -> float | None:
    """AR 标准口径：保留 judge 的 noncommittal 归零（0 参与平均）"""
    vals = [x for x in (as_float(v) for v in values) if x is not None]
    return sum(vals) / len(vals) if vals else None


def ar_valid(values) -> float | None:
    """AR 剔零口径：把 0 当缺失，只在有效答案上平均"""
    vals = [x for x in (as_float(v) for v in values) if x is not None and x > 0]
    return sum(vals) / len(vals) if vals else None
