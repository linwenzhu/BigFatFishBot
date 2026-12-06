# D16 管理台用户名密码登录验收

## 目标与边界

把管理台从“复制长管理凭证”改为固定用户名 + 密码登录，同时保留旧 `BFF_V2_ADMIN_KEY` 对运维脚本的兼容。只改管理认证、会话和管理台登录页；不触碰人格、模型 Provider、记忆、时间感知、微信和 QQ 通信。

## 设计

- 密码用 `hashlib.scrypt`（N=16384、r=8、p=1、32 字节）加 16 字节随机盐哈希；文件不含明文密码。
- 私有文件：`state/admin-auth.json`，0600；会话文件：`state/admin-sessions.json`，0600。
- 会话 token 为随机 32 字节 cookie；磁盘只保存 token 的 SHA-256 哈希、CSRF、过期时间、认证 epoch 和用户名，不保存原始 token。
- 默认用户名 `admin`；密码至少 12 位，由本机交互式命令设置。
- 未勾选“记住登录”：服务端 12 小时，浏览器会话 cookie；勾选后：30 天，`Max-Age=2592000`。
- Core 重启时从 `admin-sessions.json` 重新加载未过期会话，cookie 继续有效；密码修改递增 epoch 并删除会话文件，旧会话失效（重启 Core 后生效）。
- 登录失败沿用每分钟全局 10 次、单来源 6 次限流；CSRF、操作确认、审计和本机回环限制不变。
- 旧 `POST /v2/admin/login {"credential": "..."}` 继续可用；新登录为 `{"username","password","remember"}`。

## 本机命令

```sh
/path/to/app/.venv/bin/bigfatfish-v2 admin-password \
  --auth-file "/path/to/state/admin-auth.json"
```

命令交互式读取用户名（默认 `admin`）和两次密码，不把密码放入命令行参数、shell 历史或日志。修改密码后重启 Core。

旧管理凭证仍保留在私有 `core.env` 的 `BFF_V2_ADMIN_KEY`，只供现有脚本兼容，不需要删除。

## 测试

- 新增测试通过：密码登录、错误密码、记住 30 天、默认浏览器会话 cookie、退出后会话失效、新 Core 实例恢复记住会话、旧凭证兼容、失败限流、过期会话、密码文件只含哈希。
- 全量：**375 passed, 2 skipped**。
- 前端：`npm --prefix web run build` 通过；登录页含用户名、密码、记住登录，`autocomplete="username"` / `autocomplete="current-password"`。
- 未做真实浏览器密码管理器自动填充和手机端验收；未部署生产。

## 回滚

1. 恢复上一版 `app/src`、site-packages 和 `web/dist`，重启 Core。
2. 新认证文件是增量私有文件：删除 `state/admin-auth.json` 与 `state/admin-sessions.json` 即回到只使用 `BFF_V2_ADMIN_KEY` 的旧登录方式。
3. 旧 key 未被修改，现有运维脚本无需回滚。
4. 备份原 `core.env`、`services.json`、`dual.json`、`web/dist` 后再发布。

## 发布前待作者批准

- 设置生产密码并确认用户名。
- 部署新代码与 web/dist。
- 验证旧脚本 key 登录、新用户名密码登录、记住登录、退出、错误密码限流、Core 重启会话恢复。
