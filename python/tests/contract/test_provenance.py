"""来源渲染的契约测试（问题 5「来源注入」· 单一事实源）

守两件事：
1. **行为不变**：`rank_only`（默认形态）下四种渲染的输出与改造前**逐字一致** ——
   这是"重构不改行为"的可执行证据，也是对外契约（SSE `sources`）的守卫；
2. **新形态正确**：`doc_chapter` / `full` 的形态、元数据缺失的降级、来源头的截断与幂等。

纯函数、零依赖（只用标准库 + `app.services.provenance`），应秒级跑完。

运行（项目根）：
    .venv/Scripts/python.exe -m pytest tests/contract/test_provenance.py -q
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.provenance import (  # noqa: E402
    DEFAULT_MAX_HEADER_CHARS,
    ROLE_PREMISE,
    STYLE_DOC_CHAPTER,
    STYLE_FULL,
    STYLE_RANK_ONLY,
    SourceRef,
    has_header,
    render_context_block,
    render_many,
    render_rerank_text,
    source_dict,
    trace_ref,
)


class FakeChunk:
    """测试替身：只提供 provenance 需要的字段（并支持缺字段场景）"""

    def __init__(self, content="正文内容", document_name="优惠券使用规则.md",
                 chapter_path="二、使用规则 > 2. 门槛", chunk_index=3, **kw):
        self.content = content
        self.document_name = document_name
        self.chapter_path = chapter_path
        self.chunk_index = chunk_index
        for k, v in kw.items():
            setattr(self, k, v)


class NoMetaChunk:
    """最苛刻的替身：连 document_name / chapter_path 都没有（存量对象兼容）"""

    def __init__(self, content="只有正文"):
        self.content = content


# ---------------- ① 行为不变：默认（rank_only）与改造前逐字一致 ----------------

class TestBehaviorPreserved:
    def test_rerank_text_matches_legacy(self):
        """rerank 输入：`文档：X\\n章节：Y\\n正文`（与改造前逐字一致）"""
        c = FakeChunk()
        assert render_rerank_text(c) == "文档：优惠券使用规则.md\n章节：二、使用规则 > 2. 门槛\n正文内容"

    def test_rerank_text_without_chapter_matches_legacy(self):
        assert render_rerank_text(FakeChunk(chapter_path="")) == "文档：优惠券使用规则.md\n正文内容"

    def test_context_block_matches_legacy(self):
        """生成 prompt 的上下文块：[参考片段N] + 正文（改造前就是**不带来源**的形态）"""
        assert render_context_block(FakeChunk(), 1) == "[参考片段1]\n正文内容"
        assert render_context_block(FakeChunk(), 3, style=STYLE_RANK_ONLY) == "[参考片段3]\n正文内容"

    def test_source_dict_keys_match_legacy_contract(self):
        """对外 sources 的**键集合与顺序**是契约，默认不得改变"""
        d = source_dict(FakeChunk(content="x" * 200))
        assert list(d.keys()) == ["document_name", "chunk_index", "content"]
        assert d["document_name"] == "优惠券使用规则.md"
        assert d["chunk_index"] == 3
        assert len(d["content"]) == 100 and d["content"] == "x" * 100

    def test_trace_ref_matches_legacy(self):
        assert trace_ref(FakeChunk()) == "优惠券使用规则.md#3"

    def test_render_many_numbering_starts_at_one(self):
        assert render_many([FakeChunk(content="A"), FakeChunk(content="B")]) == [
            "[参考片段1]\nA", "[参考片段2]\nB"]


# ---------------- ② 新形态：doc_chapter / full ----------------

class TestDocChapterStyle:
    def test_context_block_injects_doc_and_chapter(self):
        got = render_context_block(FakeChunk(), 2, style=STYLE_DOC_CHAPTER)
        assert got == "[参考片段2]《优惠券使用规则.md》二、使用规则 > 2. 门槛\n正文内容"

    def test_context_block_without_chapter(self):
        got = render_context_block(FakeChunk(chapter_path=""), 1, style=STYLE_DOC_CHAPTER)
        assert got == "[参考片段1]《优惠券使用规则.md》\n正文内容"

    def test_source_dict_adds_chapter(self):
        d = source_dict(FakeChunk(), style=STYLE_DOC_CHAPTER)
        assert d["chapter_path"] == "二、使用规则 > 2. 门槛"

    def test_trace_ref_adds_chapter(self):
        assert trace_ref(FakeChunk(), style=STYLE_DOC_CHAPTER) == "优惠券使用规则.md@二、使用规则 > 2. 门槛#3"


class TestFullStyle:
    def test_full_renders_extras_in_declared_order(self):
        c = FakeChunk(extras={"version": "v2", "effective_date": "2026-01-01", "doc_type": "分则"})
        got = render_context_block(c, 1, style=STYLE_FULL,
                                   include=["doc_type", "version", "effective_date"])
        assert got == "[参考片段1]《优惠券使用规则.md》二、使用规则 > 2. 门槛（分则，版 v2，生效 2026-01-01）\n正文内容"

    def test_full_skips_missing_extras_by_default(self):
        got = render_context_block(FakeChunk(), 1, style=STYLE_FULL)
        assert got == "[参考片段1]《优惠券使用规则.md》二、使用规则 > 2. 门槛\n正文内容"

    def test_include_whitelist_is_honored(self):
        c = FakeChunk(extras={"version": "v2", "effective_date": "2026-01-01"})
        got = render_context_block(c, 1, style=STYLE_FULL, include=["version"])
        assert "版 v2" in got and "生效" not in got


# ---------------- ③ 降级与健壮性（主链路上不能抛异常）----------------

class TestDegradation:
    def test_missing_document_name_skips_header(self):
        """on_missing=skip：元数据缺失 → 不注入来源头（而不是拼出 `《》`）"""
        assert render_context_block(NoMetaChunk(), 1, style=STYLE_DOC_CHAPTER) == "[参考片段1]\n只有正文"

    def test_missing_document_name_placeholder_is_explicit(self):
        """on_missing=placeholder：显式暴露"元数据不完整"，不静默"""
        got = render_context_block(NoMetaChunk(), 1, style=STYLE_DOC_CHAPTER, on_missing="placeholder")
        assert "未知文档" in got and "章节未标注" in got

    def test_illegal_style_falls_back_to_rank_only(self):
        assert render_context_block(FakeChunk(), 1, style="nonsense") == "[参考片段1]\n正文内容"
        assert render_context_block(FakeChunk(), 1, style=None) == "[参考片段1]\n正文内容"
        assert source_dict(FakeChunk(), style="nonsense").keys() == source_dict(FakeChunk()).keys()

    def test_header_truncation(self):
        """`max_header_chars` 限制的是**来源头**（不含 `[参考片段N]` 引用锚点）"""
        c = FakeChunk(document_name="D" * 200)
        got = render_context_block(c, 1, style=STYLE_DOC_CHAPTER, max_header_chars=20)
        assert got.startswith("[参考片段1]《D")
        header = got.split("\n")[0][len("[参考片段1]"):]
        assert len(header) <= 20
        assert got.endswith("\n正文内容")

    def test_no_meta_chunk_uses_getattr_defaults(self):
        ref = SourceRef.of(NoMetaChunk())
        assert ref.document_name == "" and ref.chunk_index == 0 and ref.role == "body"

    def test_has_header_is_idempotent(self):
        c = FakeChunk()
        injected = render_context_block(c, 1, style=STYLE_DOC_CHAPTER)
        assert has_header(injected, c) is True
        assert has_header("正文内容", c) is False
        assert has_header("[参考片段1]\n正文内容", c) is True

    def test_role_field_is_reserved_for_premise(self):
        """问题 5 的"同节补齐"要靠 role 区分正文与前提块 —— 字段必须可承载"""
        ref = SourceRef.of(FakeChunk(role=ROLE_PREMISE))
        assert ref.role == ROLE_PREMISE
        assert DEFAULT_MAX_HEADER_CHARS > 0
