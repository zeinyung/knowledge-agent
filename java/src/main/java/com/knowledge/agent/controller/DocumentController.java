package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.Document;
import com.knowledge.agent.entity.User;
import com.knowledge.agent.mapper.UserMapper;
import com.knowledge.agent.service.IDocumentService;
import com.knowledge.agent.util.SecurityUtil;
import org.springframework.web.bind.annotation.*;

import javax.annotation.Resource;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * 文档元数据接口：
 * - POST /api/document        知识库上传管线落元数据（Python 服务端调用；admin 任意部门 / department_member 强制本部门）
 * - GET  /api/document/list   管理列表（仅 admin）
 * - GET  /api/document/overview   只读视图（消费者/department_member/admin 按角色×可见性过滤）
 * - PUT  /api/document/{id}   更新元数据（admin 任意；department_member 仅自己部门的私有文档）
 * - DELETE /api/document/{id} 删除元数据（同 PUT 边界）
 *
 * 越权收口：Python 不持有 JWT secret，身份/部门一律由本层服务端解析（SecurityUtil + userMapper），
 * 请求体/表单里的 workspace_id 仅 admin 生效；department_member 强制归属自己的部门（决策文档 §4 双层强制）。
 */
@RestController
@RequestMapping("/api/document")
public class DocumentController {

    @Resource
    private IDocumentService documentService;

    @Resource
    private UserMapper userMapper;

    @PostMapping
    public Result create(@RequestBody Document doc) {
        String role = SecurityUtil.getCurrentRole();
        if (!"admin".equals(role) && !"department_member".equals(role)) {
            return Result.fail("无权限");
        }
        if (!isValidVisibility(doc.getVisibility())) {
            return Result.fail("visibility 只能是 0（部门内）或 1（公开）");
        }
        // 非 admin 强制归属自己的部门：前端/调用方伪造 workspace_id 一律覆盖，防跨部门投递
        Long effectiveWorkspaceId = doc.getWorkspaceId();
        if (!"admin".equals(role)) {
            effectiveWorkspaceId = resolveUserWorkspaceId(SecurityUtil.getCurrentUserId());
            if (effectiveWorkspaceId == null) {
                return Result.fail("无法解析所属部门");
            }
        } else if (effectiveWorkspaceId == null) {
            // admin 未选部门：防呆（document.workspace_id NOT NULL，直接落库会 500）
            return Result.fail("请选择归属部门");
        }
        Long id = documentService.createDocument(
                doc.getTitle(), doc.getContent(), doc.getFileType(), effectiveWorkspaceId, doc.getVisibility());
        // 返回实际落库的部门与可见性：Python 写 chunk 冗余标签时必须对齐，否则检索下推会按伪造值放行（一致性缝隙）
        Map<String, Object> data = new HashMap<>();
        data.put("id", id);
        data.put("workspaceId", effectiveWorkspaceId);
        data.put("visibility", doc.getVisibility() != null ? doc.getVisibility() : 0);
        return Result.ok(data);
    }

    @GetMapping("/list")
    public Result list(@RequestParam(required = false) Long workspaceId) {
        // 管理列表仅 admin（department_member 用 overview 只读视图管理自己的文档）
        String role = SecurityUtil.getCurrentRole();
        if (!"admin".equals(role)) {
            return Result.fail("无权限");
        }
        List<Document> docs = documentService.listDocuments(workspaceId);
        return Result.ok(docs);
    }

    /**
     * 消费者只读视图（AI 助手 list_documents 工具调用）：
     * 任意登录用户可查，按角色×可见性过滤（口径 B，independent review 修正），返回脱敏字段（不含 content 全文）
     */
    @GetMapping("/overview")
    public Result overview(
            @RequestParam(required = false) Long workspaceId,
            @RequestParam(required = false) String startDate,
            @RequestParam(required = false) String endDate) {
        // 角色/部门从服务端解析（不信任客户端枚举越权）；仅 admin 的 workspaceId 参数生效
        String role = SecurityUtil.getCurrentRole();
        Long userId = SecurityUtil.getCurrentUserId();
        Long userWorkspaceId = userId != null ? resolveUserWorkspaceId(userId) : null;
        List<Document> docs = documentService.listDocumentOverview(
                role, userWorkspaceId, workspaceId, startDate, endDate);
        // 脱敏：文档全文不暴露给消费者（知识库内容通过 AI 问答获取）
        docs.forEach(doc -> doc.setContent(null));
        return Result.ok(docs);
    }

    @PutMapping("/{id}")
    public Result update(@PathVariable Long id, @RequestBody Document doc) {
        String role = SecurityUtil.getCurrentRole();
        if (!isValidVisibility(doc.getVisibility())) {
            return Result.fail("visibility 只能是 0（部门内）或 1（公开）");
        }
        if ("admin".equals(role)) {
            documentService.updateDocument(id, doc.getTitle(), doc.getContent(), doc.getVisibility());
            return Result.ok();
        }
        if ("department_member".equals(role) && canMaintain(id)) {
            documentService.updateDocument(id, doc.getTitle(), doc.getContent(), doc.getVisibility());
            return Result.ok();
        }
        return Result.fail("无权限");
    }

    @DeleteMapping("/{id}")
    public Result delete(@PathVariable Long id) {
        String role = SecurityUtil.getCurrentRole();
        if ("admin".equals(role)) {
            documentService.removeById(id);
            return Result.ok();
        }
        if ("department_member".equals(role) && canMaintain(id)) {
            documentService.removeById(id);
            return Result.ok();
        }
        return Result.fail("无权限");
    }

    /**
     * department_member 文档维护边界：仅能更新/删除【自己部门 + 非公开】的文档。
     * 公开文档影响全员、document 无 created_by 无法证明"我上传的"，保守起见 department_member 一律不可动。
     */
    private boolean canMaintain(Long documentId) {
        Document target = documentService.getById(documentId);
        if (target == null) {
            return false;
        }
        if (target.getVisibility() != null && target.getVisibility() == 1) {
            return false;
        }
        Long myWorkspaceId = resolveUserWorkspaceId(SecurityUtil.getCurrentUserId());
        return myWorkspaceId != null && Objects.equals(myWorkspaceId, target.getWorkspaceId());
    }

    private Long resolveUserWorkspaceId(Long userId) {
        if (userId == null) {
            return null;
        }
        User user = userMapper.selectById(userId);
        return user != null ? user.getWorkspaceId() : null;
    }

    private boolean isValidVisibility(Integer visibility) {
        return visibility == null || visibility == 0 || visibility == 1;
    }
}
