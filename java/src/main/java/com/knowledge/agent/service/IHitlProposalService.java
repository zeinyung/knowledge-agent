package com.knowledge.agent.service;

import com.baomidou.mybatisplus.extension.service.IService;
import com.knowledge.agent.entity.HitlProposal;

import java.util.List;
import java.util.Map;

/**
 * HITL 写操作提议服务：AI 提议 → 用户确认 → 系统执行
 */
public interface IHitlProposalService extends IService<HitlProposal> {

    /**
     * 创建提议（AI 提议落库），返回 proposalId
     */
    Long createProposal(Long userId, Long workspaceId, String operationType, String paramsJson, String summary);

    /**
     * 确认提议：仅当确认进度等于 expectedStep 时推进，
     * 达到阈值（REFUND=2 / PUBLISH_BLOG=1）时同步执行写操作。
     * 返回 {status, confirmStep, message}
     */
    Map<String, Object> confirm(Long id, Long userId, Integer expectedStep);

    /** 查询归属于当前用户的提议状态；不存在或不属于当前用户时返回 null。 */
    Map<String, Object> getStatusForUser(Long id, Long userId);

    /**
     * 取消提议（仅 pending 可取消）
     */
    void cancel(Long id, Long userId);

    /**
     * 当前用户提议列表，status 为空查全部
     */
    List<HitlProposal> listByUser(Long userId, String status);
}
