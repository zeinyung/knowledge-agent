package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.Shop;
import com.knowledge.agent.service.IShopService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;

/**
 * 店铺查询接口（浏览公开）
 *
 * 参数契约见 contracts/shop_api.yaml，与 Python 侧 query_shop / query_shops / query_shop_by_name
 * 工具对齐；由 tests/contract 的一致性测试守住，避免两端漂移（此前 category/sortBy 传了无人接收）。
 */
@RestController
@RequestMapping("/api/shop")
public class ShopController {

    @Resource
    private IShopService shopService;

    /**
     * 店铺详情
     */
    @GetMapping("/{id}")
    public Result getShop(@PathVariable("id") Long id) {
        Shop shop = shopService.getByIdWithCache(id);
        if (shop == null) {
            return Result.fail("店铺不存在");
        }
        return Result.ok(shop);
    }

    /**
     * 店铺列表（支持 商圈 / 最低评分 / 类型 / 名称 过滤 + 排序）
     */
    @GetMapping("/list")
    public Result listShops(
            @RequestParam(value = "area", required = false) String area,
            @RequestParam(value = "minScore", required = false) Integer minScore,
            @RequestParam(value = "category", required = false) String category,
            @RequestParam(value = "name", required = false) String name,
            @RequestParam(value = "sortBy", required = false, defaultValue = "score") String sortBy) {
        return Result.ok(shopService.listShops(area, minScore, category, name, sortBy));
    }

    /**
     * 按名称搜索店铺（用户只给了店名、没给编号时使用）：返回候选列表
     */
    @GetMapping("/search")
    public Result searchShops(
            @RequestParam("name") String name,
            @RequestParam(value = "limit", required = false, defaultValue = "5") Integer limit) {
        return Result.ok(shopService.searchByName(name, limit == null ? 5 : limit));
    }
}
