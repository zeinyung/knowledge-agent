"""
文档知识构建服务

负责组织文档知识库构建的核心业务流程
接收文档内容，切片 → 向量化 → 写入 Qdrant + ES
"""

import uuid
from dataclasses import asdict

from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from langchain_huggingface import HuggingFaceEndpointEmbeddings

from app.entities.document_chunk import DocumentChunk
from app.repositories.qdrant.document_qdrant_repository import DocumentQdrantRepository
from app.repositories.es.document_es_repository import DocumentESRepository


def _chapter_path_from_metadata(metadata: dict) -> str:
    """从 MarkdownHeaderTextSplitter 的 metadata 取最近标题，拼 '父章节 > 子章节'"""
    parts = []
    for key in ("section", "subsection"):
        val = metadata.get(key)
        if val:
            parts.append(val[-1] if isinstance(val, list) else str(val))
    return " > ".join(parts)


def _split_with_chapters(file_content: str) -> list[tuple[str, str]]:
    """两段式切片：① 按 ##/### 标题切出章节块 ② 章节内再按 500/50 二次切。

    返回 [(text, chapter_path), ...]。章节名由标题层级精确生成，无回溯误差；
    chunk 边界会变（章节边界合并 + 章节内二次切）→ 重建后必须重新标注正例。
    """
    md_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("##", "section"), ("###", "subsection")],
        strip_headers=False,   # 标题保留在正文里（rerank 上下文更完整）
    )
    inner_splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,
        chunk_overlap=50,
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
    )
    result = []
    for doc in md_splitter.split_text(file_content):
        path = _chapter_path_from_metadata(doc.metadata)
        for sub in inner_splitter.split_text(doc.page_content):
            result.append((sub, path))
    return result


class DocumentKnowledgeService:
    """负责串联文档知识库构建流程的应用服务"""

    def __init__(
        self,
        document_qdrant_repository: DocumentQdrantRepository,
        document_es_repository: DocumentESRepository,
        embedding_client: HuggingFaceEndpointEmbeddings,
    ):
        self.document_qdrant_repository = document_qdrant_repository
        self.document_es_repository = document_es_repository
        self.embedding_client = embedding_client

    async def build(
        self, file_content: str, document_id: int, workspace_id: int, document_name: str,
        visibility: int = 0,
    ):
        """读取文档内容并依次构建 Qdrant 和 ES 中的文档索引"""
        chunks, embeddings = await self._prepare_chunks(
            file_content, document_id, workspace_id, document_name, visibility
        )

        # ⑤ 写 Qdrant
        ids = [c.id for c in chunks]
        payloads = [asdict(c) for c in chunks]
        await self.document_qdrant_repository.upsert(ids, embeddings, payloads)

        # ⑥ 写 ES
        await self.document_es_repository.index(chunks)

        return len(chunks)

    async def delete(self, document_id: int) -> None:
        """双写删：先删向量，再删关键词（元数据由调用方删，避免"库里没了但向量还能搜到"）"""
        await self.document_qdrant_repository.ensure_collection()
        await self.document_es_repository.ensure_index()
        await self.document_qdrant_repository.delete_by_document_id(document_id)
        await self.document_es_repository.delete_by_document_id(document_id)

    async def rebuild(
        self, file_content: str, document_id: int, workspace_id: int, document_name: str,
        visibility: int = 0,
    ) -> int:
        """全量重建：先生成好新 chunks，再删旧索引，最后写新索引（幂等 point id 覆盖写）"""
        chunks, embeddings = await self._prepare_chunks(
            file_content, document_id, workspace_id, document_name, visibility
        )

        # 先删旧（新 chunks 已准备好，失败不会把旧索引删没）
        await self.delete(document_id)

        # 写新
        await self.document_qdrant_repository.upsert(
            [c.id for c in chunks], embeddings, [asdict(c) for c in chunks]
        )
        await self.document_es_repository.index(chunks)

        return len(chunks)

    async def _prepare_chunks(
        self, file_content: str, document_id: int, workspace_id: int, document_name: str,
        visibility: int = 0,
    ):
        """分块 + 向量化，返回 (chunks, embeddings)。point id 用 document_id#chunk_index 保证幂等"""
        # ① 确保集合和索引存在
        await self.document_qdrant_repository.ensure_collection()
        await self.document_es_repository.ensure_index()

        # ② 切片
        chunk_items = _split_with_chapters(file_content)
        # ③ 生成 DocumentChunk 对象
        # 幂等 point id：Qdrant 只接受 uint/UUID，用 uuid5(document_id, chunk_index)
        # 保证同一文档同一位置重复 build 时覆盖写，不产生重复向量
        chunks: list[DocumentChunk] = []
        for i, (text,path) in enumerate(chunk_items):
            chunks.append(
                DocumentChunk(
                    id=str(uuid.uuid5(uuid.NAMESPACE_DNS, f"doc-{document_id}-chunk-{i}")),
                    document_id=document_id,
                    workspace_id=workspace_id,
                    content=text,
                    chunk_index=i,
                    document_name=document_name,
                    visibility=visibility,
                    chapter_path=path,
                )
            )

        # ④ 向量化（分批，和 meta_knowledge_service 一样）
        embedding_texts = [c.content for c in chunks]
        embeddings = []
        batch_size = 20
        for i in range(0, len(embedding_texts), batch_size):
            batch = embedding_texts[i : i + batch_size]
            batch_embeddings = await self.embedding_client.aembed_documents(batch)
            embeddings.extend(batch_embeddings)

        return chunks, embeddings
