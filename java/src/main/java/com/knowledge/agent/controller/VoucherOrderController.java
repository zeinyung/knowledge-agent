package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.VoucherOrder;
import com.knowledge.agent.service.IVoucherOrderService;
import com.knowledge.agent.util.SecurityUtil;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import java.util.List;

/**
 * 优惠券订单接口（需登录）
 * 行级权限：consumer 只能查自己的订单；operator/admin 可查全量
 */
@RestController
@RequestMapping("/api/voucher-order")
public class VoucherOrderController {

    @Resource
    private IVoucherOrderService voucherOrderService;

    /**
     * 秒杀下单（登录；一人一单 + 防超卖在 Service 内保证）
     */
    @PostMapping("/seckill/{voucherId}")
    public Result seckill(@PathVariable("voucherId") Long voucherId) {
        Long userId = SecurityUtil.getCurrentUserId();
        String msg = voucherOrderService.seckillVoucher(voucherId, userId);
        if (msg.startsWith("抢购成功")) {
            return Result.ok(msg);
        }
        return Result.fail(msg);
    }

    /**
     * 当前用户已购优惠券（含券与店铺信息）
     */
    @GetMapping("/my-vouchers")
    public Result listMyVouchers() {
        Long userId = SecurityUtil.getCurrentUserId();
        return Result.ok(voucherOrderService.listMyVouchers(userId));
    }

    /**
     * 普通券购买（登录；无库存限制）
     */
    @PostMapping("/buy/{voucherId}")
    public Result buy(@PathVariable("voucherId") Long voucherId) {
        Long userId = SecurityUtil.getCurrentUserId();
        String msg = voucherOrderService.buyVoucher(voucherId, userId);
        if (msg.startsWith("购买成功")) {
            return Result.ok(msg);
        }
        return Result.fail(msg);
    }

    /**
     * 退款（登录；仅自己的订单；状态机校验）
     */
    @PostMapping("/{id}/refund")
    public Result refund(@PathVariable("id") Long orderId) {
        Long userId = SecurityUtil.getCurrentUserId();
        String msg = voucherOrderService.refund(orderId, userId);
        if ("退款成功".equals(msg)) {
            return Result.ok(msg);
        }
        return Result.fail(msg);
    }

    /**
     * 我的订单列表
     */
    @GetMapping("/my")
    public Result listMyOrders() {
        Long userId = SecurityUtil.getCurrentUserId();
        List<VoucherOrder> orders = voucherOrderService.query()
                .eq("user_id", userId)
                .orderByDesc("create_time")
                .list();
        return Result.ok(orders);
    }

    /**
     * 订单详情（越权校验：只能查自己的；operator/admin 可查任意）
     */
    @GetMapping("/{id}")
    public Result getOrder(@PathVariable("id") Long id) {
        VoucherOrder order = voucherOrderService.getById(id);
        if (order == null) {
            return Result.fail("订单不存在");
        }
        Long userId = SecurityUtil.getCurrentUserId();
        String role = SecurityUtil.getCurrentRole();
        boolean privileged = "operator".equals(role) || "admin".equals(role);
        if (!privileged && !order.getUserId().equals(userId)) {
            return Result.fail("无权查看该订单");
        }
        return Result.ok(order);
    }

    /**
     * 全平台订单（operator/admin；consumer 调此接口返回无权限）
     */
    @GetMapping("/all")
    public Result listAllOrders() {
        String role = SecurityUtil.getCurrentRole();
        if (!"operator".equals(role) && !"admin".equals(role)) {
            return Result.fail("无权限查看全平台订单");
        }
        List<VoucherOrder> orders = voucherOrderService.query()
                .orderByDesc("create_time")
                .list();
        return Result.ok(orders);
    }
}
