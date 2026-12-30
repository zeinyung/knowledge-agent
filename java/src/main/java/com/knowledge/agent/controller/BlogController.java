package com.knowledge.agent.controller;

import com.knowledge.agent.common.Result;
import com.knowledge.agent.entity.Blog;
import com.knowledge.agent.service.IBlogService;
import com.knowledge.agent.util.SecurityUtil;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.annotation.Resource;
import java.time.LocalDateTime;
import java.util.List;

/**
 * 探店笔记（点评）接口
 * 浏览公开；发布/删除需登录，删除仅限本人或 admin
 */
@RestController
@RequestMapping("/api/blog")
public class BlogController {

    @Resource
    private IBlogService blogService;

    /**
     * 发布点评
     */
    @PostMapping
    public Result publish(@RequestBody Blog blog) {
        Long userId = SecurityUtil.getCurrentUserId();
        blog.setId(null);                 // 主键自增，防篡改
        blog.setUserId(userId);           // 作者取登录态，不信任请求体
        blog.setLiked(0);
        blog.setComments(0);
        blog.setCreateTime(LocalDateTime.now());
        blog.setUpdateTime(LocalDateTime.now());
        blogService.save(blog);
        return Result.ok(blog.getId());
    }

    /**
     * 删除点评（本人或 admin）
     */
    @DeleteMapping("/{id}")
    public Result remove(@PathVariable("id") Long id) {
        Blog blog = blogService.getById(id);
        if (blog == null) {
            return Result.fail("点评不存在");
        }
        Long userId = SecurityUtil.getCurrentUserId();
        String role = SecurityUtil.getCurrentRole();
        if (!blog.getUserId().equals(userId) && !"admin".equals(role)) {
            return Result.fail("无权删除该点评");
        }
        blogService.removeById(id);
        return Result.ok();
    }

    /**
     * 某店铺点评列表（浏览公开，点赞数倒序）
     */
    @GetMapping("/of/shop/{shopId}")
    public Result listOfShop(@PathVariable("shopId") Long shopId) {
        List<Blog> blogs = blogService.query()
                .eq("shop_id", shopId)
                .orderByDesc("liked")
                .list();
        return Result.ok(blogs);
    }

    /**
     * 我的点评
     */
    @GetMapping("/my")
    public Result listMine() {
        Long userId = SecurityUtil.getCurrentUserId();
        List<Blog> blogs = blogService.query()
                .eq("user_id", userId)
                .orderByDesc("create_time")
                .list();
        return Result.ok(blogs);
    }
}
