# -*- coding: UTF-8 -*- #

"""
@filename:document_chunk.py
@author:yzx
@time:2026-08-09
"""
from dataclasses import dataclass


@dataclass
class DocumentChunk:
    id: str              # uuid
    document_id: int     # 所属文档
    workspace_id: int    # 所属空间（从文档继承，冗余到 chunk 方便检索过滤）
    content: str         # 文本内容
    chunk_index: int
    document_name: str=""  # 所属文档名（用于答案引用溯源）
    chapter_path: str = ""   # 章节路径（如"二、发票管理 > 1. 专票要求"），重切时由标题层级生成；rerank 输入用
    visibility: int=0      # 可见性：0部门内 1公开（从文档继承冗余到 chunk 便于检索过滤；
                           # 默认 0 兼容存量 chunk 反序列化，与 V5 迁移 DEFAULT 0 一致）
    score: float=0.0       # 向量检索相似度（qdrant point.score 注入；决策文档 §5 双级回退低分判定用；
                           # ES/存量反序列化默认 0）
