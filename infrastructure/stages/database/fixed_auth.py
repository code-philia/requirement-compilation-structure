"""Starter schema for the optional predefined login module."""

FIXED_AUTH_ENTITIES = {
    "user": {
        "description": "系统用户账户，支持登录认证与权限管理",
        "fields": {
            "id": {
                "description": "用户唯一标识",
                "type": "uuid",
                "nullable": False,
                "primary_key": True,
                "unique": True,
                "references": None,
                "constraints": []
            },
            "username": {
                "description": "登录用户名",
                "type": "string",
                "nullable": False,
                "primary_key": False,
                "unique": True,
                "references": None,
                "constraints": []
            },
            "password_hash": {
                "description": "密码哈希",
                "type": "string",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            },
            "display_name": {
                "description": "用户显示名称",
                "type": "string",
                "nullable": True,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            },
            "created_at": {
                "description": "创建时间",
                "type": "datetime",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            },
            "is_active": {
                "description": "账户是否激活",
                "type": "boolean",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            }
        }
    },
    "user_role": {
        "description": "用户角色关联",
        "fields": {
            "id": {
                "description": "主键",
                "type": "uuid",
                "nullable": False,
                "primary_key": True,
                "unique": True,
                "references": None,
                "constraints": []
            },
            "user_id": {
                "description": "用户ID",
                "type": "uuid",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": "user.id",
                "constraints": []
            },
            "role": {
                "description": "角色标识",
                "type": "string",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            },
            "unit": {
                "description": "组织单元",
                "type": "string",
                "nullable": True,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            }
        },
        "unique_constraints": [["user_id", "role", "unit"]]
    },
    "user_session": {
        "description": "用户会话",
        "fields": {
            "id": {
                "description": "主键",
                "type": "uuid",
                "nullable": False,
                "primary_key": True,
                "unique": True,
                "references": None,
                "constraints": []
            },
            "user_id": {
                "description": "用户ID",
                "type": "uuid",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": "user.id",
                "constraints": []
            },
            "token": {
                "description": "会话令牌",
                "type": "string",
                "nullable": False,
                "primary_key": False,
                "unique": True,
                "references": None,
                "constraints": []
            },
            "expires_at": {
                "description": "过期时间",
                "type": "datetime",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            },
            "created_at": {
                "description": "创建时间",
                "type": "datetime",
                "nullable": False,
                "primary_key": False,
                "unique": False,
                "references": None,
                "constraints": []
            }
        }
    }
}
