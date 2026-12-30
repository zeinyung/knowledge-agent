package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.mapper.WorkspaceMapper;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;

/**
 * 部门（workspace）字典接口：
 * - GET /api/workspace/list  部门列表（id+name，登录即可访问）
 *
 * 用途：上传文档的"部门"下拉、账号管理的部门下拉、文档列表分组名显示。
 * 部门是权限模型的唯一事实源（决策文档 §4），UI 一律读本接口，禁止手输数字 id。
 */
@RestController
@RequestMapping("/api/workspace")
public class WorkspaceController {

    @Resource
    private WorkspaceMapper workspaceMapper;

    @GetMapping("/list")
    public Result list() {
        // 部门名低敏（内部协作单位），登录用户即可读取；越权边界由各业务接口按角色强制
        return Result.ok(workspaceMapper.selectList(null));
    }
}
