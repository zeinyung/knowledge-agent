"""
文档可见性过滤（口径 B：consumer 仅公开 / department_member 本部门+公开 / admin 全量）

设计要点：
- 单一事实源：recall_document（检索 filter 下推）与 check_permission（应用层第二道防线）
  共用本模块的同一套规则，避免两处过滤逻辑漂移（设计教训：检索层漏过滤时应用层必须能兜住）。
- 扩展性：新增角色或可见性级别只改本模块；repository 只负责把描述符翻译成存储方言
  （Qdrant / ES），不感知业务规则。
- 安全默认：未知/缺失角色按最严（consumer）口径处理——宁可少给，不可越权。
"""

from qdrant_client.models import FieldCondition, MatchValue

VISIBILITY_PRIVATE = 0
VISIBILITY_PUBLIC = 1

ROLE_ADMIN = "admin"
ROLE_DEPARTMENT_MEMBER = "department_member"
# 未知角色按最严（consumer）口径处理
_DEFAULT_ROLE = "consumer"


def normalize_role(role: str | None) -> str:
    return (role or _DEFAULT_ROLE).strip().lower()


class DocumentVisibilityFilter:
    """检索下推过滤描述符：repository 各自翻译成 Qdrant / ES 方言"""

    def __init__(
        self,
        qdrant_must: list | None = None,
        qdrant_should: list | None = None,
        qdrant_min_should: int = 0,
        es_filter: list | None = None,
        allow_all: bool = False,
    ):
        self.qdrant_must = qdrant_must or []
        self.qdrant_should = qdrant_should or []
        self.qdrant_min_should = qdrant_min_should
        self.es_filter = es_filter or []
        self.allow_all = allow_all  # admin 全量：repository 不附加任何过滤条件


def build_document_filter(role: str | None, workspace_id: int) -> DocumentVisibilityFilter:
    """按角色构建检索过滤条件（与 chunk_visible 同一套规则，两处不能各自为政）"""
    role = normalize_role(role)
    if role == ROLE_ADMIN:
        return DocumentVisibilityFilter(allow_all=True)

    if role == ROLE_DEPARTMENT_MEMBER:
        # 本部门 或 公开：二选一命中即可。
        # 注：workspace_id 为 None 时恒不命中本部门、仅公开可见——行为安全（fail-closed），
        #    正常流程下 /api/auth/me 解析成功必返回有效 workspaceId。
        return DocumentVisibilityFilter(
            qdrant_should=[
                FieldCondition(key="workspace_id", match=MatchValue(value=workspace_id)),
                FieldCondition(key="visibility", match=MatchValue(value=VISIBILITY_PUBLIC)),
            ],
            qdrant_min_should=1,
            es_filter=[
                {
                    "bool": {
                        "should": [
                            {"term": {"workspace_id": workspace_id}},
                            {"term": {"visibility": VISIBILITY_PUBLIC}},
                        ],
                        "minimum_should_match": 1,
                    }
                }
            ],
        )

    # consumer（及未知角色）：仅公开文档
    return DocumentVisibilityFilter(
        qdrant_must=[
            FieldCondition(key="visibility", match=MatchValue(value=VISIBILITY_PUBLIC))
        ],
        es_filter=[{"term": {"visibility": VISIBILITY_PUBLIC}}],
    )


def chunk_visible(chunk, role: str | None, workspace_id: int) -> bool:
    """应用层可见性判定（check_permission 用），与 build_document_filter 同一规则"""
    role = normalize_role(role)
    if role == ROLE_ADMIN:
        return True
    if role == ROLE_DEPARTMENT_MEMBER:
        return chunk.workspace_id == workspace_id or chunk.visibility == VISIBILITY_PUBLIC
    return chunk.visibility == VISIBILITY_PUBLIC
