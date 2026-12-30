-- 一人一单数据库兜底：用户+券唯一（DDL 留痕，需手动在目标库执行一次；项目未引入 Flyway）
ALTER TABLE tb_voucher_order ADD UNIQUE KEY uk_user_voucher (user_id, voucher_id);
