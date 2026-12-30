"""实体解析：把用户说的「名称 / 别名 / 编号」解析成规范实体（type + id）。

设计（P1/P2）：
- **数据源是资产**：`data/entity_aliases.yaml`（可维护、可评审、可回归），不是散落在代码里的 if-else；
- **匹配优先级**：`exact_id` → `ordinal_alias`（"一号店"→id 1）→ `alias_exact`
  → `core_keyword` → `fuzzy_contains`；
- **三态返回**：resolved / ambiguous（多候选）/ not_found ——
  下游按状态决定"直接用 / 列候选让用户选 / 明确告知没有"，而不是"猜一个"；
- **关键约束**：纯数字与序号**都必须在资产里存在**才算命中。这样 LLM 把"103茶餐厅"里的 103
  当成 id 传进来时，解析判 `exact_id_unknown`，而不是直接去查一个不存在的记录。

与 Java 侧的关系：`/api/shop/search` 是"资产未命中时的远程兜底"（见 query_shop 工具）。
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.core.log import logger
from app.services.text_normalizer import core_keyword, normalize

_ALIAS_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "entity_aliases.yaml"

# 中文数字（覆盖 1–99 的常见写法；本项目的店铺编号在 1–14 之间）
_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(text: str) -> int | None:
    """中文数字 → 整数（一/十/十一/二十一）；无法识别返回 None"""
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if text.startswith("十"):
        return 10 + _CN_DIGITS.get(text[1:], 0)
    if "十" in text:
        left, _, right = text.partition("十")
        return _CN_DIGITS.get(left, 0) * 10 + (_CN_DIGITS.get(right, 0) if right else 0)
    return None


@dataclass
class Resolution:
    """解析结果（三态：found=True/ambiguous、found=False）"""

    found: bool = False
    entity_id: int | None = None
    canonical: str | None = None
    candidates: list[dict] = field(default_factory=list)
    # exact_id / exact_id_unknown / ordinal_alias / ordinal_alias_unknown /
    # alias_exact / core_keyword / fuzzy_contains / none
    matched_by: str = "none"

    @property
    def is_ambiguous(self) -> bool:
        """命中多个候选（需要让用户确认是哪一家）"""
        return self.found and len(self.candidates) > 1


class EntityResolver:
    """按别名资产解析实体；资产读不到时退化为"只认精确 id"，不抛异常"""

    def __init__(self, path: Path | None = None):
        self._path = path or _ALIAS_PATH
        self._entities: dict[str, list[dict]] = {}
        self._ordinal_rules: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self._path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            self._entities = {k: list(v or []) for k, v in (data.get("entities") or {}).items()}
            self._ordinal_rules = list(data.get("ordinal_rules") or [])
            logger.info(f"实体别名资产已加载：{ {k: len(v) for k, v in self._entities.items()} }"
                        f"，序号规则 {len(self._ordinal_rules)} 条")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"实体别名资产读取失败（{e}），解析退化为只认精确 id")
            self._entities = {}
            self._ordinal_rules = []

    def resolve(self, entity_type: str, raw: str | None) -> Resolution:
        """解析实体；永远返回 Resolution（不抛异常）"""
        items = self._entities.get(entity_type) or []
        text = (raw or "").strip()
        if not items or not text:
            return Resolution()

        # ① 纯数字 → 必须是资产里存在的 id（防"103茶餐厅"的 103 被当 id 直查）
        # isdecimal 而非 isdigit："①" 的 isdigit() 为 True 但 int() 会抛 ValueError
        if text.isdecimal():
            target = int(text)
            for item in items:
                if item.get("id") == target:
                    return Resolution(True, target, item.get("canonical"), [item], "exact_id")
            return Resolution(matched_by="exact_id_unknown")

        # ①.5 序号别名（"一号店" / "第 3 号店铺" → 对应 id）：通用规则，命中后仍要求 id 存在
        ordinal = self._resolve_ordinal(entity_type, text, items)
        if ordinal is not None:
            return ordinal

        # ② 别名精确匹配（归一化后比较）
        norm = normalize(text)
        exact = [it for it in items if norm in {normalize(a) for a in (it.get("aliases") or [])}]
        if exact:
            return self._build(exact, "alias_exact")

        # ③ 与 canonical 的"去括号主体"完全一致
        core = core_keyword(text)
        core_hits = [it for it in items if core and core == core_keyword(it.get("canonical", ""))]
        if core_hits:
            return self._build(core_hits, "core_keyword")

        # ④ 双向包含（"海底捞" ⊂ "海底捞火锅(水晶城购物中心店）"）
        fuzzy = [
            it for it in items
            if core and (
                core in core_keyword(it.get("canonical", ""))
                or core_keyword(it.get("canonical", "")) in core
            )
        ]
        if fuzzy:
            return self._build(fuzzy, "fuzzy_contains")

        return Resolution()

    def _resolve_ordinal(self, entity_type: str, text: str, items: list[dict]) -> Resolution | None:
        """按序号规则解析；未命中任何序号模式返回 None（交由后续匹配）"""
        rules = [r for r in self._ordinal_rules
                 if r.get("entity_type") == entity_type and r.get("enabled", True)]
        for rule in rules:
            for pattern in rule.get("patterns") or []:
                matched = re.match(pattern, text)
                if not matched:
                    continue
                raw_digits = matched.group(1)
                target = int(raw_digits) if raw_digits.isdecimal() else _cn_to_int(raw_digits)
                if target is None:
                    continue
                for item in items:
                    if item.get("id") == target:
                        return Resolution(True, target, item.get("canonical"), [item], "ordinal_alias")
                return Resolution(matched_by="ordinal_alias_unknown")  # 序号不存在 → 不猜
        return None

    @staticmethod
    def _build(hits: list[dict], matched_by: str) -> Resolution:
        if len(hits) == 1:
            item = hits[0]
            return Resolution(True, item.get("id"), item.get("canonical"), [item], matched_by)
        # 多候选：entity_id 留空，由调用方列候选让用户选
        return Resolution(True, None, None, hits, matched_by)


# 模块级单例（资产在进程内只读一次）
entity_resolver = EntityResolver()
