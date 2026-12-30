package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.HitlProposal;
import com.knowledge.agent.entity.User;
import com.knowledge.agent.mapper.UserMapper;
import com.knowledge.agent.service.IHitlProposalService;
import com.knowledge.agent.util.SecurityUtil;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import java.util.List;
import java.util.Map;

/**
 * HITL 写操作确认接口（任意登录用户，userId 一律取登录态）：
 * - POST /api/hitl/proposals             AI 层创建提议（Python 带用户 token 调用）
 * - POST /api/hitl/proposals/{id}/confirm 用户确认（请求体带 expectedStep，业务参数走快照）
 * - POST /api/hitl/proposals/{id}/cancel  用户取消
 * - GET  /api/hitl/proposals             当前用户的提议列表（前端轮询 pending 渲染确认卡片）
 * - GET  /api/hitl/proposals/{id}        当前用户的单条提议状态
 */
@RestController
@RequestMapping("/api/hitl")
public class HitlController {

    @Resource
    private IHitlProposalService hitlProposalService;

    @Resource
    private UserMapper userMapper;

    /**
     * 创建提议：Python Agent 调用（携带用户 token）。userId 与 workspaceId 均取服务端可信来源，
     * 不信任请求体（body.workspaceId 仅接收、被忽略，避免旧客户端 400）。
     */
    @PostMapping("/proposals")
    public Result create(@RequestBody HitlProposal body) {
        Long userId = SecurityUtil.getCurrentUserId();
        User user = userMapper.selectById(userId);
        if (user == null) {
            return Result.fail("用户不存在，操作已取消");
        }
        // workspaceId 是【审计字段】（提议人当时的归属上下文），不是权限边界：
        //   · 写操作的边界是【订单归属】—— VoucherOrderServiceImpl.refund:191 的
        //     order.getUserId().equals(userId)，与角色、与 workspace 都无关；
        //   · workspace 本身只服务【文档可见性】—— document_visibility.build_document_filter。
        // department_member 必有值；admin/consumer 合法为 null（User.java:29-31）。
        // 故不再兜底 1L、也不对 null 做 fail-closed —— 那会挡住 admin/consumer 退自己的订单。
        Long id = hitlProposalService.createProposal(
                userId,
                user.getWorkspaceId(),
                body.getOperationType(),
                body.getParamsJson(),
                body.getSummary());
        return Result.ok(id);
    }

    /**
     * 确认提议：达到确认阈值后同步执行写操作
     */
    @PostMapping("/proposals/{id}/confirm")
    public Result confirm(@PathVariable("id") Long id,
                          @RequestBody(required = false) ConfirmRequest body) {
        if (body == null || body.getExpectedStep() == null) {
            return Result.fail("缺少 expectedStep，请刷新提议状态后重试");
        }
        Long userId = SecurityUtil.getCurrentUserId();
        Map<String, Object> r = hitlProposalService.confirm(id, userId, body.getExpectedStep());
        return "failed".equals(r.get("status")) || "conflict".equals(r.get("status"))
                ? Result.fail((String) r.get("message")) : Result.ok(r);
    }

    @GetMapping("/proposals/{id}")
    public Result getStatus(@PathVariable("id") Long id) {
        Map<String, Object> status = hitlProposalService.getStatusForUser(
                id, SecurityUtil.getCurrentUserId());
        return status == null ? Result.fail("提议不存在或无权查看") : Result.ok(status);
    }

    /**
     * 取消提议
     */
    @PostMapping("/proposals/{id}/cancel")
    public Result cancel(@PathVariable("id") Long id) {
        Long userId = SecurityUtil.getCurrentUserId();
        try {
            hitlProposalService.cancel(id, userId);
            return Result.ok();
        } catch (RuntimeException e) {
            return Result.fail(e.getMessage());
        }
    }

    /**
     * 当前用户的提议列表（前端轮询 status=pending 渲染确认按钮）
     */
    @GetMapping("/proposals")
    public Result list(@RequestParam(required = false) String status) {
        Long userId = SecurityUtil.getCurrentUserId();
        List<HitlProposal> list = hitlProposalService.listByUser(userId, status);
        return Result.ok(list);
    }

    public static class ConfirmRequest {
        private Integer expectedStep;

        public Integer getExpectedStep() {
            return expectedStep;
        }

        public void setExpectedStep(Integer expectedStep) {
            this.expectedStep = expectedStep;
        }
    }
}
