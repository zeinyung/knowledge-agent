package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.FieldFill;
import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * HITL 写操作提议：AI 提议 → 用户确认 → 系统执行
 * paramsJson 为参数快照，确认后按快照执行，不信任前端二次传参
 */
@Data
@TableName("hitl_proposal")
public class HitlProposal {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 归属用户（只能确认自己的提议） */
    @TableField("user_id")
    private Long userId;

    /** 部门维度 */
    @TableField("workspace_id")
    private Long workspaceId;

    /** 操作类型：REFUND / PUBLISH_BLOG */
    @TableField("operation_type")
    private String operationType;

    /** 参数快照 JSON：确认后执行的唯一依据 */
    @TableField("params_json")
    private String paramsJson;

    /** 人话摘要：确认卡片展示 */
    private String summary;

    /** 状态：pending/confirmed/executed/cancelled/expired/failed */
    private String status;

    /** 过期时间 */
    @TableField("expires_at")
    private LocalDateTime expiresAt;

    /** 确认进度：REFUND 需 2，PUBLISH_BLOG 需 1 */
    @TableField("confirm_step")
    private Integer confirmStep;

    /** 提议人：agent */
    @TableField("created_by")
    private String createdBy;

    /** 确认人（登录用户名），机器可审计 */
    @TableField("confirmed_by")
    private String confirmedBy;

    /** 终态失败原因，供结果不明时查询。 */
    @TableField("failure_reason")
    private String failureReason;

    @TableField(value = "created_at", fill = FieldFill.INSERT)
    private LocalDateTime createdAt;

    @TableField(value = "updated_at", fill = FieldFill.INSERT_UPDATE)
    private LocalDateTime updatedAt;
}
