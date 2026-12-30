package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.Voucher;
import com.knowledge.agent.service.IVoucherService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import java.util.List;

/**
 * 优惠券查询接口（浏览公开）
 */
@RestController
@RequestMapping("/api/voucher")
public class VoucherController {

    @Resource
    private IVoucherService voucherService;

    /**
     * 优惠券详情
     */
    @GetMapping("/{id}")
    public Result getVoucher(@PathVariable("id") Long id) {
        Voucher voucher = voucherService.getById(id);
        if (voucher == null) {
            return Result.fail("优惠券不存在");
        }
        return Result.ok(voucher);
    }

    /**
     * 某店铺在售优惠券列表
     */
    @GetMapping("/list/{shopId}")
    public Result listVoucherOfShop(@PathVariable("shopId") Long shopId) {
        List<Voucher> vouchers = voucherService.listOfShopWithSeckill(shopId);
        return Result.ok(vouchers);
    }
}
