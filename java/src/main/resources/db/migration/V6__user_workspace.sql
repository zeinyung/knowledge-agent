-- 用户绑定部门（workspace）：服务端身份解析的数据基础
--
-- 背景：A2 方案"user 表加 role + workspace_id"只实现了 role，workspace 缺失，
--       user_workspace_id 一直由前端透传 → operator 可伪造 workspace 越权看其他部门文档
--       （security review CRITICAL：user_role 前端透传同属此类，由 /api/auth/me 服务端解析修复）。
-- 回填：存量用户默认 workspace 1（演示环境三用户均为部门1），新用户按创建时指定。
-- 回滚：DROP COLUMN workspace_id（需同时回退 Python 侧服务端身份解析逻辑）。
ALTER TABLE user ADD COLUMN workspace_id BIGINT NOT NULL DEFAULT 1 COMMENT '所属部门(workspace)' AFTER department;
