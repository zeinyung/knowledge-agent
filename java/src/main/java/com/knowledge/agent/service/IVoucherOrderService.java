package com.knowledge.agent.service;

import com.baomidou.mybatisplus.extension.service.IService;
import com.knowledge.agent.entity.VoucherOrder;
import com.knowledge.agent.vo.MyVoucherVO;

public interface IVoucherOrderService extends IService<VoucherOrder> {

    /**
     * 秒杀下单：Lua 原子扣库存 + setnx 一人一单 + 全局 ID
     * @return 结果消息（"抢购成功，订单号：xxx" 或错误原因）
     */
    String seckillVoucher(Long voucherId, Long userId);

    /**
     * 当前用户已购优惠券（含券与店铺信息，前端按店铺分组）
     */
    java.util.List<MyVoucherVO> listMyVouchers(Long userId);

    /**
     * 普通券购买：无库存限制，直接创建已支付订单（一人可购多张，参考 hmdp 普通券模式）
     */
    String buyVoucher(Long voucherId, Long userId);

    /**
     * 退款：订单级条件更新同时保护可退状态与归属；仅更新一行才成功
     */
    String refund(Long orderId, Long userId);
}
