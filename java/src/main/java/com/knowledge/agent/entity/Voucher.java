package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 优惠券
 */
@Data
@TableName("tb_voucher")
public class Voucher {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 商铺 id */
    private Long shopId;

    /** 代金券标题 */
    private String title;

    /** 副标题 */
    private String subTitle;

    /** 使用规则 */
    private String rules;

    /** 支付金额，单位分 */
    private Long payValue;

    /** 抵扣金额，单位分 */
    private Long actualValue;

    /** 类型：0 普通券；1 秒杀券 */
    private Integer type;

    /** 状态：1 上架；2 下架；3 过期 */
    private Integer status;

    /** 普通券使用开始日期 */
    private LocalDateTime beginTime;

    /** 普通券使用结束日期 */
    private LocalDateTime endTime;

    /** 秒杀券秒杀开始时间（非表字段，从 tb_seckill_voucher 填充） */
    @com.baomidou.mybatisplus.annotation.TableField(exist = false)
    private LocalDateTime seckillBeginTime;

    /** 秒杀券秒杀结束时间（非表字段，从 tb_seckill_voucher 填充） */
    @com.baomidou.mybatisplus.annotation.TableField(exist = false)
    private LocalDateTime seckillEndTime;

    private LocalDateTime createTime;

    private LocalDateTime updateTime;
}
