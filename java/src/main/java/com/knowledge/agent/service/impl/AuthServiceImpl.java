package com.knowledge.agent.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.knowledge.agent.dto.CreateUserDTO;
import com.knowledge.agent.dto.RegisterDTO;
import com.knowledge.agent.entity.User;
import com.knowledge.agent.mapper.UserMapper;
import com.knowledge.agent.mapper.WorkspaceMapper;
import com.knowledge.agent.service.IAuthService;
import com.knowledge.agent.util.SecurityUtil;
import com.knowledge.agent.until.JwtUtil;
import com.knowledge.agent.vo.LoginVO;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;

import javax.annotation.Resource;
import java.security.SecureRandom;
import java.util.concurrent.TimeUnit;

@Slf4j
@Service
public class AuthServiceImpl extends ServiceImpl<UserMapper, User> implements IAuthService {

    /** 验证码 Redis key 前缀 */
    private static final String LOGIN_CODE_KEY = "login:code:";
    private static final long LOGIN_CODE_TTL_MINUTES = 2;
    /** 发送冷却 key（防刷） */
    private static final String CODE_COOLDOWN_KEY = "login:code:cooldown:";
    /** 验证码错误计数 key（防爆破） */
    private static final String CODE_FAIL_KEY = "login:code:fail:";
    /** 单手机号最大错误次数 */
    private static final int CODE_MAX_FAIL = 5;

    @Resource
    private PasswordEncoder passwordEncoder;

    @Resource
    private JwtUtil jwtUtil;

    @Resource
    private StringRedisTemplate stringRedisTemplate;

    @Resource
    private WorkspaceMapper workspaceMapper;

    @Override
    public LoginVO login(String username, String password) {
        User user = query().eq("username", username).one();
        if (user == null || !passwordEncoder.matches(password, user.getPassword())) {
            throw new RuntimeException("用户名或密码错误");
        }
        if (user.getStatus() == null || user.getStatus() != 1) {
            throw new RuntimeException("账号已停用");
        }
        String token = jwtUtil.generateToken(user.getId(), user.getUsername(), user.getDepartment(), user.getRole());
        return new LoginVO(token, user.getRole());
    }

    @Override
    public void sendCode(String phone) {
        // 冷却：60 秒内同手机号只能发一次（防刷）
        Boolean first = stringRedisTemplate.opsForValue()
                .setIfAbsent(CODE_COOLDOWN_KEY + phone, "1", 60, TimeUnit.SECONDS);
        if (!Boolean.TRUE.equals(first)) {
            throw new RuntimeException("发送过于频繁，请稍后再试");
        }
        String code = String.format("%06d", new SecureRandom().nextInt(1000000));
        stringRedisTemplate.opsForValue().set(LOGIN_CODE_KEY + phone, code, LOGIN_CODE_TTL_MINUTES, TimeUnit.MINUTES);
        // 验证码不落日志（凭据安全）：演示环境从 Redis 查询 login:code:{phone}
        log.info("验证码已生成，手机号：{}（演示环境可从 Redis 查询）", phone);
    }

    @Override
    public void register(RegisterDTO registerDTO) {
        String phone = registerDTO.getPhone();
        // 防爆破：错误次数达上限直接拒绝（注册成功或换码后重置）
        String failCount = stringRedisTemplate.opsForValue().get(CODE_FAIL_KEY + phone);
        if (failCount != null && Integer.parseInt(failCount) >= CODE_MAX_FAIL) {
            throw new RuntimeException("尝试次数过多，请稍后再试");
        }
        // ① 验证码校验
        String cacheCode = stringRedisTemplate.opsForValue().get(LOGIN_CODE_KEY + phone);
        if (cacheCode == null || !cacheCode.equals(registerDTO.getCode())) {
            // 错误计数（10 分钟窗口）
            Long fails = stringRedisTemplate.opsForValue().increment(CODE_FAIL_KEY + phone);
            if (fails != null && fails == 1) {
                stringRedisTemplate.expire(CODE_FAIL_KEY + phone, 10, TimeUnit.MINUTES);
            }
            throw new RuntimeException("验证码错误或已过期");
        }
        // ② 手机号唯一（username = phone）
        User exist = query().eq("username", phone).one();
        if (exist != null) {
            throw new RuntimeException("该手机号已注册");
        }
        // ③ 创建消费者账号
        User user = new User();
        user.setUsername(phone);
        user.setPassword(passwordEncoder.encode(registerDTO.getPassword()));
        user.setRealName(registerDTO.getRealName());
        user.setDepartment(registerDTO.getDepartment());
        user.setRole("consumer");
        user.setStatus(1);
        try {
            save(user);
        } catch (org.springframework.dao.DuplicateKeyException e) {
            throw new RuntimeException("该手机号已注册");
        }
        // ④ 验证码一次性：用后删除 + 清除错误计数
        stringRedisTemplate.delete(LOGIN_CODE_KEY + phone);
        stringRedisTemplate.delete(CODE_FAIL_KEY + phone);
    }

    @Override
    public void createUser(CreateUserDTO createUserDTO) {
        // 权限：仅 admin 可分配账号
        String operatorRole = SecurityUtil.getCurrentRole();
        if (!"admin".equals(operatorRole)) {
            throw new RuntimeException("无权限分配账号");
        }
        User exist = query().eq("username", createUserDTO.getUsername()).one();
        if (exist != null) {
            throw new RuntimeException("用户名已存在");
        }
        // 部门校验：department_member 必须归属存在的部门；admin 不属于部门（置 null）
        String role = createUserDTO.getRole();
        Long workspaceId = null;
        if ("department_member".equals(role)) {
            workspaceId = createUserDTO.getWorkspaceId();
            if (workspaceId == null || workspaceMapper.selectById(workspaceId) == null) {
                throw new RuntimeException("部门成员必须选择存在的部门");
            }
        }
        User user = new User();
        user.setUsername(createUserDTO.getUsername());
        user.setPassword(passwordEncoder.encode(createUserDTO.getPassword()));
        user.setRealName(createUserDTO.getRealName());
        user.setWorkspaceId(workspaceId);
        // department 自由文本已废弃不再写入（历史账号遗留文本不受影响）
        user.setRole(role);   // DTO 已限 department_member/admin
        user.setStatus(1);
        try {
            save(user);
        } catch (org.springframework.dao.DuplicateKeyException e) {
            throw new RuntimeException("用户名已存在");
        }
    }

    @Override
    public void resetPassword(String username, String newPassword) {
        // 权限：仅 admin 可重置（controller 层已校验角色，这里做二次防御）
        if (!"admin".equals(SecurityUtil.getCurrentRole())) {
            throw new RuntimeException("无权限重置密码");
        }
        User user = query().eq("username", username).one();
        if (user == null) {
            throw new RuntimeException("用户不存在");
        }
        user.setPassword(passwordEncoder.encode(newPassword));
        updateById(user);
    }
}
