package com.knowledge.agent.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Pattern;
import javax.validation.constraints.Size;

/**
 * 消费者手机号注册：验证码方式（参考本地生活平台 C 端注册模式）
 */
@Data
public class RegisterDTO {

    @NotBlank(message = "手机号不能为空")
    @Pattern(regexp = "^1[3-9]\\d{9}$", message = "手机号格式不正确")
    private String phone;

    @NotBlank(message = "验证码不能为空")
    private String code;

    @NotBlank(message = "密码不能为空")
    @Size(max = 72, message = "密码最长 72 字符")
    private String password;

    /** 真实姓名（可选） */
    private String realName;

    /** 部门/区域（可选，用于 workspace 数据范围） */
    private String department;
}
