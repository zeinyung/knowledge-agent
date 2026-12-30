-- 部门数据源统一：把账号的自由文本部门落成 workspace 行，并回填 user.workspace_id
--
-- 背景：账号管理页 department 是自由文本（运维1/运维客服1），权限模型的部门键是
--       workspace_id → 部门双轨，新建账号 workspace_id 走默认 1（operation3/4 均为 1），
--       上传选部门/部门隔离无意义。本迁移把两个运营账号的部门挂到 workspace 表
--       （唯一事实源），后续上传/建号全部读 workspace。
-- 回填：仅 operation3/operation4（按 username 精确匹配，不扫全表避免误伤历史数据）。
-- 回滚：DELETE 新插入的两行 + 回退两个账号 workspace_id = 1（需确认无文档引用新 id）。
INSERT INTO workspace (name) VALUES ('运维1'), ('运维客服1');

UPDATE user u
JOIN workspace w ON w.name = '运维1'
SET u.workspace_id = w.id
WHERE u.username = 'operation3';

UPDATE user u
JOIN workspace w ON w.name = '运维客服1'
SET u.workspace_id = w.id
WHERE u.username = 'operation4';
