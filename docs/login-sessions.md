# 登录状态、Cookie 与 Redis Session

普通密码登录、店铺管理员登录和超级管理员登录使用不透明的随机 Session ID。浏览器只保留 Cookie，服务端通过 Session ID 的 SHA-256 摘要读取会话；密码、密码哈希、原始 Cookie 和权限信息不放入 Redis。

| 入口 | Cookie | 会话范围 |
| --- | --- | --- |
| 商城密码登录 | heima_session | 公共 Web |
| /admin/login | heima_store_session | admin-store |
| /admin/super-login | heima_super_session | admin-super |

Cookie 使用 HttpOnly、SameSite=Lax、Path=/，有效期为登录后七天。HTTPS 部署须配置 COOKIE_SECURE=1；本机 HTTP 开发使用 COOKIE_SECURE=0。服务端同样按七天绝对期限校验，不会因为刷新页面或回填缓存再延长七天。主动退出、修改密码、禁用账号或撤销权限仍会使相关会话失效。

## Redis 与持久化

Redis 保存共享的会话元数据：版本、会话类型、用户 ID、会话范围和绝对到期时间。每个数据库使用独立命名空间，每个会话键使用摘要。TTL 不超过数据库会话的剩余有效期。

MySQL 的 sessions 表继续作为持久化与撤销的权威来源。每次认证都核对数据库中的会话、范围、到期时间和用户当前状态，不能凭 Redis 缓存中的旧记录直接授权，也不从 Redis 重建数据库会话。因此本实现**不减少数据库认证查询**；它提供共享会话缓存、丢失后的恢复能力和有界的 Redis 故障处理。MySQL 不可用时受保护业务返回服务异常，不凭缓存放行。

登录、注册和修改密码的事务提交后才发布新会话缓存。退出先撤销数据库记录，再尽力删除对应缓存。即使 Redis 删除失败，或并发读取稍后回填旧缓存，旧 Cookie 也不能再次通过数据库校验。旧缓存会在访问时清理或随 TTL 到期。

Redis 读写采用短超时、关闭自动重试，故障后熔断三十秒并回源数据库，不删除浏览器仍有效的 Cookie。FastAPI 使用异步 Redis 客户端并在退出时关闭连接池；旧 WSGI 使用同步客户端和有界线程调用，避免跨事件循环复用异步连接。同步网络操作本身仍受 socket 超时约束，协程超时不能强制杀死已经进入线程的操作。

默认复用 REDIS_URL，使用独立的 heima:session 命名空间。可通过 SESSION_REDIS_URL 指定独立 Redis；显式设为空会禁用会话缓存并保留数据库认证。不得将真实 Redis 密码或完整连接 URI 写入日志、前端、文档或 Git。

项目 docker-compose.yml 已为 Redis 配置 AOF 和数据目录映射。部署时应继续保证 Redis 数据目录持久化、访问权限、内存与淘汰策略正确；共享 Redis 并不等于异地备份。当前其他认证和请求限流仍有进程内状态，因此这次改动不取消 workers=1 的约束。

超级管理员可通过 GET /api/admin/diagnostics 的 sessions 字段查看缓存模式、可用状态及命中、失败、写入计数，不会得到 Session ID 或用户清单。

## 后台入口恢复

直接打开旧版 /admin 时，先保留原有公共管理员会话的兼容行为；如果公共身份无权限或未登录，再分别检查店铺与超级管理员会话。只有一种有效时自动进入对应范围；两种都有效时显示选择；查询服务异常时保留重试，不误报会话过期。显式 scope 的页面始终只使用对应 Cookie。

刷新或重开浏览器应使用同一个站点主机。localhost 与 127.0.0.1、不同域名及无痕窗口不共用普通窗口的 Cookie；浏览器设置为退出时清除站点数据也会清除登录状态。已过期或主动退出的会话不能靠缓存恢复。

原有可选短信、微信 JWT 登录继续保持原有数据库校验、刷新轮换与重放撤销流程，作为兼容路径；本次 Redis 接入覆盖三种密码 Session，不将 JWT 转换为不透明会话。

## 验证

tests/test_session_persistence.py 覆盖两种 HTTP 适配器的持久 Cookie、新客户端与应用重建、真正过期、退出撤销和范围隔离。tests/test_redis_sessions.py 覆盖共享会话读写、事务提交后发布、丢失回填、故障降级、缓存投毒、改密与停用后撤销、跨范围拒绝。tests/test_session_store.py 覆盖 Redis 存储层的期限、数据校验、超时、取消和熔断。后台入口恢复场景在 tests/test_admin_login.js 中验证。
