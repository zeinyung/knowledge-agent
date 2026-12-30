package com.knowledge.agent.filter;

import com.knowledge.agent.until.JwtUtil;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import javax.annotation.Resource;
import javax.servlet.FilterChain;
import javax.servlet.ServletException;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.ArrayList;

/**
 * JWT 认证过滤器
 *
 * 逻辑：
 *   每个请求 → 从 Authorization 头取 Token
 *   → 校验 Token（验签名 + 验过期）
 *   → 通过：解析 userId，存 SecurityContext，放行
 *   → 不通过：返回 401
 *   → 没 Token：放行（SecurityConfig 的 .anyRequest().authenticated() 会兜底拦截）
 */
@Component
public class JwtAuthFilter extends OncePerRequestFilter {

    @Resource
    private JwtUtil jwtUtil;

    @Override
    protected void doFilterInternal(HttpServletRequest request,
                                    HttpServletResponse response,
                                    FilterChain filterChain)
            throws ServletException, IOException {

        // ① 从请求头取 Authorization
        String header = request.getHeader("Authorization");

        // ② 没有 / 不是 Bearer 开头 → 放行
        if (header == null || !header.startsWith("Bearer ")) {
            filterChain.doFilter(request, response);
            return;
        }

        // ③ 切掉 "Bearer " 前缀，拿到纯 Token
        String token = header.substring(7);

        // ④ 校验 + 解析（只包认证逻辑，业务异常不放这里吞）
        try {
            if (!jwtUtil.validateToken(token)) {
                sendError(response, "Token 无效或已过期");
                return;
            }
            Long userId = jwtUtil.getUserId(token);
            String role = jwtUtil.getRole(token);

            UsernamePasswordAuthenticationToken authentication =
                    new UsernamePasswordAuthenticationToken(
                            userId,
                            null,
                            java.util.Collections.singletonList(
                                    new org.springframework.security.core.authority.SimpleGrantedAuthority("ROLE_" + role)
                            )
                    );
            SecurityContextHolder.getContext().setAuthentication(authentication);
        } catch (Exception e) {
            sendError(response, "Token 解析失败");
            return;
        }

        // ⑤ 放行（doFilter 必须在 try 外：业务异常不能被打成 401）
        filterChain.doFilter(request, response);
    }

    /**
     * 返回 401 错误
     */
    private void sendError(HttpServletResponse response, String message) throws IOException {
        response.setContentType("application/json;charset=UTF-8");
        response.setStatus(HttpServletResponse.SC_UNAUTHORIZED);
        response.getWriter().write("{\"code\":401,\"message\":\"" + message + "\"}");
    }
}
