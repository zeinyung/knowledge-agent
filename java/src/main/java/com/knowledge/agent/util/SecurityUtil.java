package com.knowledge.agent.util;

import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;

/**
 * 当前登录用户工具：从 SecurityContext 取 userId 与 role
 */
public class SecurityUtil {

    private SecurityUtil() {
    }

    /**
     * 当前登录用户 id（未登录返回 null）
     */
    public static Long getCurrentUserId() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        if (auth == null || !(auth.getPrincipal() instanceof Long)) {
            return null;
        }
        return (Long) auth.getPrincipal();
    }

    /**
     * 当前登录用户角色（未登录返回 null）
     */
    public static String getCurrentRole() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        if (auth == null || auth.getAuthorities() == null || auth.getAuthorities().isEmpty()) {
            return null;
        }
        String authority = auth.getAuthorities().iterator().next().getAuthority();
        // authority 形如 ROLE_admin
        return authority.startsWith("ROLE_") ? authority.substring(5) : authority;
    }
}
