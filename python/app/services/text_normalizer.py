"""文本归一化工具（Python 侧，与 Java 的 util/TextNormalizer 规则一致）。

规则与用例声明在 `contracts/shop_api.yaml` 的 `normalization` 段：
两侧实现必须通过同一组用例（由 `tests/contract/test_tool_api_contract.py` 校验），
避免"同一套归一化规则在两端各写一遍、慢慢漂移"。

- `normalize(raw)`    ：全角→半角 + 去空白 + 小写 —— 用于完整比对
- `core_keyword(raw)` ：全角→半角 + 去掉括号及其内容 + 空白压缩 —— 用于名称模糊匹配
"""

import re

# 括号对（半角与全角混用也要能配对）：连同内容一起去掉
_BRACKET_RE = re.compile(r"[（(][^）)]*[）)]")
_WHITESPACE_RE = re.compile(r"\s+")


def _to_half_width(raw: str) -> str:
    """全角 ASCII → 半角；全角空格 → 普通空格；其余原样"""
    out = []
    for ch in raw:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def normalize(raw: str | None) -> str:
    """归一化：全角→半角、去空白、小写"""
    if not raw:
        return ""
    half = _to_half_width(raw).strip()
    return "".join(ch for ch in half if not ch.isspace()).lower()


def core_keyword(raw: str | None) -> str:
    """查询关键词：全角→半角 + 去掉括号及其内容 + 空白压缩"""
    if not raw:
        return ""
    without_bracket = _BRACKET_RE.sub("", _to_half_width(raw).strip())
    return _WHITESPACE_RE.sub(" ", without_bracket).strip()
