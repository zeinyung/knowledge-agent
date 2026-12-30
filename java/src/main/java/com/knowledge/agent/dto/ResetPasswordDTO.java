package com.knowledge.agent.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Size;

/**
 * 管理员重置用户密码请求体（账号管理：遗忘密码/初始化账号）
 */
@Data
public class ResetPasswordDTO {

    @NotBlank(message = "用户名不能为空")
    private String username;

    @NotBlank(message = "新密码不能为空")
    @Size(max = 72, message = "密码最长 72 字符")
    private String newPassword;
}
