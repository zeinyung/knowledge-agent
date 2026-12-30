package com.knowledge.agent.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.knowledge.agent.entity.VoucherOrder;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

public interface VoucherOrderMapper extends BaseMapper<VoucherOrder> {

    /**
     * 查秒杀券库存（tb_seckill_voucher 与 tb_voucher 一对一）
     */
    @Select("SELECT stock FROM tb_seckill_voucher WHERE voucher_id = #{voucherId}")
    Integer queryStock(Long voucherId);

    /** 同一订单的退款资格由这一条数据库条件更新决定。 */
    @Update("UPDATE tb_voucher_order SET status = 6, refund_time = #{refundTime}, "
            + "update_time = #{refundTime} WHERE id = #{orderId} AND user_id = #{userId} "
            + "AND status IN (1, 2)")
    int refundIfEligible(@Param("orderId") Long orderId,
                         @Param("userId") Long userId,
                         @Param("refundTime") LocalDateTime refundTime);
}
