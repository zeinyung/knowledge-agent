package com.knowledge.agent.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.baomidou.mybatisplus.core.conditions.update.UpdateWrapper;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.knowledge.agent.entity.Blog;
import com.knowledge.agent.entity.HitlProposal;
import com.knowledge.agent.mapper.HitlProposalMapper;
import com.knowledge.agent.service.IBlogService;
import com.knowledge.agent.service.IHitlProposalService;
import com.knowledge.agent.service.IVoucherOrderService;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import javax.annotation.Resource;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * HITL 提议实现：
 * - 确认时只认 proposalId，业务参数永远从 params_json 快照读取（防参数替换攻击）
 * - 懒过期：确认/取消时顺带把超时提议置 expired，不引入定时任务
 * - 确认阈值按操作类型分级：REFUND 需 2 次（L3 双确认），PUBLISH_BLOG 需 1 次（L2 单确认）
 */
@Service
public class HitlProposalServiceImpl extends ServiceImpl<HitlProposalMapper, HitlProposal>
        implements IHitlProposalService {

    private static final int EXPIRE_MINUTES = 5;

    /** 操作类型 → 需要的确认次数（L3=2 双确认 / L2=1 单确认） */
    private static final Map<String, Integer> CONFIRM_REQUIRED = Map.of(
            "REFUND", 2,
            "PUBLISH_BLOG", 1
    );

    private static final ObjectMapper MAPPER = new ObjectMapper();

    @Resource
    private IVoucherOrderService voucherOrderService;

    @Resource
    private IBlogService blogService;

    @Override
    public Long createProposal(Long userId, Long workspaceId, String operationType,
                               String paramsJson, String summary) {
        HitlProposal p = new HitlProposal();
        p.setUserId(userId);
        p.setWorkspaceId(workspaceId);
        p.setOperationType(operationType);
        p.setParamsJson(paramsJson);
        // summary 来自 LLM 拼接的标题等用户可控文本，超长截断防 Data truncation 500
        p.setSummary(summary != null && summary.length() > 255
                ? summary.substring(0, 252) + "..." : summary);
        p.setStatus("pending");
        p.setExpiresAt(LocalDateTime.now().plusMinutes(EXPIRE_MINUTES));
        p.setConfirmStep(0);
        p.setCreatedBy("agent");
        save(p);
        return p.getId();
    }

    @Override
    @Transactional(rollbackFor = Exception.class)
    public Map<String, Object> confirm(Long id, Long userId, Integer expectedStep) {
        Map<String, Object> result = new HashMap<>();
        HitlProposal p = getById(id);
        if (p == null) {
            return resultOf(result, "failed", 0, "提议不存在");
        }
        // 归属校验：只能确认自己的提议
        if (!p.getUserId().equals(userId)) {
            return resultOf(result, "failed", p.getConfirmStep(), "只能确认自己的操作");
        }
        int required = CONFIRM_REQUIRED.getOrDefault(p.getOperationType(), 1);
        if (expectedStep == null || expectedStep < 0 || expectedStep >= required) {
            return resultOf(result, "conflict", p.getConfirmStep(), "确认阶段无效，请刷新后重试");
        }
        // 懒过期：超时提议先置 expired
        if (expireIfOverdue(p)) {
            return resultOf(result, "expired", p.getConfirmStep(), "提议已过期，请重新发起");
        }
        if (!"pending".equals(p.getStatus())) {
            return resultOf(result, "conflict", p.getConfirmStep(), "提议状态已变化，请查询最新结果");
        }

        int nextStep = expectedStep + 1;
        boolean finalStep = nextStep == required;
        LocalDateTime now = LocalDateTime.now();
        // 将阶段检查与推进合成一条条件更新。最终阶段同时认领执行权，
        // 旧阶段的重发和两个并发请求都不能再增加 confirm_step。
        UpdateWrapper<HitlProposal> stageUpdate = new UpdateWrapper<HitlProposal>()
                .eq("id", id)
                .eq("user_id", userId)
                .eq("status", "pending")
                .eq("confirm_step", expectedStep)
                .gt("expires_at", now)
                .set("confirm_step", nextStep)
                .set("updated_at", now);
        if (finalStep) {
            stageUpdate.set("status", "confirmed");
        }
        // entity=null 不触发自动填充，因此 updated_at 显式赋值。
        boolean affected = update(null, stageUpdate);
        if (!affected) {
            // 同一事务中可能读到旧快照；由前端在本事务结束后通过详情接口回查。
            expireIfOverdue(p);
            return resultOf(result, "conflict", expectedStep, "提议状态已变化，请查询最新结果");
        }
        if (!finalStep) {
            return resultOf(result, "pending", nextStep, "第一次确认已成功，请再明确确认一次");
        }

        // 第二阶段的认领、订单更新和终态写入同事务提交；数据库异常必须向外传播以回滚。
        String executeMsg = execute(p, userId);
        boolean ok = "ok".equals(executeMsg);
        String terminalStatus = ok ? "executed" : "failed";
        String failureReason = ok ? null : executeMsg.substring(0, Math.min(executeMsg.length(), 500));
        boolean terminalUpdated = update(null, new UpdateWrapper<HitlProposal>()
                .eq("id", id)
                .eq("status", "confirmed")
                .eq("confirm_step", nextStep)
                .set("status", terminalStatus)
                .set("failure_reason", failureReason)
                .set("confirmed_by", String.valueOf(userId))
                .set("updated_at", LocalDateTime.now()));
        if (!terminalUpdated) {
            throw new IllegalStateException("提议终态写入失败");
        }
        return resultOf(result, terminalStatus, nextStep, executeMsg);
    }

    @Override
    public Map<String, Object> getStatusForUser(Long id, Long userId) {
        HitlProposal p = getById(id);
        if (p == null || !p.getUserId().equals(userId)) {
            return null;
        }
        Map<String, Object> status = new HashMap<>();
        status.put("id", p.getId());
        status.put("status", p.getStatus());
        status.put("confirmStep", p.getConfirmStep());
        status.put("operationType", p.getOperationType());
        status.put("summary", p.getSummary());
        status.put("failureReason", p.getFailureReason());
        return status;
    }

    @Override
    public void cancel(Long id, Long userId) {
        HitlProposal p = getById(id);
        if (p == null) {
            return;
        }
        if (!p.getUserId().equals(userId)) {
            throw new RuntimeException("只能取消自己的操作");
        }
        expireIfOverdue(p);
        // 原子取消：仅 pending 可取消，防与 confirm 竞争时用旧快照覆盖已提交的终态
        boolean affected = update(null, new UpdateWrapper<HitlProposal>()
                .eq("id", id)
                .eq("status", "pending")
                .set("updated_at", LocalDateTime.now())   // 同上：entity=null 不触发填充
                .set("status", "cancelled"));
        if (!affected) {
            throw new RuntimeException("当前状态不可取消");
        }
    }

    @Override
    public List<HitlProposal> listByUser(Long userId, String status) {
        QueryWrapper<HitlProposal> qw = new QueryWrapper<>();
        qw.eq("user_id", userId)
          .eq(status != null && !status.isEmpty(), "status", status)
          .orderByDesc("created_at");   // 表列名是 created_at（勿写成 create_time）
        return list(qw);
    }

    /**
     * 按快照执行写操作，返回 "ok" 或错误信息
     */
    private String execute(HitlProposal p, Long userId) {
        JsonNode params;
        try {
            params = MAPPER.readTree(p.getParamsJson());
        } catch (JsonProcessingException e) {
            return "参数快照格式错误";
        }
        if (params == null || !params.isObject()) {
            return "参数快照格式错误";
        }
        String op = p.getOperationType();
        if ("REFUND".equals(op)) {
            JsonNode orderId = params.get("order_id");
            if (orderId == null || !orderId.canConvertToLong()) {
                return "退款订单号无效";
            }
            String msg = voucherOrderService.refund(orderId.asLong(), userId);
            return "退款成功".equals(msg) ? "ok" : "退款失败：" + msg;
        }
        if ("PUBLISH_BLOG".equals(op)) {
            JsonNode shopId = params.get("shop_id");
            JsonNode title = params.get("title");
            JsonNode content = params.get("content");
            if (shopId == null || !shopId.canConvertToLong() || title == null || content == null) {
                return "点评参数无效";
            }
            Blog blog = new Blog();
            blog.setId(null);                        // 主键自增，防篡改
            blog.setShopId(shopId.asLong());
            blog.setTitle(title.asText());
            blog.setContent(content.asText());
            blog.setUserId(userId);                  // 作者取确认人登录态，不信任请求体
            blog.setImages("");
            blog.setLiked(0);
            blog.setComments(0);
            blog.setCreateTime(LocalDateTime.now());
            blog.setUpdateTime(LocalDateTime.now());
            if (!blogService.save(blog)) {
                return "点评保存失败";
            }
            return "ok";
        }
        return "未知操作类型：" + op;
    }

    /**
     * 懒过期：超时则原子置 expired（条件更新，防与 confirm 竞争覆盖终态），返回是否已过期
     */
    private boolean expireIfOverdue(HitlProposal p) {
        if ("pending".equals(p.getStatus()) && p.getExpiresAt() != null
                && !p.getExpiresAt().isAfter(LocalDateTime.now())) {
            return update(null, new UpdateWrapper<HitlProposal>()
                    .eq("id", p.getId())
                    .eq("status", "pending")
                    .set("updated_at", LocalDateTime.now())   // 同上：entity=null 不触发填充
                    .set("status", "expired"));
        }
        return false;
    }

    private Map<String, Object> resultOf(Map<String, Object> result, String status,
                                         int step, String message) {
        result.put("status", status);
        result.put("confirmStep", step);
        result.put("message", message);
        return result;
    }
}
