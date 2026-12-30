package com.knowledge.agent.entity;

import com.baomidou.mybatisplus.annotation.FieldFill;
import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("user")
public class User {

    @TableId(type = IdType.AUTO)
    private Long id;

    private String username;

    private String password;

    @TableField("real_name")
    private String realName;

    private String department;

    /**
     * 所属部门（workspace）：服务端身份解析用，防前端伪造越权（V6 迁移）。
     * department_member 必有值；admin/consumer 为 null（V8 后列可空，admin 全量/consumer 外部只读）。
     */
    @TableField("workspace_id")
    private Long workspaceId;

    /** 角色：consumer（外部只读）/ department_member（部门成员，本部门+公开）/ admin（全量） */
    private String role = "consumer";

    private Integer status = 1;

    @TableField(value = "created_at", fill = FieldFill.INSERT)
    private LocalDateTime createdAt;

    @TableField(value = "updated_at", fill = FieldFill.INSERT_UPDATE)
    private LocalDateTime updatedAt;
}
