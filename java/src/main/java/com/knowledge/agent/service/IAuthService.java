package com.knowledge.agent.service;

import com.knowledge.agent.dto.CreateUserDTO;
import com.knowledge.agent.dto.RegisterDTO;
import com.knowledge.agent.vo.LoginVO;

public interface IAuthService {

    /**
     * 登录：验证用户名密码 → 签发 JWT Token
     */
    LoginVO login(String username, String password);

    /**
     * 发送验证码（消费者手机号注册用）
     */
    void sendCode(String phone);

    /**
     * 消费者手机号注册（验证码校验，默认 consumer 角色）
     */
    void register(RegisterDTO registerDTO);

    /**
     * 管理员分配账号（department_member/admin；department_member 必须指定部门）
     */
    void createUser(CreateUserDTO createUserDTO);

    /**
     * 管理员重置任意用户密码（遗忘/初始化账号）
     */
    void resetPassword(String username, String newPassword);
}
