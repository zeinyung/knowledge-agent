package com.knowledge.agent.util;

import cn.hutool.json.JSONUtil;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

import javax.annotation.Resource;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;

/**
 * 缓存客户端：解决缓存穿透与缓存击穿
 *
 * 穿透（查不存在的数据）→ 空值缓存（短 TTL）
 * 击穿（热点 key 过期，大量请求打库）→ 互斥锁重建（setnx）
 */
@Component
public class CacheClient {

    @Resource
    private StringRedisTemplate stringRedisTemplate;

    /**
     * 缓存穿透防护：空值也缓存（TTL 短）
     * @param key 缓存 key
     * @param type 反序列化类型
     * @param ttlMinutes 正常值缓存时长（分钟）
     * @param dbLoader 数据库加载函数
     */
    public <T> T queryWithPassThrough(String key, Class<T> type, long ttlMinutes, Function<String, T> dbLoader) {
        String json = stringRedisTemplate.opsForValue().get(key);
        if (json != null) {
            // 命中缓存（包括空值哨兵 ""）
            if ("".equals(json)) {
                return null;
            }
            return JSONUtil.toBean(json, type);
        }
        T value = dbLoader.apply(key);
        if (value == null) {
            // 空值缓存，防穿透（短 TTL 2 分钟）
            stringRedisTemplate.opsForValue().set(key, "", 2, TimeUnit.MINUTES);
            return null;
        }
        stringRedisTemplate.opsForValue().set(key, JSONUtil.toJsonStr(value), ttlMinutes, TimeUnit.MINUTES);
        return value;
    }

    /**
     * 缓存击穿防护：互斥锁重建
     * @param key 缓存 key
     * @param type 反序列化类型
     * @param dbLoader 数据库加载函数
     */
    public <T> T queryWithMutex(String key, Class<T> type, Function<String, T> dbLoader) {
        String json = stringRedisTemplate.opsForValue().get(key);
        if (json != null) {
            if ("".equals(json)) {
                return null;
            }
            return JSONUtil.toBean(json, type);
        }
        String lockKey = "lock:" + key;
        try {
            boolean locked = Boolean.TRUE.equals(stringRedisTemplate.opsForValue().setIfAbsent(lockKey, "1", 10, TimeUnit.SECONDS));
            if (!locked) {
                // 没抢到锁，稍等重试
                Thread.sleep(50);
                return queryWithMutex(key, type, dbLoader);
            }
            // 抢到锁：double check 后查库重建
            json = stringRedisTemplate.opsForValue().get(key);
            if (json != null) {
                return "".equals(json) ? null : JSONUtil.toBean(json, type);
            }
            T value = dbLoader.apply(key);
            if (value == null) {
                stringRedisTemplate.opsForValue().set(key, "", 2, TimeUnit.MINUTES);
                return null;
            }
            stringRedisTemplate.opsForValue().set(key, JSONUtil.toJsonStr(value), 30, TimeUnit.MINUTES);
            return value;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new RuntimeException("缓存重建被中断", e);
        } finally {
            stringRedisTemplate.delete(lockKey);
        }
    }
}
