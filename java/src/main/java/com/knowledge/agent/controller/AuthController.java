package com.knowledge.agent.controller;


import com.knowledge.agent.common.Result;
import com.knowledge.agent.dto.CreateUserDTO;
import com.knowledge.agent.dto.LoginDTO;
import com.knowledge.agent.dto.RegisterDTO;
import com.knowledge.agent.dto.ResetPasswordDTO;
import com.knowledge.agent.dto.SendCodeDTO;
import com.knowledge.agent.entity.User;
import com.knowledge.agent.mapper.UserMapper;
import com.knowledge.agent.service.IAuthService;
import com.knowledge.agent.util.SecurityUtil;
import com.knowledge.agent.vo.LoginVO;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import javax.validation.Valid;
import java.util.HashMap;
import java.util.Map;

@RestController
@RequestMapping("/api/auth")
public class AuthController {


    @Resource
    private IAuthService authService;

    @Resource
    private UserMapper userMapper;

    /**
     * 当前登录用户身份（role + workspaceId 服务端解析）：
     * Python Agent 层不持有 JWT secret，通过本接口把前端透传的 user_role/user_workspace_id
     * 覆盖为可信值，防止客户端伪造角色/部门越权读取文档（security review CRITICAL）。
     */
    @GetMapping("/me")
    public Result me() {
        Long userId = SecurityUtil.getCurrentUserId();
        if (userId == null) {
            return Result.fail("未登录");
        }
        User user = userMapper.selectById(userId);
        Map<String, Object> data = new HashMap<>();
        data.put("userId", userId);
        data.put("role", SecurityUtil.getCurrentRole());
        data.put("workspaceId", user != null ? user.getWorkspaceId() : null);
        return Result.ok(data);
    }

    @PostMapping("/login")
    public Result  login(@Valid @RequestBody LoginDTO loginDTO) {
        try {
            LoginVO result = authService.login(loginDTO.getUsername(), loginDTO.getPassword());
            return Result.ok(result);

        } catch (RuntimeException e) {
            // 不把原始异常细节回给客户端（防信息泄露），只返回通用提示
            return Result.fail("用户名或密码错误");
        }
    }

    /**
     * 发送验证码（消费者手机号注册）
     */
    @PostMapping("/send-code")
    public Result sendCode(@Valid @RequestBody SendCodeDTO sendCodeDTO) {
        try {
            authService.sendCode(sendCodeDTO.getPhone());
            return Result.ok("验证码已发送（演示环境：查看服务日志获取）");
        } catch (RuntimeException e) {
            return Result.fail("发送失败");
        }
    }

    /**
     * 消费者手机号注册（验证码校验，默认 consumer 角色）
     */
    @PostMapping("/register")
    public Result register(@Valid @RequestBody RegisterDTO registerDTO) {
        try {
            authService.register(registerDTO);
            return Result.ok("注册成功，请登录");
        } catch (RuntimeException e) {
            return Result.fail("注册失败");
        }
    }

    /**
     * 管理员分配账号（department_member/admin）
     */
    @PostMapping("/create-user")
    public Result createUser(@Valid @RequestBody CreateUserDTO createUserDTO) {
        try {
            authService.createUser(createUserDTO);
            return Result.ok("账号创建成功");
        } catch (RuntimeException e) {
            return Result.fail("创建失败");
        }
    }

    /**
     * 管理员重置任意用户密码（遗忘/初始化账号）
     */
    @PostMapping("/reset-password")
    public Result resetPassword(@Valid @RequestBody ResetPasswordDTO resetPasswordDTO) {
        if (!"admin".equals(SecurityUtil.getCurrentRole())) {
            return Result.fail("无权限");
        }
        try {
            authService.resetPassword(resetPasswordDTO.getUsername(), resetPasswordDTO.getNewPassword());
            return Result.ok("密码已重置");
        } catch (RuntimeException e) {
            return Result.fail(e.getMessage());
        }
    }

}
