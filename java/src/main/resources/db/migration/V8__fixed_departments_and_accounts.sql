-- 部门固定 3 个（运营部/数据与合规部/客服部）+ user.workspace_id 可空 + 账号收敛
--
-- 背景（决策：部门固定 + department_member，见状态文件 9-02 增量 3）：
--   V7 的 5=运维1/6=运维客服1 是演示用临时部门，1-4（华东区/华南区/HR/研发）还带历史
--   双重编码脏名。业务收敛为固定 3 部门 id 1/2/3。
--   operator 角色更名 department_member；存量 operator 账号与测试 consumer 一并清理，
--   新环境不预置用户。
--   admin（全量）与 consumer（外部只读公开）不属任何部门 → workspace_id 改可空。
-- 前置：document 表已清空（Python 双删 11-18），document_ibfk_1 无引用；user_role 骨架表空。
-- 回滚：workspace 插回原 6 行 + ALTER 回 NOT NULL DEFAULT 1 + 恢复被删账号（见 git 历史）。

-- ① 重置部门为固定 3 个（id=1/2/3，自增归位）
DELETE FROM workspace;
ALTER TABLE workspace AUTO_INCREMENT = 1;
INSERT INTO workspace (name) VALUES ('运营部'), ('数据与合规部'), ('客服部');

-- ② workspace_id 可空：admin/consumer 不属部门（department_member 必填由 service 层校验）
ALTER TABLE user MODIFY COLUMN workspace_id BIGINT NULL
  COMMENT '所属部门(workspace)；department_member 必填，admin/consumer 为 NULL' AFTER department;

-- ③ 账号收敛：删 operator 角色（已更名 department_member）与测试 consumer
DELETE FROM user WHERE role = 'operator';


-- ④ admin / consumer1 部门置空
UPDATE user SET workspace_id = NULL WHERE username IN ('admin', 'consumer1');
