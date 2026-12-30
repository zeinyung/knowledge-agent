-- 秒杀订单专属"一人一单"：普通券放开为一人可购多张
--
-- 背景：V1 的 uk_user_voucher (user_id, voucher_id) 是全表唯一索引，把秒杀的
--       "一人一单"兜底误伤到了普通券：同一用户重复购买同一张普通券（含退款后）
--       直接撞索引抛 DuplicateKeyException，而 buyVoucher 未捕获 → 500
--       （2026-09-01 线上复现：admin 重复购买 voucher 13）。
--
-- 机制：MySQL 唯一索引的 NULL 不参与约束（多个 NULL 可共存）。
--       - 生成列 seckill_lock：秒杀订单(order_type=1) → 1，参与唯一约束；
--       - 普通订单(order_type=0)  → NULL，不参与约束（每行 NULL 互不冲突）。
--       结果：(user_id, voucher_id, seckill_lock) 只约束秒杀订单一人一单，普通券放开。
--
-- 顺序说明（独立 review 修正）：先 ADD 新索引、后 DROP 旧索引——旧索引（全表唯一）
--       是新索引（秒杀单唯一）的超集，旧索引存在时新索引必建成功，全程有唯一兜底；
--       若先 DROP，存量存在重复秒杀单时 ADD 会失败且旧索引已删（无兜底中间态）。
--       DROP 用 information_schema 防御索引不存在的库（MySQL 8.0 的 DROP INDEX 不支持 IF EXISTS）。
--
-- 扩展性说明：若未来需要"退款后可重新购买"，可在本机制上演进（如让 seckill_lock
--       参与状态位），或在订单量增大时拆秒杀订单表（见技术决策文档 §2）。
--
-- 回滚：若需退回 V1 语义，先确认无重复 (user_id, voucher_id) 组合，再
--       DROP INDEX uk_seckill_one; ADD UNIQUE INDEX uk_user_voucher (user_id, voucher_id);
--       （本迁移由 Flyway 管理，历史已执行版本不会被重跑）

-- 1) 订单类型列（应用写入：buyVoucher=0 / seckillVoucher=1）
ALTER TABLE tb_voucher_order ADD COLUMN order_type TINYINT NOT NULL DEFAULT 0 COMMENT '订单类型: 0普通券订单 1秒杀券订单' AFTER voucher_id;

-- 2) 存量数据回填：按券类型推导（秒杀券 type=1 → 订单 order_type=1；COALESCE 防券 type 为 NULL）
UPDATE tb_voucher_order o JOIN tb_voucher v ON o.voucher_id = v.id
SET o.order_type = COALESCE(v.type, 0);

-- 3) 生成列：秒杀单=1（参与唯一约束），普通单=NULL（不参与，唯一索引允许 NULL 共存）
ALTER TABLE tb_voucher_order
ADD COLUMN seckill_lock TINYINT GENERATED ALWAYS AS (CASE WHEN order_type = 1 THEN 1 ELSE NULL END) STORED COMMENT '秒杀一人一单锁: 秒杀单=1 唯一, 普通单=NULL 不约束';

-- 4) 秒杀专属唯一索引（依赖生成列，MySQL 8.0.13+ 支持生成列建索引；先建后删，全程有旧索引兜底）
ALTER TABLE tb_voucher_order ADD UNIQUE INDEX uk_seckill_one (user_id, voucher_id, seckill_lock);

-- 5) 移除旧的全局唯一索引（普通券被误伤的根源；information_schema 防御索引不存在的库）
SET @idx_exists := (SELECT COUNT(*) FROM information_schema.statistics
                    WHERE table_schema = DATABASE() AND table_name = 'tb_voucher_order' AND index_name = 'uk_user_voucher');
SET @drop_sql := IF(@idx_exists > 0, 'ALTER TABLE tb_voucher_order DROP INDEX uk_user_voucher', 'SELECT 1');
PREPARE drop_stmt FROM @drop_sql; EXECUTE drop_stmt; DEALLOCATE PREPARE drop_stmt;
