-- 文档可见性（口径 B：consumer 仅公开 / operator 本部门+公开 / admin 全量）
--
-- 背景：A2 方案矩阵"文档问答：consumer 可看公开政策"，但原实现只有 workspace 维度，
--      consumer 按自己的 workspace 过滤，与"消费者看公开政策"的产品口径不一致。
--      新增 visibility 标记：0=部门内（默认，仅本 workspace 员工可见），1=公开（所有 consumer 可见）。
-- 说明：visibility 由 admin 上传时选择，随 document 元数据落库；
--      Python 侧冗余到 chunk（Qdrant payload / ES 文档），检索阶段按角色下推过滤，
--      check_permission 作为应用层第二道防线（见 document_visibility.py，单一事实源）。
-- 回滚：DROP COLUMN visibility（需先确认 Python 检索侧回退为纯 workspace 过滤）。
ALTER TABLE document ADD COLUMN visibility TINYINT NOT NULL DEFAULT 0 COMMENT '可见性: 0部门内 1公开' AFTER workspace_id;
