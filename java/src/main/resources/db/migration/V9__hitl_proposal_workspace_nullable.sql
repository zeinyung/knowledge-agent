-- hitl_proposal.workspace_id 放开可空 + 注释语义澄清
--
-- 背景（决策：workspaceId 是审计字段、不是权限边界，见 审查结果.md P15）：
--   · 写操作的权限边界是【订单归属】—— VoucherOrderServiceImpl.refund:191 的
--     order.getUserId().equals(userId)；与角色、与 workspace 均无关。
--   · workspace 只服务【文档可见性】—— document_visibility.build_document_filter
--     （admin 全量 / consumer 公开 / department_member 本部门+公开）。
--   · 故提议上的 workspace_id 只是"提议人当时的归属上下文"：department_member 记部门 id，
--     admin/consumer 无部门 → 应为 NULL。
--   V3 写成 NOT NULL DEFAULT 1，会把 admin/consumer 的提议静默记到部门 1 名下 → 审计失真
--   （不是写越权：退款的归属校验与 workspace 无关）。
-- 注意：MODIFY COLUMN 不写 COMMENT 会清空原注释（V3 的 '部门维度' 会丢），故此处显式重写。
-- 回滚：ALTER TABLE hitl_proposal MODIFY COLUMN workspace_id BIGINT NOT NULL DEFAULT 1
--       COMMENT '部门维度'（需先确认无 NULL 行，否则回滚失败）。

ALTER TABLE hitl_proposal MODIFY COLUMN workspace_id BIGINT NULL
  COMMENT '提议人归属上下文（审计字段）；department_member=部门id，admin/consumer=NULL';
