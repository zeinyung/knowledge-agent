"""引用（citation）解析与校验的**单一事实源**（问题 5「来源注入」的第 4 层）

背景：改造前有两套引用口径，且都不校验"引的对不对"
------------------------------------------------
- `generate_answer.py` 里**硬编码** `_CITATION_PATTERN`（只判"有没有引用"）；
- `conf/answer_policy.yaml` 里另有 `tri_state.citation_pattern`（配置化了，但**代码没用它**，
  而且只覆盖两种写法，缺"第6.1条"）。

结果：只有"有没有引用"这一个布尔量，**没有"引的是不是上下文里真有的东西"** ——
伪造的引用不会被发现。本模块把解析与校验收敛到一处，并给出可度量的量：

| 量 | 含义 | 用途 |
|---|---|---|
| `total` | 引用总数 | 引用密度 |
| `resolved` | 能映射回上下文（片段序号 / 文档名 / **章节名**） | 引用真实性 |
| `dangling` | 既不是上下文里的文档、也不是其中任何章节 | **幻觉引用红线（应 ≈ 0）** |
| `unverifiable` | 只能定位到条款号、无锚点（如"第6.1条"） | 单独一档，**不误判为幻觉** |

指标：`coverage = resolved / total`、`dangling_rate = dangling / total`
（total=0 时两者都返回 `None`，与项目其它指标"无有效样本"口径一致）。

⚠️ 实测修正（2026-09-26，来源注入对照暴露）
------------------------------------------
生产新 prompt（`prompts/generate_answer.prompt`）要求"**标注推理链，写明依据的条款编号**"后，
模型会把**章节标题**写进书名号，例如：

    《六、异常与争议》6.4      《配送时间与预约》5.4      《配送区域划分》2.4

这些**不是文档名**，而是"某文档的第六章 / 某文档的配送时间与预约一节"。若只按文档名匹配，
这类引用会被全部**误判为悬空引用** —— 实测在 9 条对照上产生了 **0.24~0.26 的假悬空率**。
所以 `《X》y.z` 的 X 需要与 chunk 的 `chapter_path` 也做匹配（见 `_match_chapter`）。

口径单一事实源
-------------
正则从 `conf/answer_policy.yaml` 的 `tri_state.citation_pattern` 读；读不到则用内置默认值
（默认值与改造前 `generate_answer._CITATION_PATTERN` **逐字等价**）。

零重依赖（只用标准库），因此评测侧脚本也能直接复用它 —— 避免"生产一套、评测一套"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# 引用写法（三种，与改造前 generate_answer._CITATION_PATTERN 等价）：
#   ①《文档名》2.1   ②参考片段3 / 片段3   ③第6.1条
DEFAULT_PATTERN = (
    r"[《【][^》】]{2,40}[》】]\s*\d+(?:\.\d+)+"      # 《文档名》x.y（也可能是章节名）
    r"|(?:参考)?片段\s*\d+"                          # 参考片段3 / 片段3
    r"|第\s*\d+(?:\.\d+)+\s*条"                      # 第6.1条
)

KIND_DOC_SECTION = "doc_section"     # 《文档名或章节名》x.y
KIND_SNIPPET = "snippet"             # 参考片段N / 片段N
KIND_CLAUSE = "clause"               # 第x.y条（无锚点）

_SNIPPET_INDEX = re.compile(r"片段\s*(\d+)")
_DOC_NAME = re.compile(r"[《【]([^》】]{2,40})[》】]")
_DOC_EXT = re.compile(r"\.(md|markdown|txt|pdf|docx?)$", re.IGNORECASE)
_CHAPTER_SEP = re.compile(r"[>＞/｜|]")     # chapter_path 的分隔符（如 "二、使用规则 > 2. 门槛"）


@dataclass(frozen=True)
class Citation:
    """解析出来的单条引用"""

    raw: str
    kind: str
    document_name: str = ""      # 对 KIND_DOC_SECTION：书名号里的字符串（可能是文档名，也可能是章节名）
    snippet_index: int | None = None
    section: str = ""


@dataclass
class CitationReport:
    """一次答案的引用校验结果（可序列化，便于进 trace / 指标聚合）"""

    total: int = 0
    resolved: int = 0
    dangling: int = 0
    unverifiable: int = 0
    dangling_items: list[str] = field(default_factory=list)

    @property
    def has_citation(self) -> bool:
        return self.total > 0

    @property
    def coverage(self) -> float | None:
        """引用可溯源率 = resolved / total（None = 无引用，无定义）"""
        return (self.resolved / self.total) if self.total else None

    @property
    def dangling_rate(self) -> float | None:
        """悬空引用率 = dangling / total（None = 无引用；这是幻觉引用红线，应 ≈ 0）"""
        return (self.dangling / self.total) if self.total else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "resolved": self.resolved,
            "dangling": self.dangling,
            "unverifiable": self.unverifiable,
            "coverage": self.coverage,
            "dangling_rate": self.dangling_rate,
            "dangling_items": list(self.dangling_items),
        }


# ---------------- 正则来源：配置优先，内置兜底 ----------------

def load_pattern(explicit: str | None = None) -> str:
    """引用正则：显式传入 > `conf/answer_policy.yaml` > 内置默认值（**绝不抛异常**）"""
    if explicit:
        return str(explicit)
    try:
        from app.conf.answer_policy import policy
        pat = policy("tri_state.citation_pattern", None)
        return str(pat) if pat else DEFAULT_PATTERN
    except Exception:  # noqa: BLE001
        return DEFAULT_PATTERN


def _compile(pattern: str | None) -> re.Pattern:
    try:
        return re.compile(load_pattern(pattern))
    except re.error:
        # 配置写错正则不能中断主链路（引用校验是质量标记，不是主判据）
        return re.compile(DEFAULT_PATTERN)


# ---------------- 解析 ----------------

def parse_citations(text: str, *, pattern: str | None = None) -> list[Citation]:
    """从答案里解析出全部引用（按原文去重，保留出现顺序）"""
    out: list[Citation] = []
    for m in _compile(pattern).finditer(text or ""):
        raw = m.group(0)
        if any(c.raw == raw for c in out):
            continue
        snippet = _SNIPPET_INDEX.search(raw)
        doc = _DOC_NAME.search(raw)
        if snippet:
            out.append(Citation(raw=raw, kind=KIND_SNIPPET,
                                snippet_index=int(snippet.group(1))))
        elif doc:
            out.append(Citation(raw=raw, kind=KIND_DOC_SECTION,
                                document_name=doc.group(1).strip()))
        else:
            out.append(Citation(raw=raw, kind=KIND_CLAUSE))
    return out


# ---------------- 匹配（文档名 / 章节名）----------------

def _norm_doc(name: str) -> str:
    return _DOC_EXT.sub("", (name or "").strip())


def _match_doc(name: str, doc_names: Iterable[str]) -> bool:
    """文档名匹配（容忍扩展名与"被截断/带后缀"的写法差异）。

    答案里常写《优惠券使用规则》，而 chunk.document_name 是 `优惠券使用规则.md` →
    只做**去扩展名 + 子串**匹配，不做模糊相似度（避免把幻觉引用误判成"能用"）。
    """
    a = _norm_doc(name)
    if not a:
        return False
    for d in doc_names:
        b = _norm_doc(d)
        if b and (a == b or a in b or b in a):
            return True
    return False


def _match_chapter(name: str, chapters: Iterable[str]) -> bool:
    """章节名匹配：`《六、异常与争议》6.4` 里的字符串其实是**章节标题**，不是文档名。

    与 `chunk.chapter_path`（形如 `二、使用规则 > 2. 门槛`）**逐段**比对；任一段命中即算可溯源。
    这是实测修正（见模块 docstring）：不加它会把这类引用全部误判为悬空引用。
    """
    a = (name or "").strip()
    if not a:
        return False
    for ch in chapters:
        c = str(ch or "").strip()
        if not c:
            continue
        if a == c or a in c or c in a:
            return True
        for seg in (s.strip() for s in _CHAPTER_SEP.split(c)):
            if seg and (a == seg or a in seg or seg in a):
                return True
    return False


# ---------------- 校验 ----------------

def verify_citations(answer: str, chunks: Sequence[Any], *,
                     pattern: str | None = None) -> CitationReport:
    """把答案里的引用映射回**本次上下文**，输出 CitationReport。

    - `参考片段N`：1 ≤ N ≤ len(chunks) → resolved；越界 → dangling；
    - `《X》y.z`：X 命中上下文里的**文档名或章节路径** → resolved；都不命中 → **dangling（幻觉引用）**；
    - `第x.y条`：无锚点 → unverifiable（**不判为幻觉**，避免假警报）。
    """
    report = CitationReport()
    docs = [str(getattr(c, "document_name", "") or "") for c in chunks]
    chapters = [str(getattr(c, "chapter_path", "") or "") for c in chunks]
    n = len(chunks)
    for cit in parse_citations(answer, pattern=pattern):
        report.total += 1
        if cit.kind == KIND_SNIPPET:
            if cit.snippet_index is not None and 1 <= cit.snippet_index <= n:
                report.resolved += 1
            else:
                report.dangling += 1
                report.dangling_items.append(cit.raw)
        elif cit.kind == KIND_DOC_SECTION:
            if _match_doc(cit.document_name, docs) or _match_chapter(cit.document_name, chapters):
                report.resolved += 1
            else:
                report.dangling += 1
                report.dangling_items.append(cit.raw)
        else:
            report.unverifiable += 1
    return report


def has_citation(text: str, *, pattern: str | None = None) -> bool:
    """答案里是否出现可识别的引用（替代改造前 `generate_answer._has_citation`）"""
    return bool(_compile(pattern).search(text or ""))
