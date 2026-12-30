package com.knowledge.agent.util;

import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

import javax.annotation.Resource;

/**
 * 全局唯一 ID 生成器（演示版：Redis 自增）
 *
 * 生产演进：雪花算法（趋势递增）或数据库号段模式；
 * 此处用 Redis INCR 保证并发下唯一，面试可讲三种方案取舍。
 */
@Component
public class IdWorker {

    @Resource
    private StringRedisTemplate stringRedisTemplate;

    /**
     * 生成下一个全局唯一 id
     * @param keyPrefix 业务前缀，如 "order:id"
     */
    public long nextId(String keyPrefix) {
        Long id = stringRedisTemplate.opsForValue().increment(keyPrefix);
        return id == null ? 1L : id;
    }
}
