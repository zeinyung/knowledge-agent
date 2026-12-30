-- 用户名唯一：注册并发兜底（DDL 留痕，需手动执行一次；项目未引入 Flyway）
ALTER TABLE user ADD UNIQUE KEY uk_username (username);
