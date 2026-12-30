-- HITL 写操作提议表：AI 提议 → 用户确认 → 系统执行
-- 设计要点：
-- 1. params_json 是参数快照：确认接口只认 proposal id，业务参数永远从快照读（防参数替换攻击）
-- 2. confirm_step 承载双确认：REFUND 需 2 次 confirm，PUBLISH_BLOG 需 1 次
-- 3. status 状态机：pending -> confirmed -> executed / cancelled / expired / failed
CREATE TABLE IF NOT EXISTS `hitl_proposal` (
  `id`             BIGINT AUTO_INCREMENT PRIMARY KEY COMMENT '提议ID',
  `user_id`        BIGINT       NOT NULL COMMENT '归属用户：只能确认自己的提议',
  `workspace_id`   BIGINT       NOT NULL DEFAULT 1 COMMENT '部门维度',
  `operation_type` VARCHAR(32)  NOT NULL COMMENT '操作类型：REFUND / PUBLISH_BLOG',
  `params_json`    TEXT         NOT NULL COMMENT '参数快照：确认后按此执行，不再信任前端传入参数',
  `summary`        VARCHAR(255) NOT NULL COMMENT '人话摘要：确认卡片展示用',
  `status`         VARCHAR(16)  NOT NULL DEFAULT 'pending' COMMENT 'pending/confirmed/executed/cancelled/expired/failed',
  `expires_at`     DATETIME     NOT NULL COMMENT '过期时间：默认创建后5分钟',
  `confirm_step`   INT          NOT NULL DEFAULT 0 COMMENT '确认进度：达到阈值才置confirmed',
  `created_by`     VARCHAR(32)  DEFAULT 'agent' COMMENT '提议人：agent/用户',
  `confirmed_by`   VARCHAR(32)  DEFAULT NULL COMMENT '确认人（登录用户名），机器可审计',
  `created_at`     DATETIME     DEFAULT CURRENT_TIMESTAMP,
  `updated_at`     DATETIME     DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY `idx_user_status` (`user_id`, `status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='HITL 写操作提议';
