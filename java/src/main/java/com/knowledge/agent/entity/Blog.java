package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 探店笔记（点评）
 */
@Data
@TableName("tb_blog")
public class Blog {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 商户 id */
    private Long shopId;

    /** 用户 id */
    private Long userId;

    /** 标题 */
    private String title;

    /** 照片，最多 9 张，逗号分隔 */
    private String images;

    /** 文字描述 */
    private String content;

    /** 点赞数 */
    private Integer liked;

    /** 评论数 */
    private Integer comments;

    private LocalDateTime createTime;

    private LocalDateTime updateTime;
}
