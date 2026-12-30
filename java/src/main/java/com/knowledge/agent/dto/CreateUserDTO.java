package com.knowledge.agent.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Pattern;
import javax.validation.constraints.Size;

/**
 * 管理员分配账号（department_member/admin）
 */
@Data
public class CreateUserDTO {

    @NotBlank(message = "用户名不能为空")
    @Size(max = 64, message = "用户名最长 64 字符")
    private String username;

    @NotBlank(message = "密码不能为空")
    @Size(max = 72, message = "密码最长 72 字符")
    private String password;

    /** 真实姓名（可选） */
    private String realName;

    /**
     * 所属部门（workspace id）：department_member 必填（service 层校验存在性）；
     * admin 不属于任何部门，传 null。部门唯一事实源 = workspace 表（决策文档 §4）。
     */
    private Long workspaceId;

    /**
     * 部门/区域文本（弃用，不再写入）：历史前端遗留字段，保留仅为兼容旧调用方。
     * 新逻辑一律以 workspaceId 为准。
     */
    @Deprecated
    private String department;

    @NotBlank(message = "角色不能为空")
    @Pattern(regexp = "department_member|admin", message = "角色只能是 department_member 或 admin")
    private String role;
}
