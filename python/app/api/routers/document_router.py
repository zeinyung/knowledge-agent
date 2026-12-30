"""
文档接口路由

- POST   /api/documents/upload        上传新文档（解析 → 切片 → 向量化 → 双写 Qdrant + ES）
- PUT    /api/documents/{document_id} 更新文档（上传新版本，全量重建索引）
- DELETE /api/documents/{document_id} 删除文档（双写删：先向量后元数据）
"""

import os
import tempfile
import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, Header, HTTPException, UploadFile
from langchain_community.document_loaders import PyPDFLoader, TextLoader

from app.api.dependencies import get_document_knowledge_service
from app.conf.app_config import app_config
from app.core.log import logger
from app.services.document_knowledge_service import DocumentKnowledgeService

document_router = APIRouter()
# 允许的文件类型
ALLOWED_EXTENSIONS = {".pdf", ".md"}


async def _extract_text(file: UploadFile) -> tuple[str, str]:
    """白名单校验 + 落临时文件 + 按类型选 Loader 提取纯文本，返回 (text, ext)"""
    _, ext = os.path.splitext(file.filename or "")
    if ext.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型 '{ext}'，仅允许 {ALLOWED_EXTENSIONS}",
        )

    content = await file.read()
    tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
    tmp.write(content)
    tmp.close()

    try:
        if ext.lower() == ".pdf":
            loader = PyPDFLoader(tmp.name)
        else:
            loader = TextLoader(tmp.name, encoding="utf-8")
        docs = loader.load()
        text = "\n\n".join(doc.page_content for doc in docs)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)

    if not text.strip():
        raise HTTPException(status_code=400, detail="文件内容为空")

    return text, ext.lower()


def _build_meta_url(path: str) -> str:
    """业务层（自研 Java）文档元数据接口地址"""
    return f"http://{app_config.hmdp.host}:{app_config.hmdp.port}{path}"


def _check_meta_success(resp: httpx.Response, action: str) -> None:
    """业务层 Result.fail 会返回 HTTP 200 + success:false，必须检查 success 字段"""
    resp.raise_for_status()
    meta_data = resp.json()
    if not meta_data.get("success"):
        raise RuntimeError(f"业务层{action}失败：{meta_data.get('errorMsg')}")


async def _resolve_identity(authorization: str | None) -> tuple[str, int | None]:
    """
    上传前先调业务层解析身份，返回 (role, workspace_id)（服务端可信值，Python 不持有 JWT secret）。

    决策文档 §4 双层强制：Python 层按服务端 workspaceId 覆盖 form 的 workspace_id（保 chunk
    冗余标签与业务层元数据一致），Java 落库前再强制一遍（防绕过 Python 直连 Java）。
    角色判定（V8 后 admin workspace_id 为 NULL，不依赖部门）：
      - admin：放行，workspace 可为 None（上传时用 form 指定部门）；
      - department_member：必须 workspace_id 非空（归属本部门）；
      - consumer/未知：拒绝——consumer 只读，无权建立索引。
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="缺少认证信息")
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            resp = await client.get(
                _build_meta_url("/api/auth/me"),
                headers={"authorization": authorization},
            )
        _check_meta_success(resp, "身份解析")
        data = resp.json().get("data") or {}
        role = data.get("role")
        workspace_id = data.get("workspaceId")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"认证校验失败：{e}")
    if role == "admin":
        return role, workspace_id
    if role == "department_member" and workspace_id is not None:
        return role, int(workspace_id)
    raise HTTPException(status_code=403, detail="无权限：仅管理员/部门成员可上传文档")


async def _resolve_target_workspace(authorization: str | None, role: str, document_id: int) -> int:
    """
    更新/删除前置：取目标文档【当前】部门（Java overview 权威值），department_member 同时完成维护边界预检。

    - 复用只读 /api/document/overview（admin 全量；department_member 恰好返回"本部门私有 ∪ 公开"）：
      目标不在列表 → 他部门私有（拒）；在列表但 visibility=1 → 公开（拒，需管理员维护）。
    - 更新不改变归属部门（Java PUT 不接收 workspaceId），rebuild 的 chunk 标签必须等于原部门
      ——admin 也不允许用 form workspace_id 错标（否则 ws6 私有点被重标到 ws5 即数据泄露）。
    - 预检挡在索引变更之前（避免越权先改索引再被 Java 拒的缝隙）；Java canMaintain 仍兜底。
    """
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            resp = await client.get(
                _build_meta_url("/api/document/overview"),
                headers={"authorization": authorization},
            )
        _check_meta_success(resp, "目标文档预检")
        docs = resp.json().get("data") or []
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"目标文档预检失败：{e}")
    for d in docs:
        if d.get("id") == document_id:
            if role != "admin" and d.get("visibility") == 1:
                raise HTTPException(status_code=403, detail="无权限：公开文档需管理员维护")
            workspace_id = d.get("workspaceId")
            if workspace_id is None:
                raise HTTPException(status_code=502, detail="目标文档缺少部门信息")
            return int(workspace_id)
    raise HTTPException(status_code=403, detail="无权限：仅可维护本部门文档")


@document_router.post("/api/documents/upload")
async def upload_document(
    file: UploadFile,
    document_service: Annotated[
        DocumentKnowledgeService,
        Depends(get_document_knowledge_service),
    ],
    workspace_id: int = Form(...),
    visibility: int = Form(0),   # 可见性：0部门内（默认） 1公开
    authorization: str | None = Header(None),
):
    """
    上传 PDF 或 Markdown 文件，走完整知识库构建管线。

    返回 document_id 和切分后的 chunk 数量。
    """

    # ① 解析身份（admin 任意部门 / department_member 强制本部门，双层强制的 Python 层；Java 落库再兜底）
    role, server_workspace_id = await _resolve_identity(authorization)
    effective_workspace_id = workspace_id if role == "admin" else server_workspace_id

    # ② 提取纯文本（含白名单校验 + 临时文件清理）
    text, _ = await _extract_text(file)

    # ② 默认假 ID；携带 token 时在文本提取后落业务层元数据拿真实自增 ID
    document_id = str(uuid.uuid4())

    if authorization:
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                meta_resp = await client.post(
                    _build_meta_url("/api/document"),
                    json={
                        "title": file.filename,
                        "content": text,
                        "fileType": os.path.splitext(file.filename or "")[1].lower().lstrip("."),
                        "workspaceId": effective_workspace_id,
                        "visibility": visibility,
                    },
                    headers={"authorization": authorization},
                )
            meta_resp.raise_for_status()
            meta_data = meta_resp.json()
            if meta_data.get("success") and meta_data.get("data") is not None:
                # 业务层返回 {id, workspaceId, visibility}（决策文档 §4：Python 用实际落库值保 chunk 一致性）
                meta_id = meta_data["data"]
                document_id = str(meta_id.get("id") if isinstance(meta_id, dict) else meta_id)
                logger.info(f"文档元数据已落业务层，id={document_id}")
            else:
                logger.warning(f"业务层元数据落库失败：{meta_data.get('errorMsg')}，回退 uuid")
        except Exception as e:
            logger.warning(f"调业务层元数据接口失败，回退 uuid：{e}")

    # ③ 调 Service 走全链路：切片 → 向量化 → 写 Qdrant + ES
    chunk_count = await document_service.build(
        file_content=text,
        # isdecimal 而非 isdigit："①" 的 isdigit() 为 True 但 int() 会抛 ValueError
        document_id=int(document_id) if document_id.isdecimal() else document_id,
        workspace_id=effective_workspace_id,
        document_name=file.filename,
        visibility=visibility,
    )

    return {
        "document_id": document_id,
        "chunk_count": chunk_count,
        "filename": file.filename,
    }


@document_router.put("/api/documents/{document_id}")
async def update_document(
    document_id: int,
    file: UploadFile,
    document_service: Annotated[
        DocumentKnowledgeService,
        Depends(get_document_knowledge_service),
    ],
    workspace_id: int = Form(...),
    visibility: int = Form(0),   # 可见性：0部门内（默认） 1公开
    authorization: str | None = Header(None),
):
    """
    更新文档：上传新版本文件，全量重建 Qdrant + ES 索引，并更新业务层元数据标题。
    """
    # ① 解析身份 + 目标文档当前部门（Java 权威）：更新不改变归属，chunk 标签必须=原部门；
    #    department_member 同时在此完成维护边界预检（仅本部门私有可更新）
    role, _ = await _resolve_identity(authorization)
    effective_workspace_id = await _resolve_target_workspace(authorization, role, document_id)

    # ② 提取新版本文本
    text, _ = await _extract_text(file)

    # ② 全量重建索引（新 chunks 先算好 → 删旧 → 写新，point id 幂等）
    chunk_count = await document_service.rebuild(
        file_content=text,
        document_id=document_id,
        workspace_id=effective_workspace_id,
        document_name=file.filename,
        visibility=visibility,
    )

    # ③ 更新业务层元数据标题与内容（success:false 也要抛错，避免"索引已更新但元数据没更新"被客户端当成成功）
    if authorization:
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                meta_resp = await client.put(
                    _build_meta_url(f"/api/document/{document_id}"),
                    json={"title": file.filename, "content": text, "visibility": visibility},
                    headers={"authorization": authorization},
                )
            _check_meta_success(meta_resp, "更新元数据")
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"更新业务层元数据失败：{e}")

    return {
        "document_id": document_id,
        "chunk_count": chunk_count,
        "filename": file.filename,
    }


@document_router.delete("/api/documents/{document_id}")
async def delete_document(
    document_id: int,
    document_service: Annotated[
        DocumentKnowledgeService,
        Depends(get_document_knowledge_service),
    ],
    authorization: str | None = Header(None),
):
    """
    删除文档：先删向量/关键词（双写删），再删业务层元数据。
    """
    # ① 解析身份 + 维护边界预检（保持"向量先删、元数据后删"原顺序——若反过来，删索引失败会留孤儿 chunk 泄露已删内容）
    role, _ = await _resolve_identity(authorization)
    await _resolve_target_workspace(authorization, role, document_id)

    # ② 先删向量（Qdrant + ES），失败会抛异常，元数据不动，可重试
    await document_service.delete(document_id)

    # ② 再删业务层元数据（success:false 也要抛错，避免"向量已删但元数据还在"被客户端当成成功）
    if authorization:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            meta_resp = await client.delete(
                _build_meta_url(f"/api/document/{document_id}"),
                headers={"authorization": authorization},
            )
        _check_meta_success(meta_resp, "删除元数据")

    return {"document_id": document_id, "deleted": True}
