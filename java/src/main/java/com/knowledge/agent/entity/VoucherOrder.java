package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 优惠券订单
 */
@Data
@TableName("tb_voucher_order")
public class VoucherOrder {

    /** 主键（全局唯一 id，由 IdWorker 生成，非自增） */
    @TableId(type = IdType.INPUT)
    private Long id;

    /** 下单用户 id */
    private Long userId;

    /** 购买的代金券 id */
    private Long voucherId;

    /** 订单类型：0 普通券订单；1 秒杀券订单（决定 seckill_lock 生成列是否参与 uk_seckill_one 一人一单约束） */
    private Integer orderType;

    /** 支付方式：1 余额；2 支付宝；3 微信 */
    private Integer payType;

    /** 状态：1 未支付；2 已支付；3 已核销；4 已取消；5 退款中；6 已退款 */
    private Integer status;

    private LocalDateTime createTime;

    private LocalDateTime payTime;

    private LocalDateTime useTime;

    private LocalDateTime refundTime;

    private LocalDateTime updateTime;
}
