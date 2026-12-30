"""
长期记忆持久化层

把 LongTermMemory 对象读写到磁盘（memory/{user_id}.json），并维护容量纪律：
- load/save：读与写；写用原子写（tmp 文件 + os.replace）防止写坏 JSON。读的时候Json转class对象，写的时候calss转Json
- add_facts：合并新事实，content 转小写去重 + FIFO 50 + category 白名单兜底
- add_summary：追加交互摘要，时间线只增不减
"""

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from app.memory.memory_fact import CATEGORIES, MAX_FACTS, LongTermMemory, MemoryFact


class LongTermMemoryStore:
    """记忆持久化层：一个用户一个 JSON 文件"""

    def __init__(self, base_dir: str = "memory") -> None:
        self.base_dir = Path(base_dir) #创建属性base_dir，根目录
        # 目录不存在先创建；exist_ok=True 保证目录已存在时不抛异常
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, user_id: str) -> Path:
        """每个用户对应一个独立文件：memory/{user_id}.json（黑名单式防路径穿越，兼容中文/邮箱）"""
        if not user_id or ".." in user_id or "/" in user_id or "\\" in user_id or ":" in user_id or "\x00" in user_id:
            raise ValueError(f"非法 user_id：{user_id}")
        return self.base_dir / f"{user_id}.json"

    def load(self, user_id: str) -> LongTermMemory:
        """读记忆；文件不存在时返回空容器，不抛异常"""
        path = self._path_for(user_id)
        if not path.exists():
            return LongTermMemory(user_id=user_id)

        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return LongTermMemory.from_dict(data)

    def save(self, memory: LongTermMemory) -> None:
        """原子写：先写 tmp 文件并落盘，再 os.replace 覆盖正式文件"""
        path = self._path_for(memory.user_id)

        # mkstemp 在 base_dir 里创建临时文件：与正式文件同目录，os.replace 才能原子替换
        fd, tmp_path = tempfile.mkstemp(dir=str(self.base_dir), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(memory.to_dict(), f, ensure_ascii=False, indent=2)
                f.flush() #把 Python 内部缓冲区的内容刷到操作系统缓冲区
                os.fsync(f.fileno())  # 先让数据落到磁盘，再改名

            os.replace(tmp_path, path)  # 同文件系统内原子替换：新临时文件替换旧文件
        except Exception:
            # 写失败要清理 tmp 文件，不残留垃圾
            os.unlink(tmp_path)
            raise

    def add_facts(self, user_id: str, new_facts: list[dict]) -> None:
        """合并新事实：lower 去重 + category 白名单兜底 + FIFO 50 淘汰最旧"""
        memory = self.load(user_id)

        # 已存事实的 content 小写集合，用于去重
        existing = {f.content.lower() for f in memory.facts}

        for item in new_facts:
            content = item.get("content", "").strip()
            # 空内容跳过；同一事实换大小写不重复入库
            if not content or content.lower() in existing:
                continue

            category = item.get("category", "other")
            # 白名单兜底：LLM 输出不在 5 类里就归 "other"
            if category not in CATEGORIES:
                category = "other"

            # created_at 由 store 生成：入库时间语义，不是 LLM 输出时间
            memory.facts.append(
                MemoryFact(
                    content=content,
                    category=category,
                    created_at=datetime.now().isoformat(),
                    source_session=item.get("source_session", ""),
                )
            )
            existing.add(content.lower())

        # FIFO：取尾部保留最新 50 条，淘汰最旧（负索引切片）
        memory.facts = memory.facts[-MAX_FACTS:]
        self.save(memory)

    def add_summary(self, user_id: str, summary: str) -> None:
        """追加交互摘要；只增不减，注入时取最近几条由 recall 节点做"""
        memory = self.load(user_id)
        memory.interaction_summaries.append(
            {
                "summary": summary,
                "time": datetime.now().isoformat(),
            }
        )
        self.save(memory)
