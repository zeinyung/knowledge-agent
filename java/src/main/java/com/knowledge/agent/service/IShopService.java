package com.knowledge.agent.service;

import com.baomidou.mybatisplus.extension.service.IService;
import com.knowledge.agent.entity.Shop;

import java.util.List;

public interface IShopService extends IService<Shop> {

    /**
     * 店铺详情（带缓存穿透防护）
     */
    Shop getByIdWithCache(Long id);

    /**
     * 店铺列表：可选条件 area / minScore / category（类型名）/ name（名称模糊），
     * sortBy 仅支持 score|sold（白名单，非法值回落 score）。
     *
     * 参数契约与 Python 侧 query_shops 工具对齐（见 contracts/shop_api.yaml）。
     */
    List<Shop> listShops(String area, Integer minScore, String category, String name, String sortBy);

    /**
     * 按名称模糊搜索店铺（用户只给了店名、没给编号时使用），最多返回 limit 条。
     *
     * 返回候选列表而非单条：库里名称带分店后缀（如「海底捞火锅(水晶城购物中心店）」），
     * 同一连锁多分店时"只返回一条"是错的——由上层决定"直接用/让用户选"。
     */
    List<Shop> searchByName(String name, int limit);
}
