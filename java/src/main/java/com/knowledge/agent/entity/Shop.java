package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 店铺
 */
@Data
@TableName("tb_shop")
public class Shop {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 商铺名称 */
    private String name;

    /** 商铺类型 id */
    private Long typeId;

    /** 图片，多张以逗号分隔 */
    private String images;

    /** 商圈 */
    private String area;

    /** 地址 */
    private String address;

    /** 经度 */
    private Double x;

    /** 纬度 */
    private Double y;

    /** 人均价格，单位分 */
    private Long avgPrice;

    /** 销量 */
    private Integer sold;

    /** 评论数 */
    private Integer comments;

    /** 评分（0-50，展示时除以10） */
    private Integer score;

    /** 营业时间 */
    private String openHours;

    private LocalDateTime createTime;

    private LocalDateTime updateTime;
}
