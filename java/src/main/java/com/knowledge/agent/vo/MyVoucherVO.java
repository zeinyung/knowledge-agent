package com.knowledge.agent.vo;

import lombok.AllArgsConstructor;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 当前用户已购优惠券（含券与店铺信息，前端按店铺分组展示）
 */
@Data
@AllArgsConstructor
public class MyVoucherVO {

    private Long orderId;

    private Long voucherId;

    private String voucherTitle;

    private String subTitle;

    private Long payValue;

    private Long actualValue;

    /** 订单状态：1 未支付；2 已支付；3 已核销；4 已取消；5 退款中；6 已退款 */
    private Integer orderStatus;

    private Long shopId;

    private String shopName;

    private LocalDateTime createTime;
}
