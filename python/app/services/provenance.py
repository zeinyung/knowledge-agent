"""来源（provenance）渲染的**单一事实源**（问题 5「来源注入」）

背景：为什么需要它
-----------------
改造前，同一个 chunk 的"来源"在**四处各写各的**，格式互不相同：

| 消费方 | 落点 | 改造前格式 |
|---|---|---|
| rerank 模型 | `rerank_document.py::_chunk_text` | `文档：X\\n章节：Y\\n正文` |
| **生成模型** | `generate_answer.py` 拼上下文 | `[参考片段N]\\n正文` ← **来源在最后一公里丢失** |
| 对外 sources（SSE） | `generate_answer.py` 的 `sources` | `{document_name, chunk_index, content[:100]}` |
| Trace | `generate_answer.py` 的 `trace.sources` | `X#N` |

四处口径不一致 = 漂移风险（"改了生成侧、忘了 trace"这类问题在本项目已出现过多次）。
本模块把渲染收敛到一处，**默认参数（`style=rank_only`）下输出与改造前逐字一致** ——
即它首先是一次**行为不变的重构**，注入能力由配置开关决定（见 `conf/source_policy.yaml`）。

可扩展性
-------
- 来源的**字段集合**由 `conf/source_policy.yaml` 的 `injection.include` 控制 ——
  将来要注入版本 / 生效日期 / 适用部门（问题 10 的适用性元数据）**只改配置，不改代码**；
- 来源的**角色**（正文 / 前提块 / 适用范围）由 `SourceRef.role` 预留，
  供问题 5 的"同节补齐"与问题 10 的元数据注入**复用同一个扩展点**；
- 本模块**零重依赖**（只用标准库），因此评测侧（`tests/eval/`）也能直接复用它，
  避免"生产一套、评测一套"的口径分裂。

口径约定
-------
- `rank_only`（默认）：沿用改造前形态，**对外契约不变**；
- `doc_chapter`：注入《文档名》+ 章节路径；
- `full`：再加 `extras` 里的文档类型 / 版本 / 生效日期 / 适用范围（缺失按 `on_missing` 处理）；
- 同一段正文只注入一次来源头（`has_header` 幂等保护，防重复注入）；
- **非法 style 一律回退 `rank_only`**，绝不抛异常 —— 渲染在主链路上，不能因配置写错而中断。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# ---------------- 形态（style）----------------

STYLE_RANK_ONLY = "rank_only"        # 改造前形态：只有 [参考片段N]
STYLE_DOC_CHAPTER = "doc_chapter"    # 《文档名》章节
STYLE_FULL = "full"                  # 《文档名》章节（类型 / 版本 / 生效日期 / 适用范围）
STYLES: tuple[str, ...] = (STYLE_RANK_ONLY, STYLE_DOC_CHAPTER, STYLE_FULL)

# ---------------- 角色（role）—— 为问题 5 / 10 预留 ----------------

ROLE_BODY = "body"                   # 正文片段（答案依据）
ROLE_PREMISE = "premise"             # 前提片段（如同节总则：问题 5 的"同节补齐"）
ROLE_SCOPE = "scope_meta"            # 适用范围 / 效力范围元数据（问题 10）
ROLES: tuple[str, ...] = (ROLE_BODY, ROLE_PREMISE, ROLE_SCOPE)

# ---------------- 缺省值 ----------------

DEFAULT_MAX_HEADER_CHARS = 60        # 来源头上限，防挤占 MAX_CONTEXT_TOKENS(3000)
DEFAULT_EXCERPT_CHARS = 100          # 对外 sources 的正文摘要长度（与改造前一致）
ELLIPSIS = "…"

# `full` 形态下 extras 的渲染顺序与标签（值为空则按 on_missing 处理）
_EXTRA_FIELDS: tuple[tuple[str, str], ...] = (
    ("doc_type", ""),                # 文档类型（总则 / 分则 / FAQ）
    ("version", "版"),
    ("effective_date", "生效"),
    ("applicable_scope", "适用"),
)


@dataclass(frozen=True)
class SourceRef:
    """来源的**结构**表示（不是拼好的字符串）—— 可序列化、可测试、可扩展。

    新增字段时只需：① 在此加字段 ② 若要渲染进来源头，在 `_EXTRA_FIELDS` 加一项
    ③ 在 `conf/source_policy.yaml` 的 `include` 里启用。
    """

    document_name: str = ""
    chapter_path: str = ""
    chunk_index: int = 0
    visibility: int = 0
    role: str = ROLE_BODY
    section_id: str = ""             # 同节原子性用（问题 5）
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, chunk: Any) -> "SourceRef":
        """从 chunk 适配（`getattr` 兼容测试替身与缺字段的存量对象）"""
        return cls(
            document_name=str(getattr(chunk, "document_name", "") or ""),
            chapter_path=str(getattr(chunk, "chapter_path", "") or ""),
            chunk_index=int(getattr(chunk, "chunk_index", 0) or 0),
            visibility=int(getattr(chunk, "visibility", 0) or 0),
            role=str(getattr(chunk, "role", ROLE_BODY) or ROLE_BODY),
            section_id=str(getattr(chunk, "section_id", "") or ""),
            extras=dict(getattr(chunk, "extras", None) or {}),
        )

    def is_empty(self) -> bool:
        return not self.document_name


# ---------------- 内部工具 ----------------

def _content_of(chunk: Any) -> str:
    return str(getattr(chunk, "content", "") or "")


def _norm_style(style: str | None) -> str:
    """非法 / 空 style 一律回退 `rank_only`（渲染在主链路上，不能抛异常）"""
    s = str(style or "").strip().lower()
    return s if s in STYLES else STYLE_RANK_ONLY


def _truncate(text: str, limit: int) -> str:
    if limit is None or limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + ELLIPSIS


def _extras_of(ref: SourceRef, include: Sequence[str] | None) -> str:
    """把 extras 里被 include 的字段渲染成 `（v2，生效 2026-01-01）` 形式"""
    want = set(include or ())
    parts: list[str] = []
    for key, label in _EXTRA_FIELDS:
        if want and key not in want:
            continue
        val = ref.extras.get(key)
        if val in (None, "", 0):
            continue
        parts.append(f"{label} {val}".strip() if label else str(val))
    return "，".join(parts)


def _header(ref: SourceRef, *, style: str, include: Sequence[str] | None,
            max_header_chars: int, on_missing: str) -> str:
    """来源头（不含正文、不含 `[参考片段N]` 前缀）。

    `on_missing`：
      - `skip`（默认）：文档名缺失 → 返回空串（不注入）；章节缺失 → 只写《文档名》
      - `placeholder`：缺失处写占位符，**显式暴露元数据不完整**（而不是静默）
    """
    name = ref.document_name or ("未知文档" if on_missing == "placeholder" else "")
    if not name:
        return ""          # skip：元数据缺失 → 不注入来源头（而不是拼出 `《》`）
    head = f"《{name}》"
    if ref.chapter_path:
        head += ref.chapter_path
    elif on_missing == "placeholder":
        head += "（章节未标注）"
    if style == STYLE_FULL:
        extra = _extras_of(ref, include)
        if extra:
            head += f"（{extra}）"
        elif on_missing == "placeholder":
            head += "（元数据未标注）"
    return _truncate(head, max_header_chars)


# ---------------- 四个消费方的渲染入口 ----------------

def render_rerank_text(chunk: Any) -> str:
    """rerank 模型的输入文本 —— **与改造前逐字一致**（文档名 + 章节 + 正文）。

    rerank 一直带来源（精排对"这份文档的哪一节"敏感），因此不受 `injection` 开关影响。
    """
    ref = SourceRef.of(chunk)
    content = _content_of(chunk)
    if ref.chapter_path:
        return f"文档：{ref.document_name}\n章节：{ref.chapter_path}\n{content}"
    return f"文档：{ref.document_name}\n{content}"


def render_context_block(chunk: Any, rank: int, *, style: str = STYLE_RANK_ONLY,
                         include: Sequence[str] | None = None,
                         max_header_chars: int = DEFAULT_MAX_HEADER_CHARS,
                         on_missing: str = "skip") -> str:
    """**生成模型**看到的上下文块。

    `rank_only` 时输出 `[参考片段{rank}]\\n{正文}` —— 与改造前逐字一致（默认关闭路径）。
    """
    s = _norm_style(style)
    content = _content_of(chunk)
    if s == STYLE_RANK_ONLY:
        return f"[参考片段{rank}]\n{content}"
    ref = SourceRef.of(chunk)
    header = _header(ref, style=s, include=include, max_header_chars=max_header_chars,
                     on_missing=on_missing)
    return f"[参考片段{rank}]{header}\n{content}"


def source_dict(chunk: Any, *, style: str = STYLE_RANK_ONLY,
                excerpt: int = DEFAULT_EXCERPT_CHARS) -> dict[str, Any]:
    """对外（SSE `sources`）的来源对象。

    `rank_only` 时**键集合与顺序和改造前完全一致**（`document_name / chunk_index / content`）——
    这是对外契约，改它属于破坏性变更，所以由 `emit.style` 单独控制。
    """
    ref = SourceRef.of(chunk)
    out: dict[str, Any] = {
        "document_name": ref.document_name,
        "chunk_index": ref.chunk_index,
        "content": _content_of(chunk)[:excerpt],
    }
    if _norm_style(style) != STYLE_RANK_ONLY:
        out["chapter_path"] = ref.chapter_path
    return out


def trace_ref(chunk: Any, *, style: str = STYLE_RANK_ONLY) -> str:
    """Trace 里的来源引用。`rank_only` 时输出 `文档名#序号`（与改造前一致）。"""
    ref = SourceRef.of(chunk)
    if _norm_style(style) != STYLE_RANK_ONLY and ref.chapter_path:
        return f"{ref.document_name}@{ref.chapter_path}#{ref.chunk_index}"
    return f"{ref.document_name}#{ref.chunk_index}"


def has_header(text: str, chunk: Any) -> bool:
    """正文里是否**已经**带该 chunk 的来源头（幂等保护：防重复注入）。

    判据刻意宽松：出现《文档名》或 `[参考片段` 开头即认为已注入过。
    """
    t = text or ""
    ref = SourceRef.of(chunk)
    if t.lstrip().startswith("[参考片段"):
        return True
    return bool(ref.document_name) and f"《{ref.document_name}》" in t


def render_many(chunks: Iterable[Any], *, style: str = STYLE_RANK_ONLY,
                **kwargs: Any) -> list[str]:
    """批量渲染（便利函数；编号从 1 开始，与改造前一致）"""
    return [render_context_block(c, i, style=style, **kwargs)
            for i, c in enumerate(chunks, start=1)]


def has_source_header(block: str, chunk: Any) -> bool:
    """块里是否**真的带了**该 chunk 的《文档名》来源头（用于统计"来源注入率"）。

    与 `has_header` 的区别：`has_header` 宽松（`[参考片段` 开头即算，用于**防重复注入**），
    本函数严格 —— 只看《文档名》是否真的出现在块里，因此 `rank_only` 形态下恒为 False。
    """
    ref = SourceRef.of(chunk)
    return bool(ref.document_name) and f"《{ref.document_name}》" in (block or "")
