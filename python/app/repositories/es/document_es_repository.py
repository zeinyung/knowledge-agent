# -*- coding: UTF-8 -*- #

"""
@filename:document_es_repository.py
@author:yzx
@time:2026-08-09
"""
"""
字段取值 ES 仓储

把字段真实取值组织成 Elasticsearch 全文索引，并提供索引创建 批量写入和关键词检索能力

Service 层负责决定哪些字段需要同步
Repository 只关心索引是否存在 ValueInfo 如何写进 ES 以及如何按关键词召回
"""

from dataclasses import asdict

from elasticsearch import AsyncElasticsearch

from app.entities.document_chunk import DocumentChunk
from app.services.document_visibility import DocumentVisibilityFilter


class DocumentESRepository:
    """负责字段取值全文索引的创建 写入和基础检索"""

    index_name = "document_index"
    # value 字段使用 IK 分词，这样地区 会员等级 品类等中文值才能按全文方式检索
    index_mappings = {
        "dynamic": False,
        "properties": {
            "id": {"type": "keyword"},
            "content": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_max_word",
            },
            "document_id": {"type": "keyword"},
            "workspace_id": {"type": "keyword"},
            "document_name": {"type": "keyword"},
            "visibility": {"type": "keyword"},
            "chapter_path": {"type": "keyword"},
        },
    }

    def __init__(self, client: AsyncElasticsearch):
        self.client = client

    async def ensure_index(self):
        """确保字段取值索引已经创建好"""
        if not await self.client.indices.exists(index=self.index_name):
            await self.client.indices.create(
                index=self.index_name, mappings=self.index_mappings
            )

    async def index(self, chunks: list[DocumentChunk], batch_size=20):
        """分批写入字段取值，避免一次 bulk 过大"""
        if not chunks:
            return

        for i in range(0, len(chunks), batch_size):
            batch = chunks[i : i + batch_size]
            batch_operations = []
            for chunk  in batch:
                # 用 ValueInfo.id 作为文档 id，这样重复构建时会覆盖同一条值记录
                batch_operations.append(
                    {"index": {"_index": self.index_name, "_id": chunk.id}}
                )
                batch_operations.append(asdict(chunk))
            await self.client.bulk(operations=batch_operations)

    async def delete_by_document_id(self, document_id: int) -> None:
        """按 document_id 删除该文档的全部关键词索引（document_id 字段是 keyword，用字符串匹配）"""
        await self.client.delete_by_query(
            index=self.index_name,
            query={"term": {"document_id": str(document_id)}},
            conflicts="proceed",
        )

    async def search(
        self,
        keyword: str,
        visibility_filter: DocumentVisibilityFilter | None = None,
        limit: int = 20,
    ) -> list[DocumentChunk]:
        """按关键词全文检索文档切块，并按可见性描述符过滤，还原为 DocumentChunk 实体
        """

        query: dict = {
            "bool": {
                "must": [{"match": {"content": keyword}}],
                "filter": [],
            }
        }
        if visibility_filter is not None and not visibility_filter.allow_all:
            query["bool"]["filter"] = visibility_filter.es_filter

        resp = await self.client.search(
            index=self.index_name,
            # value 字段启用了 IK 分词，match 查询可以处理中文短语和枚举值匹配
            query=query,
            size=limit,
            # 过滤掉相关度过低的命中，避免把明显无关的取值带入后续上下文
        )
        # ES 文档 _source 中保存的是 ValueInfo 的字段结构，业务层继续使用实体对象
        # ES _source 里可能残留写入时的 score 字段，构造实体前剔除，避免与 score= 重复传参
        return [
            DocumentChunk(
                **{k: v for k, v in hit["_source"].items() if k != "score"},
                score=hit["_score"],
            )
            for hit in resp["hits"]["hits"]
        ]
