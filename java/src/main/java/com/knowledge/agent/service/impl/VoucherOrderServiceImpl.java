package com.knowledge.agent.service.impl;

import cn.hutool.json.JSONUtil;
import com.knowledge.agent.entity.Voucher;
import com.knowledge.agent.entity.VoucherOrder;
import com.knowledge.agent.mapper.ShopMapper;
import com.knowledge.agent.mapper.VoucherMapper;
import com.knowledge.agent.mapper.VoucherOrderMapper;
import com.knowledge.agent.vo.MyVoucherVO;
import com.knowledge.agent.service.IVoucherOrderService;
import com.knowledge.agent.util.IdWorker;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import javax.annotation.Resource;
import java.time.LocalDateTime;
import java.util.Collections;
import java.util.concurrent.TimeUnit;

/**
 * 秒杀订单服务
 * 并发安全三件套：
 * ① Redis Lua 原子扣库存（防超卖第一层）
 * ② setnx 一人一单（幂等）
 * ③ 数据库唯一索引 uk_seckill_one(user_id, voucher_id, seckill_lock)（秒杀订单一人一单 DB 兜底，见 V4 迁移）
 */
@Service
@Slf4j
public class VoucherOrderServiceImpl extends ServiceImpl<VoucherOrderMapper, VoucherOrder> implements IVoucherOrderService {

    @Resource
    private StringRedisTemplate stringRedisTemplate;

    @Resource
    private IdWorker idWorker;

    @Resource
    private VoucherMapper voucherMapper;

    @Resource
    private ShopMapper shopMapper;

    /** Lua：库存扣减（有库存才扣） */
    private static final DefaultRedisScript<Long> SECKILL_STOCK_SCRIPT = new DefaultRedisScript<>(
            "if (redis.call('exists', KEYS[1]) == 1) and (tonumber(redis.call('get', KEYS[1])) > 0) then " +
                    "redis.call('decr', KEYS[1]); return 1; end; return 0;",
            Long.class
    );

    /**
     * 秒杀下单
     */
    @Override
    @Transactional
    public String seckillVoucher(Long voucherId, Long userId) {
        // ① 预热库存到 Redis（秒杀开始前由运营触发；这里懒加载：不存在则从库读）
        String stockKey = "seckill:stock:" + voucherId;
        if (Boolean.FALSE.equals(stringRedisTemplate.hasKey(stockKey))) {
            Integer stock = baseMapper.queryStock(voucherId);
            if (stock == null || stock <= 0) {
                return "秒杀券不存在或已售罄";
            }
            // SETNX 预热：并发首个请求初始化，其余保留已初始化值（避免 TOCTOU 覆盖已扣减库存）
            stringRedisTemplate.opsForValue().setIfAbsent(stockKey, String.valueOf(stock));
        }

        // ② Lua 原子扣库存
        Long result = stringRedisTemplate.execute(
                SECKILL_STOCK_SCRIPT,
                Collections.singletonList(stockKey)
        );
        if (result == null || result == 0) {
            return "库存不足";
        }

        // ③ 一人一单（幂等）：用户+券唯一
        String oneKey = "seckill:one:" + userId + ":" + voucherId;
        Boolean first = stringRedisTemplate.opsForValue().setIfAbsent(oneKey, "1", 30, TimeUnit.MINUTES);
        if (!Boolean.TRUE.equals(first)) {
            // 已买过，回滚 Redis 库存
            stringRedisTemplate.opsForValue().increment(stockKey);
            return "每个用户限购一单";
        }

        try {
            // ④ 创建订单：全局唯一 id
            VoucherOrder order = new VoucherOrder();
            order.setId(idWorker.nextId("order:id"));
            order.setUserId(userId);
            order.setVoucherId(voucherId);
            order.setOrderType(1);   // 秒杀券订单：seckill_lock 生成列=1，参与 uk_seckill_one 一人一单 DB 兜底
            order.setPayType(1);
            order.setStatus(2);   // 简化：演示场景下单即已支付
            order.setCreateTime(LocalDateTime.now());
            order.setPayTime(LocalDateTime.now());
            order.setUpdateTime(LocalDateTime.now());
            save(order);
            return "抢购成功，订单号：" + order.getId();
        } catch (org.springframework.dao.DuplicateKeyException e) {
            // 唯一索引兜底命中：本次请求的 Lua 扣减是孤儿扣减，补偿回去（首单库存在其下单时已扣）
            stringRedisTemplate.opsForValue().increment(stockKey);
            stringRedisTemplate.delete(oneKey);
            return "每个用户限购一单";
        } catch (Exception e) {
            // 下单失败（瞬时故障）：回滚库存 + 释放一人一单标记
            stringRedisTemplate.opsForValue().increment(stockKey);
            stringRedisTemplate.delete(oneKey);
            throw new RuntimeException("下单失败，请重试", e);
        }
    }

    /**
     * 当前用户已购优惠券（含券与店铺信息，前端按店铺分组）
     */
    @Override
    public java.util.List<MyVoucherVO> listMyVouchers(Long userId) {
        java.util.List<VoucherOrder> orders = query()
                .eq("user_id", userId)
                .orderByDesc("create_time")
                .list();
        java.util.List<MyVoucherVO> result = new java.util.ArrayList<>();
        for (VoucherOrder order : orders) {
            Voucher voucher = voucherMapper.selectById(order.getVoucherId());
            if (voucher == null) {
                continue;
            }
            com.knowledge.agent.entity.Shop shop = shopMapper.selectById(voucher.getShopId());
            result.add(new MyVoucherVO(
                    order.getId(),
                    voucher.getId(),
                    voucher.getTitle(),
                    voucher.getSubTitle(),
                    voucher.getPayValue(),
                    voucher.getActualValue(),
                    order.getStatus(),
                    voucher.getShopId(),
                    shop == null ? "未知店铺" : shop.getName(),
                    order.getCreateTime()
            ));
        }
        return result;
    }

    /**
     * 普通券购买：无库存限制，直接创建已支付订单（一人可购多张，参考 hmdp 普通券模式）
     */
    @Transactional
    public String buyVoucher(Long voucherId, Long userId) {
        Voucher voucher = voucherMapper.selectById(voucherId);
        if (voucher == null || voucher.getStatus() == null || voucher.getStatus() != 1) {
            return "优惠券不存在或已下架";
        }
        if (voucher.getType() != null && voucher.getType() == 1) {
            return "秒杀券请走秒杀入口";
        }
        VoucherOrder order = new VoucherOrder();
        order.setId(idWorker.nextId("order:id"));
        order.setUserId(userId);
        order.setVoucherId(voucherId);
        order.setOrderType(0);   // 普通券订单：seckill_lock 生成列=NULL，不参与一人一单约束，可重复购买
        order.setPayType(1);
        order.setStatus(2);
        order.setCreateTime(LocalDateTime.now());
        order.setPayTime(LocalDateTime.now());
        order.setUpdateTime(LocalDateTime.now());
        try {
            save(order);
            return "购买成功，订单号：" + order.getId();
        } catch (org.springframework.dao.DuplicateKeyException e) {
            // 兜底：普通券 seckill_lock=NULL 理论不撞 uk_seckill_one；此 catch 防御 IdWorker
            // 主键冲突（如 Redis 计数器重置后 INCR 与存量 id 撞车）或未来新增唯一约束。
            // 文案保持中性（不硬编码"限购一张"以免误导），并记录日志供排查。
            log.warn("创建订单失败（唯一键冲突），userId={}, voucherId={}, orderId={}: {}",
                    userId, voucherId, order.getId(), e.getMessage());
            return "创建订单失败，请重试";
        }
    }

    /** 退款：用订单级条件更新同时校验归属和可退状态。 */
    public String refund(Long orderId, Long userId) {
        VoucherOrder order = getById(orderId);
        if (order == null) {
            return "订单不存在";
        }
        if (!order.getUserId().equals(userId)) {
            return "无权操作该订单";
        }
        if (order.getStatus() != 1 && order.getStatus() != 2) {
            return "当前状态不可退款";
        }
        int affected = baseMapper.refundIfEligible(orderId, userId, LocalDateTime.now());
        return affected == 1 ? "退款成功" : "订单不可退款或已处理";
    }
}
