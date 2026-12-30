package com.knowledge.agent.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.knowledge.agent.entity.Shop;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

public interface ShopMapper extends BaseMapper<Shop> {

    /**
     * 按类型名查类型 id（tb_shop_type.name → id）。
     *
     * 用于把 category=KTV 这类【店铺类型】筛选翻译成 type_id 条件——
     * category 的语义是店铺类型（tb_shop_type 有 美食/KTV/丽人·美发… 共 10 类），
     * 不是"店铺名称关键词"。此前 Python 工具传了 category、后端未接收，属契约错位
     * （见 contracts/shop_api.yaml）。
     */
    @Select("SELECT id FROM tb_shop_type WHERE name = #{name} LIMIT 1")
    Long findTypeIdByName(@Param("name") String name);
}
