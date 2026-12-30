package com.knowledge.agent.service.impl;

import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.knowledge.agent.entity.Shop;
import com.knowledge.agent.mapper.ShopMapper;
import com.knowledge.agent.service.IShopService;
import com.knowledge.agent.util.CacheClient;
import com.knowledge.agent.util.TextNormalizer;
import org.springframework.stereotype.Service;

import javax.annotation.Resource;
import java.util.List;
import java.util.Set;

@Service
public class ShopServiceImpl extends ServiceImpl<ShopMapper, Shop> implements IShopService {

    /** 排序白名单：只允许按这两个字段排序，非法值回落 score（避免任意字段名拼接进 SQL） */
    private static final Set<String> SORT_WHITELIST = Set.of("score", "sold");

    /** 名称模糊搜索的返回条数上限（模糊查询必须设上限，防止全表扫返回过多） */
    private static final int SEARCH_MAX_LIMIT = 20;

    @Resource
    private CacheClient cacheClient;

    /**
     * 店铺详情：缓存穿透防护（空值缓存 + 短 TTL）
     */
    public Shop getByIdWithCache(Long id) {
        return cacheClient.queryWithPassThrough(
                "cache:shop:" + id,
                Shop.class,
                30L,
                key -> getById(id)
        );
    }

    @Override
    public List<Shop> listShops(String area, Integer minScore, String category, String name, String sortBy) {
        // category 是【店铺类型名】→ 先翻译成 type_id；查不到该类型时返回空列表，
        // 而不是"忽略条件后退回全量"（后者会让调用方以为筛选生效了，属误导）
        Long typeId = null;
        if (category != null && !category.isBlank()) {
            typeId = baseMapper.findTypeIdByName(category.trim());
            if (typeId == null) {
                return List.of();
            }
        }
        String nameKeyword = (name == null || name.isBlank()) ? null : TextNormalizer.coreKeyword(name);
        String orderField = SORT_WHITELIST.contains(sortBy) ? sortBy : "score";

        return query()
                .eq(area != null && !area.isBlank(), "area", area)
                .ge(minScore != null, "score", minScore)
                .eq(typeId != null, "type_id", typeId)
                .like(nameKeyword != null, "name", nameKeyword)
                .orderByDesc(orderField)
                .list();
    }

    @Override
    public List<Shop> searchByName(String name, int limit) {
        String keyword = TextNormalizer.coreKeyword(name);
        if (keyword.isEmpty()) {
            return List.of();
        }
        int safeLimit = Math.max(1, Math.min(limit, SEARCH_MAX_LIMIT));
        // 说明：last() 里拼的是已 clamp 的 int（非用户输入），不存在注入风险；
        // 用它而不是 Page，是为了不依赖分页插件（本项目未配置 PaginationInnerInterceptor）。
        return query()
                .like("name", keyword)
                .orderByDesc("score")
                .last("LIMIT " + safeLimit)
                .list();
    }
}
