package com.knowledge.agent.service;

import com.baomidou.mybatisplus.extension.service.IService;
import com.knowledge.agent.entity.Document;

import java.util.List;

/**
 * 文档元数据服务：Python 知识库构建时落库，前端管理员做列表/更新/删除
 */
public interface IDocumentService extends IService<Document> {

    /**
     * Python 上传管线落元数据，返回自增 id
     */
    Long createDocument(String name, String content, String fileType, Long workspaceId, Integer visibility);

    /**
     * 按部门（workspace）过滤列表，workspaceId 为空查全部
     */
    List<Document> listDocuments(Long workspaceId);

    /**
     * 文档只读视图（AI 助手 list_documents 工具调用）：按角色×可见性过滤（口径 B）
     * @param userRole 当前登录角色（consumer/operator/admin）
     * @param userWorkspaceId 当前登录用户所属部门
     * @param workspaceIdParam 客户端传参的部门过滤（仅 admin 生效，其余角色忽略——不信任客户端越权枚举）
     * @param startDate/endDate yyyy-MM-dd，为空表示不限制
     */
    List<Document> listDocumentOverview(String userRole, Long userWorkspaceId, Long workspaceIdParam,
                                        String startDate, String endDate);

    /**
     * 更新文档标题与内容（新版本上传后由 Python 调用）；visibility 非空时一并更新
     */
    void updateDocument(Long id, String title, String content, Integer visibility);
}
