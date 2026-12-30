package com.knowledge.agent.service;

import com.baomidou.mybatisplus.extension.service.IService;
import com.knowledge.agent.entity.Voucher;

import java.util.List;

public interface IVoucherService extends IService<Voucher> {

    /**
     * 某店铺在售券列表（秒杀券附带秒杀起止时间）
     */
    List<Voucher> listOfShopWithSeckill(Long shopId);
}
