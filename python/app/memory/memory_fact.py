"""
长期记忆数据模型

定义长期记忆的结构化事实（MemoryFact）和按用户组织的记忆容器（LongTermMemory）。
事实是 LLM 从对话中提炼出的"值得长期记住"的信息，而非原始对话记录。
"""

from dataclasses import asdict, dataclass, field

# 事实类别白名单：LLM 提取时只能从这 5 类里选，防止字段漂移
CATEGORIES = ("identity", "preference", "behavior", "issue", "other")

# 每个用户最多保留的事实条数，超出按 FIFO 淘汰最早的
MAX_FACTS = 50

# 注入 prompt 时最多携带的最近交互摘要条数
MAX_SUMMARIES_INJECT = 3


@dataclass
class MemoryFact:
    """一条长期记忆事实"""

    content: str           # 事实内容，如 "用户负责华南区"
    category: str          # 类别，必须是 CATEGORIES 之一
    created_at: str        # ISO 时间戳，由 store 层在 add_facts 时生成
    source_session: str = ""  # 来自哪次会话（thread_id），可空


@dataclass
class LongTermMemory:
    """按用户组织的长期记忆容器"""

    user_id: str
    #field(default_factory=list)：每个实例各自新建一个列表 → 隔离
    facts: list[MemoryFact] = field(default_factory=list)#LLM 从对话里提炼的「稳定事实」
    interaction_summaries: list[dict] = field(default_factory=list)#每次交互的一句话摘要
    # 每项 {"summary": "...", "time": "..."}

    def to_dict(self) -> dict:
        """class对象序列化为 JSON 可写结构（配合 json.dump）"""
        return {
            "user_id": self.user_id,
            "facts": [asdict(f) for f in self.facts],
            "interaction_summaries": self.interaction_summaries,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LongTermMemory":
        """从 JSON 结构还原（配合 json.load），还原为class对象"""
        return cls(
            user_id=data.get("user_id", ""),
            facts=[MemoryFact(**f) for f in data.get("facts", [])],
            interaction_summaries=data.get("interaction_summaries", []),
        )
