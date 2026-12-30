"""引用解析与校验的契约测试（问题 5「来源注入」· 第 4 层）

守三件事：
1. **与改造前等价**：`has_citation` 的判据与 `generate_answer._CITATION_PATTERN` 一致
   （三种写法都能识别），所以打开引用校验**不会改变** `citation_missing` 标记的行为；
2. **能抓住幻觉引用**：引用了上下文里不存在的文档 → `dangling`（红线），而不是静默通过；
3. **不制造假警报**：「第6.1条」这类**无文档锚点**的引用归入 `unverifiable`，不算悬空。

纯函数、零网络依赖。

运行（项目根）：
    .venv/Scripts/python.exe -m pytest tests/contract/test_citation.py -q
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.citation import (  # noqa: E402
    KIND_CLAUSE,
    KIND_DOC_SECTION,
    KIND_SNIPPET,
    has_citation,
    load_pattern,
    parse_citations,
    verify_citations,
)


class FakeChunk:
    def __init__(self, document_name, content="正文"):
        self.document_name = document_name
        self.content = content


CTX = [FakeChunk("优惠券使用规则.md"), FakeChunk("发票开具与补开说明.md"), FakeChunk("员工报销制度.md")]


# ---------------- ① 与改造前等价的识别能力 ----------------

class TestHasCitation:
    def test_three_legacy_writings_are_recognized(self):
        """改造前 _CITATION_PATTERN 覆盖的三种写法必须都能识别（否则 citation_missing 行为会变）"""
        assert has_citation("依据《优惠券使用规则》2.1 的规定") is True
        assert has_citation("参考片段3 中写明") is True
        assert has_citation("依据片段1 第6.1条") is True

    def test_plain_answer_has_no_citation(self):
        assert has_citation("日常优惠券的门槛取决于券种类型。") is False
        assert has_citation("") is False


class TestParse:
    def test_parse_kinds(self):
        cits = parse_citations("依据《优惠券使用规则》2.1 与参考片段3，另见第6.1条")
        kinds = {c.kind for c in cits}
        assert kinds == {KIND_DOC_SECTION, KIND_SNIPPET, KIND_CLAUSE}

    def test_parse_dedup_keeps_order(self):
        cits = parse_citations("参考片段1 … 参考片段1 … 参考片段2")
        assert [c.raw for c in cits] == ["参考片段1", "参考片段2"]

    def test_doc_name_extracted(self):
        cits = parse_citations("见《发票开具与补开说明》3.2")
        assert cits[0].kind == KIND_DOC_SECTION
        assert cits[0].document_name == "发票开具与补开说明"

    def test_snippet_index_extracted(self):
        assert parse_citations("参考片段2")[0].snippet_index == 2


# ---------------- ② 引用校验：能溯源 vs 悬空 ----------------

class TestVerifyCitations:
    def test_snippet_in_range_is_resolved(self):
        r = verify_citations("见参考片段2。", CTX)
        assert r.total == 1 and r.resolved == 1 and r.dangling == 0
        assert r.coverage == 1.0 and r.dangling_rate == 0.0

    def test_snippet_out_of_range_is_dangling(self):
        r = verify_citations("见参考片段9。", CTX)      # 上下文只有 3 个片段
        assert r.dangling == 1 and r.dangling_items == ["参考片段9"]

    def test_doc_in_context_is_resolved(self):
        r = verify_citations("依据《优惠券使用规则》2.1", CTX)
        assert r.resolved == 1

    def test_hallucinated_doc_is_dangling(self):
        """**红线**：引用了上下文里不存在的文档 → 悬空引用（幻觉引用），必须能抓到"""
        r = verify_citations("依据《员工股权激励管理办法》1.1", CTX)
        assert r.dangling == 1 and r.dangling_rate == 1.0
        assert r.dangling_items == ["《员工股权激励管理办法》1.1"]

    def test_clause_without_doc_anchor_is_unverifiable_not_dangling(self):
        """「第6.1条」没有文档锚点 → 不能判成幻觉（否则假警报）"""
        r = verify_citations("依据片段1 第6.1条", CTX)
        assert r.unverifiable >= 1 and r.dangling == 0

    def test_doc_name_tolerates_extension(self):
        """答案写《优惠券使用规则》，上下文是 优惠券使用规则.md → 应命中"""
        r = verify_citations("见《优惠券使用规则》2.1", [FakeChunk("优惠券使用规则.md")])
        assert r.resolved == 1 and r.dangling == 0

    def test_no_citation_returns_none_rates(self):
        """无引用 → total=0，两个比率都 None（与项目"无有效样本"口径一致）"""
        r = verify_citations("这是一段没有任何引用的回答。", CTX)
        assert r.total == 0 and r.has_citation is False
        assert r.coverage is None and r.dangling_rate is None

    def test_mixed_report_rates(self):
        r = verify_citations("依据《优惠券使用规则》2.1，另见《不存在的文档》1.1", CTX)
        assert r.total == 2 and r.resolved == 1 and r.dangling == 1
        assert abs(r.coverage - 0.5) < 1e-9 and abs(r.dangling_rate - 0.5) < 1e-9

    def test_report_is_serializable(self):
        d = verify_citations("见参考片段1", CTX).as_dict()
        assert set(d) == {"total", "resolved", "dangling", "unverifiable",
                          "coverage", "dangling_rate", "dangling_items"}


# ---------------- ③ 配置与健壮性 ----------------

class TestRobustness:
    def test_load_pattern_falls_back_gracefully(self):
        """正则来源：配置优先、内置兜底；显式传入优先于配置"""
        assert load_pattern()                      # 非空
        assert load_pattern("abc") == "abc"
        assert load_pattern(None) == load_pattern()

    def test_illegal_pattern_falls_back_to_default(self):
        """配置里写坏正则 → 回退默认值，绝不抛异常（引用校验只是质量标记）"""
        r = verify_citations("见参考片段1", CTX, pattern="[unclosed")
        assert r.total == 1 and r.resolved == 1

    def test_empty_chunks_make_every_snippet_dangling(self):
        r = verify_citations("见参考片段1", [])
        assert r.total == 1 and r.dangling == 1


# ---------------- 章节名匹配（实测修正：新 prompt 会把章节标题写进书名号）-------

class TestChapterMatching:
    def test_chapter_title_is_resolved_not_dangling(self):
        """实测：新 prompt 下模型写《六、异常与争议》6.4 —— 这是章节标题，不是文档名。
        只按文档名匹配会把这类误判为悬空引用（曾产生 0.24~0.26 的假悬空率）。"""
        c = FakeChunk("订单取消与异常处理.md")
        c.chapter_path = "六、异常与争议"
        r = verify_citations("依据《六、异常与争议》6.4", [c])
        assert r.total == 1 and r.resolved == 1 and r.dangling == 0

    def test_chapter_path_segment_matches(self):
        """章节路径形如「二、使用规则 > 2. 门槛」-> 任一段命中即算可溯源"""
        c = FakeChunk("优惠券使用规则.md")
        c.chapter_path = "二、使用规则 > 2. 门槛"
        r = verify_citations("见《2. 门槛》2.1", [c])
        assert r.resolved == 1 and r.dangling == 0

    def test_absent_doc_and_chapter_is_still_dangling(self):
        """红线不变：既不是文档名、也不是任何章节 -> 仍是悬空引用"""
        c = FakeChunk("优惠券使用规则.md")
        c.chapter_path = "二、使用规则"
        r = verify_citations("依据《员工股权激励管理办法》1.1", [c])
        assert r.dangling == 1
