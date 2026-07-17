# Relay adapters

Grok Credential Manager (GCM) plugs into different relays / credential stores via **`AuthSiteAdapter`**.

Panel: **中转站点** → pick adapter → fill config → test → set default.

English overview + Chinese field labels in the UI.

写入策略（设置页）：

| 模式 | 行为 |
|------|------|
| `default` | 上传 / 续期写回 **默认活跃站** |
| `all_enabled` | 上传 / 续期 **双写到所有启用站点** |

---

## 1. `cliproxy_management` — CLIProxy / CPA

兼容 CLIProxyAPI / 多数 CPA 管理口：

| 操作 | 方法 | 路径 |
|------|------|------|
| 列表 | GET | `/v0/management/auth-files` |
| 下载 | GET | `/v0/management/auth-files/download?name=` |
| 上传 | POST | `/v0/management/auth-files?name=` |
| 删除 | DELETE | `/v0/management/auth-files?name=` |

**配置**

- `base_url` — 例如 `https://your-cliproxy.example`
- `management_key` — Bearer management key
- `timeout` — 可选，默认 60

**环境变量引导（首次启动）**

```env
CPA_BASE_URL=https://your-cliproxy.example
CPA_MANAGEMENT_KEY=your-key
```

无 `sites` 记录时会自动导入为默认站点。

---

## 2. `local_files` — 本地目录

仅把 auth JSON 写到本地路径，无远端 HTTP。适合自建网关直接读文件，或备份。

**配置**

- `path` — 目录，相对路径基于项目根 / `DATA_DIR` 父级

能力：list / download / upload / delete 均基于文件系统。

---

## 3. `generic_http` — 自定义 HTTP

路径可改，占位符 `{name}`。默认布局与 CLIProxy 相同。

**配置示例**

```json
{
  "base_url": "https://my-relay.example",
  "management_key": "optional-bearer",
  "list_path": "/admin/creds",
  "download_path": "/admin/creds/{name}",
  "upload_path": "/admin/creds/{name}",
  "delete_path": "/admin/creds/{name}",
  "list_method": "GET",
  "upload_method": "PUT"
}
```

列表响应尽量返回：

```json
{
  "files": [
    {
      "name": "xai-user@mail.com.json",
      "email": "user@mail.com",
      "status": "active",
      "success": 10,
      "failed": 0
    }
  ]
}
```

也接受顶层数组，或 `items` / `auth_files` 字段。

---

## 4. `webhook_push` — 只推送 Webhook

续期 / 上传时 POST 完整 auth JSON 到你的 URL。  
**不支持** list / download / delete（面板同步远端会空）。

**配置**

- `url` — webhook 地址
- `management_key` — 可选 Bearer
- `method` — 默认 POST

请求体示例：

```json
{
  "name": "xai-user@mail.com.json",
  "email": "user@mail.com",
  "payload": { "access_token": "...", "refresh_token": "...", ... }
}
```

（具体字段以实现为准：adapter 会发送 name + JSON 凭证。）

---

## 导出 / 导入

设置页可导出 `gcm-export-v1` JSON：

- 默认 **脱敏** 站点密钥与账号密码
- 勾选后可包含 secrets / passwords，便于整机迁移

导入会创建站点 + upsert 账号，并标记 setup 完成。

---

## 扩展新适配器

1. 在 `app/adapters/` 新建类，继承 `AuthSiteAdapter`
2. 实现 `test_connection` / `list_credentials` / `download` / `upload` / `delete`
3. 定义 `adapter_type`、`display_name`、`config_schema()`
4. 在 `app/adapters/registry.py` 的 `_REGISTRY` 注册

密钥字段名若为 `management_key` / `token` / `password` / `secret` / `api_key`，会自动加密入库（需 `cryptography` + `MASTER_KEY`）。
