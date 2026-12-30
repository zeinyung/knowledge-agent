package com.knowledge.agent.config;

import com.knowledge.agent.filter.JwtAuthFilter;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

import javax.annotation.Resource;

@Configuration
@EnableWebSecurity
public class SecurityConfig {

    @Resource
    private JwtAuthFilter jwtAuthFilter;

    @Bean
    public PasswordEncoder passwordEncoder() {
        return new BCryptPasswordEncoder();
    }

    @Bean
    public SecurityFilterChain securityFilterChain(HttpSecurity http) throws Exception {
        http
                .csrf().disable()
                .sessionManagement().sessionCreationPolicy(SessionCreationPolicy.STATELESS) // JWT 不需要 session
                .and()
                .authorizeRequests()
                .antMatchers("/api/auth/login", "/api/auth/register", "/api/auth/send-code").permitAll()    // 登录/注册/发码放行
                .antMatchers("/", "/login.html", "/index.html", "/js/**", "/css/**", "/favicon.ico").permitAll()  // 静态资源
                .antMatchers("/api/shop/**", "/api/voucher/**").permitAll()  // 店铺/优惠券浏览公开
                .antMatchers("/api/blog/of/shop/**", "/api/blog/list").permitAll()  // 点评浏览公开
                .antMatchers("/uploads/**").permitAll()  // 上传图片公开访问
                .anyRequest().authenticated()                   // 其余要认证
                .and()
                .addFilterBefore(jwtAuthFilter, UsernamePasswordAuthenticationFilter.class)  // 插 JWT 过滤器
                .formLogin().disable()
                .httpBasic().disable();

        return http.build();
    }
}
