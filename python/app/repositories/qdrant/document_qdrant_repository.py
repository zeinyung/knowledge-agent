# -*- coding: UTF-8 -*- #

"""
@filename:document_qdrant_repository.py
@author:yzx
@time:2026-08-09
"""
"""
字段向量仓储

管理字段向量集合并把已经准备好的 point 批量写入 Qdrant

Service 层负责决定一个字段要拆成哪些 point
Repository 只关心集合存在和向量点如何稳定落库
"""

from qdrant_client import AsyncQdrantClient
from qdrant_client.http.models import PointStruct
from qdrant_client.models import MinShould
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    VectorParams,
)

from app.conf.app_config import app_config
from app.entities.document_chunk import DocumentChunk
from app.services.document_visibility import DocumentVisibilityFilter


class DocumentQdrantRepository:
    """负责字段向量集合的创建 写入和基础检索"""

    collection_name = "document_collection"

    def __init__(self, client: AsyncQdrantClient):
        self.client = client

    async def ensure_collection(self):
        """确保字段向量集合存在，并按配置中的维度初始化"""
        if not await self.client.collection_exists(self.collection_name):
            await self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(
                    size=app_config.qdrant.embedding_size, distance=Distance.COSINE
                ),
            )

    async def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        payloads: list[dict],
        batch_size: int = 10,
    ):
        """分批 upsert 字段向量点，避免一次提交过多 point"""
        points: list[PointStruct] = [
            PointStruct(id=id, vector=embedding, payload=payload)
            for id, embedding, payload in zip(ids, embeddings, payloads)
        ]
        for i in range(0, len(points), batch_size):
            await self.client.upsert(
                collection_name=self.collection_name, points=points[i : i + batch_size]
            )

    async def delete_by_document_id(self, document_id: int) -> None:
        """按 document_id 删除该文档的全部向量点（删除/更新前调用，避免幽灵向量）"""
        await self.client.delete(
            collection_name=self.collection_name,
            points_selector=FilterSelector(
                filter=Filter(
                    must=[
                        FieldCondition(
                            key="document_id",
                            match=MatchValue(value=document_id),
                        )
                    ]
                )
            ),
        )

    @staticmethod
    def _to_query_filter(visibility_filter: DocumentVisibilityFilter | None) -> Filter | None:
        """把可见性描述符翻译成 Qdrant Filter；admin 全量（allow_all）或未传时不加过滤"""
        if visibility_filter is None or visibility_filter.allow_all:
            return None
        parts: dict = {}
        if visibility_filter.qdrant_must:
            parts["must"] = visibility_filter.qdrant_must
        if visibility_filter.qdrant_should:
            parts["min_should"] = MinShould(
                conditions=visibility_filter.qdrant_should,
                min_count=visibility_filter.qdrant_min_should,
            )
        return Filter(**parts) if parts else None

    async def search(
        self,
        embedding: list[float],
        visibility_filter: DocumentVisibilityFilter | None = None,
        score_threshold: float = 0.4,
        limit: int = 20,
    ) -> list[DocumentChunk]:
        """按向量相似度检索文档切块，并按可见性描述符过滤，还原为 DocumentChunk 实体"""
        result = await self.client.query_points(
            collection_name=self.collection_name,
            query=embedding,
            limit=limit,
            score_threshold=score_threshold,
            query_filter=self._to_query_filter(visibility_filter),
        )
        # Qdrant 只保存字段元数据 payload，业务层继续使用 DocumentChunk；score 注入向量相似度（回退判定用）
        # Qdrant payload 里可能残留写入时的 score 字段，构造实体前剔除，避免与 score= 重复传参
        return [
            DocumentChunk(
                **{k: v for k, v in point.payload.items() if k != "score"},
                score=point.score,
            )
            for point in result.points
        ]
