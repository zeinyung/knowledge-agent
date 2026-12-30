package com.knowledge.agent.until;


import cn.hutool.core.date.DateUtil;
import cn.hutool.jwt.JWT;
import cn.hutool.jwt.JWTUtil;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.xml.crypto.Data;
import java.util.Date;
import java.util.HashMap;
import java.util.Map;

/**
 * JWT 工具类：签发 + 校验 + 解析
 *
 * 逻辑：
 *   登录 → 签发 Token（Payload 里存 userId/username/department）
 *   每次请求 → 校验 Token（验签名+过期）→ 解析出 userId
 */
@Component
public class JwtUtil {

    @Value("${jwt.secret}")
    private String secret;

    @Value("${jwt.expire-hours:24}")
    private int expireHours;

    // ─────────── 签发 ───────────

    /**
     * 根据用户信息生成 JWT Token
     */
    public String generateToken(Long userId, String username, String department, String role) {
        Map<String,Object> payload = new HashMap<>();
        payload.put("userId",userId);
        payload.put("username",username);
        payload.put("department",department);
        payload.put("role",role);

        Date now = new Date();
        Date expireTime = DateUtil.offsetHour(now,expireHours);

        return JWT.create()
                .addPayloads(payload)  //用户信息
                .setIssuedAt(now)    //签发时间
                .setExpiresAt(expireTime)//过期时间
                .setKey(secret.getBytes())//签名密钥
                .sign();//生成token
    }

    // ─────────── 校验 ─────────── 后端用来校验前端传回的token是否合法有效

    /**
     * 验证 Token 是否有效（验签名 + 验过期）
     */
    public boolean validateToken(String token) {
        try{
            JWT jwt = JWT.of(token).setKey(secret.getBytes());
            return jwt.validate(0); //与设置过期时间相差最大为0，严格遵守
        }
        catch (Exception e){
            return false;
        }

    }

    // ─────────── 解析 ───────────

    /**
     * 从 Token 中取出 userId
     */
    public Long getUserId(String token) {
        JWT jwt = JWT.of(token);
        return Long.valueOf(jwt.getPayload("userId").toString());

    }

    /**
     * 从 Token 中取出 username
     */
    public String getUsername(String token) {
        JWT jwt = JWT.of(token);
        return jwt.getPayload("username").toString();
    }

    /**
     * 从 Token 中取出 department
     */
    public String getDepartment(String token) {
        JWT jwt = JWT.of(token);
        return jwt.getPayload("department").toString();
    }

    /**
     * 从 Token 中取出 role
     */
    public String getRole(String token) {
        JWT jwt = JWT.of(token);
        Object role = jwt.getPayload("role");
        return role == null ? "consumer" : role.toString();
    }
}