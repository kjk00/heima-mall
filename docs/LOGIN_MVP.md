# 登录 Phase 1：单 Web 端 MVP

本阶段增加手机号短信验证码、微信开放平台网站扫码登录及可撤销 JWT 双令牌。现有密码注册、密码加图形验证码登录、管理员权限和已有 Cookie 会话继续兼容。真实短信和微信凭据尚未配置时，接口返回明确的 503，页面将相应入口禁用；没有默认验证码、验证码回显、模拟发送成功或内置绕过身份验证的开发接口。

2026-11-28 审查发现的账号自动合并与 refresh 网络异常旧状态问题，后续修复采用下述身份冲突拒绝与统一刷新失败清理规则。原发现保留于[登录代码审查报告](../reports/login-code-review-2026-11-28.md)，2026-11-29 完成的修复与回归结果见[登录修复记录](../reports/login-fixes-2026-11-29.md)。这些回归不代替真实供应商、HTTPS 或浏览器端到端验收。

## 核心三张表

- users：既有用户资料、启停及店铺/管理员权限。为兼容旧账号，users.password_hash 保留用于旧密码登录；本阶段不擅自迁移或删除密码列。短信/微信自动创建的账号使用不可知的随机密码哈希，不能通过猜测固定初始密码登录。
- credentials：经验证的身份绑定，provider 为 phone 或 wechat，(provider,identifier) 唯一，verified_at 必须为有效的正数时间。短信验证只登录已有可信 phone 凭证对应的账号，或在手机号未占用时创建新账号及凭证；不按 users.phone 相同自动合并旧密码账号。wechat 只接受服务端向微信交换获得的 appid:openid，不根据前端 openid、昵称、手机号或 UnionID 自动合并账号。
- sessions：兼容旧 opaque 会话，同时新增 kind、refresh_hash、client。JWT 会话的 token_hash 保存 sid 的 SHA-256，refresh_hash 保存当前 refresh JWT 的 SHA-256；旧会话只由 kind=legacy 的查询读取，JWT sid 不能作为旧 Cookie 使用。新 Web 登录撤销同用户之前的 JWT Web 会话，旧密码会话保持兼容。

已有 users.phone 为唯一且非空的 11 字符列。为避免破坏旧 SQLite 外键及 MySQL 结构，微信未绑定手机号时使用 w 加 10 位十六进制字符的内部唯一标识，发生唯一冲突会重新生成。它不能拨打，也不能通过手机号输入校验；公共用户和设置接口均返回空字符串，页面显示“未绑定手机号”，结算仍要求填写真实收货电话。后续绑定手机号及身份合并不在本期范围内。

若手机号只出现在旧密码账号、尚无已验证 phone 凭证，短信验证码即使正确也返回 409，提示使用账号密码登录或联系客服核实，不插入绑定、不转移资料和业务资产、不修改旧密码或会话。正确 OTP 仍为一次性消费，冲突后不能重放。此限制也适用于真正的旧用户；本期未提供自助绑定或账户申诉接口。损坏、未验证、孤儿或手机号不一致的凭证同样拒绝登录。若此前自动合并版本已经上线，既有三表不足以追溯区分历史错误合并，部署前需核实相关账号，不能把本补丁视为历史账号及已泄露会话的自动修复。

SQLite、同步 MySQL、异步 MySQL 都通过增量迁移新增 credentials 并扩展 sessions，保留用户、库存、订单及既有会话；升级前仍应备份。正常初始化会升级 schema；若生产运行账号设置了 MYSQL_INITIALIZE_SCHEMA=0，应由具备 DDL 权限的维护流程先完成升级，再恢复受限账号运行。本次开发测试没有迁移实际商城库。SQLite 到 MySQL 迁移脚本同步包括 credentials 和新的会话列。

## 配置与启动

安装 requirements.txt（或项目主依赖）；JWT 使用 PyJWT，固定 HS256，并校验 issuer、audience、exp、iat、sub、sid、jti、token_use 及独立的 access/refresh typ。将以下配置写入本地 .env，禁止提交真实密钥：

| 配置 | 要求 |
| --- | --- |
| AUTH_JWT_SECRET | 至少 32 字节、随机、持久保存的服务端密钥；更换将使现有 JWT 失效 |
| SMS_GATEWAY_URL | 管理方可信 HTTPS 短信中继地址，不得带 URL 凭据/查询参数 |
| SMS_GATEWAY_TOKEN | 短信中继 Bearer 密钥 |
| WECHAT_APP_ID / WECHAT_APP_SECRET | 微信开放平台已审核的网站应用配置，不是小程序 AppID |
| WECHAT_REDIRECT_URI | 已在微信配置域名的 HTTPS 站点根路径，例如 https://mall.example/，无查询参数/片段 |
| COOKIE_SECURE | HTTPS 生产环境必须设置为 1 |

短信中继契约：POST JSON {phone,code,expires_in}，请求头 Authorization: Bearer <SMS_GATEWAY_TOKEN>；中继应真正向供应商提交短信，仅在供应商已接受时返回 HTTP 200，其他状态均视为发送失败。这里提供中继接入，不内置任何供应商账号，也没有执行真实短信发送。

启动请使用单工作进程：`.venv/bin/python run.py --backend fastapi --workers 1`。所有认证、图片并发及请求准入限流都要求单进程，即使短信和微信未启用，启动脚本也会拒绝其他 worker 数量。验证码、发送/尝试限流及 OAuth challenge 是有界单进程临时内存，服务重启后失效。不能将该 MVP 宣称为多进程/多机短信认证；扩展前须迁移到具备原子消费/全局限流的共享存储。WSGI 在单进程内用锁保护线程共享状态。

## 接口与浏览器流程

| 请求 | 行为 |
| --- | --- |
| GET /api/auth/options | 返回密码、短信、微信及 JWT 是否配置，不暴露配置值 |
| POST /api/auth/sms/send | 接收 {phone}；六位验证码有效 5 分钟，单手机 60 秒一次、每小时 10 次、每 IP 每分钟 5 次 |
| POST /api/auth/sms/login | 接收 {phone,code}；最多 5 次错误尝试，正确码原子消费；登录可信手机凭证对应账号或创建新普通用户，未绑定旧密码账号返回 409 |
| POST /api/auth/wechat/start | 签发随机 state 和 HttpOnly 浏览器绑定 Cookie，返回微信官方扫码授权地址 |
| POST /api/auth/wechat/login | 接收 {code,state}；校验浏览器绑定、有效期、一次性 state，再由服务端交换身份 |
| POST /api/auth/refresh | 仅从 HttpOnly refresh Cookie 读取令牌；原子轮换，旧 refresh 重放撤销整个会话并清理 Cookie |
| POST /api/auth/logout | 撤销 Cookie 或有效 Bearer access 对应 JWT 会话，同时清理新旧 Cookie |
| GET /api/auth/me | 校验有效 access JWT、数据库会话、用户启停状态；保留真正的 legacy 会话兼容 |

短信/微信不得用来绕过管理员密码加图形验证码：已有管理员手机号会被这些新登录入口拒绝。

access 15 分钟，refresh 绝对有效期 7 天（轮换不无限延长）。两个令牌均放 HttpOnly、SameSite=Lax Cookie；refresh 限定 /api/auth 路径，页面不向 localStorage/sessionStorage 写令牌，也不把 refresh 返回 JSON。浏览器遇到受保护请求 401 时共享一次刷新 Promise，成功后最多重试原请求一次；刷新 HTTP 失败或网络拒绝均按未登录处理，清空用户、购物车、订单和功能缓存并关闭私人窗口，失败后共享 Promise 会释放以允许后续独立请求重新尝试。一个页面之外的多标签页同时刷新可能被当作重放而要求重新登录，这是本期单 Web 客户端限制。

微信使用 snsapi_login 网站扫码模式。官方回到根页面后，前端先从地址栏移除 code/state，再把它们提交至服务端；不信任 URL 里的 openid。state 与 HttpOnly Cookie 同时匹配才消费，5 分钟失效且不能重放。正式联调需要真实的已审核网站应用、域名及 HTTPS；当前自动化用 provider stub 验证流程，不代表已经扫码连接真实微信。

## 验收

- .venv/bin/python -m pytest -q tests/test_auth_mvp.py tests/test_auth_mvp_independent.py：两套 HTTP 后端覆盖可信手机凭证复用、未绑定旧账号冲突、一次性/错误/过期/限流、JWT 类型/签名/到期、刷新重放、登出、用户停用、微信状态绑定及分片响应，并执行完整前端脚本异常回归。
- MYSQL_AUTH_TESTS=1 .venv/bin/python -m pytest -q tests/test_auth_mvp_mysql.py：可选真实 MySQL 验收，需要本机 MySQL 建库权限；仅创建随机临时库并自动清理，覆盖同步/异步旧 schema 升级与认证闭环，默认跳过。
- node --check app/static/app.js：前端语法校验；node tests/test_auth_mvp_browser.js 校验刷新并发合并、最多重试一次、表单字段切换、OAuth 清理 URL 先于提交；本轮原生浏览器工具出现 AX 状态失效，未完成真实浏览器端到端验收；已有受控 Node 测试覆盖上述流程以及短信发送倒计时、提交和配置获取失败回退，不能把这些测试等同于真实浏览器验收。

测试使用隔离 SQLite/随机 MySQL 测试库、受控短信/微信 stub，不访问真实用户短信、微信账号或商城业务库。外部供应商配置、微信资质审批、HTTPS 部署、手机号绑定及多实例挑战共享不属于已验证交付。
