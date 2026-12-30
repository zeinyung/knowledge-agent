package com.knowledge.agent.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.knowledge.agent.entity.Document;
import com.knowledge.agent.mapper.DocumentMapper;
import com.knowledge.agent.service.IDocumentService;
import org.springframework.stereotype.Service;
import java.time.LocalDateTime;
import java.time.LocalDate;
import java.time.format.DateTimeParseException;
import java.util.List;

@Service
public class DocumentServiceImpl extends ServiceImpl<DocumentMapper, Document> implements IDocumentService {

    @Override
    public Long createDocument(String name, String content, String fileType, Long workspaceId, Integer visibility) {
        Document doc = new Document();
        doc.setTitle(name);
        doc.setContent(content);
        doc.setFileType(fileType);
        doc.setWorkspaceId(workspaceId);
        // visibility 缺省按部门内（0）处理，与 V5 迁移 DEFAULT 0 一致
        doc.setVisibility(visibility != null ? visibility : 0);
        save(doc);
        return doc.getId();
    }

    @Override
    public List<Document> listDocuments(Long workspaceId) {
        // 注意：不用 lambdaQuery()（Java 21 反射 java.lang.invoke 会报 InaccessibleObjectException）
        QueryWrapper<Document> qw = new QueryWrapper<>();
        qw.eq(workspaceId != null, "workspace_id", workspaceId)
          .orderByDesc("created_at");
        return list(qw);
    }

    @Override
    public List<Document> listDocumentOverview(String userRole, Long userWorkspaceId, Long workspaceIdParam,
                                               String startDate, String endDate) {
        // 口径 B（document_visibility.py 单一事实源的 Java 侧对齐）：
        //   consumer → 仅公开（visibility=1）；department_member → 本部门 OR 公开；admin → 全量（可用参数过滤）
        QueryWrapper<Document> qw = new QueryWrapper<>();
        if ("department_member".equals(userRole)) {
            qw.and(w -> w.eq("workspace_id", userWorkspaceId).or().eq("visibility", 1));
        } else if (!"admin".equals(userRole)) {
            // consumer 及未知角色：仅公开（fail-closed 最严）
            qw.eq("visibility", 1);
        } else {
            // admin：全量，可选按客户端 workspaceId 参数过滤
            qw.eq(workspaceIdParam != null, "workspace_id", workspaceIdParam);
        }
        qw.ge(startDate != null, "created_at", parseDate(startDate, true))
          .le(endDate != null, "created_at", parseDate(endDate, false))
          .orderByDesc("created_at");
        return list(qw);
    }

    /**
     * yyyy-MM-dd → LocalDateTime：startDate 取当天 00:00:00，endDate 取当天 23:59:59
     * 解析失败返回 null（该条件不生效），不抛异常
     */
    private LocalDateTime parseDate(String s, boolean startOfDay) {
        if (s == null || s.isBlank()) {
            return null;
        }
        try {
            LocalDate d = LocalDate.parse(s);
            return startOfDay ? d.atStartOfDay() : d.atTime(23, 59, 59);
        } catch (DateTimeParseException e) {
            return null;
        }
    }

    @Override
    public void updateDocument(Long id, String title, String content, Integer visibility) {
        Document doc = new Document();
        doc.setId(id);
        doc.setTitle(title);
        doc.setContent(content);
        // visibility 非空时更新（MyBatis-Plus 默认忽略 null 字段，不影响既有可见性）
        doc.setVisibility(visibility);
        updateById(doc);
    }
}
