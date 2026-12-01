# 登录 Phase 1 MVP 代码审查

本文保留修复前的发现与复现证据；后续处理及当前回归结果见[登录修复记录](login-fixes-2026-11-29.md)。

日期：2026-11-28。审查范围为当前共享工作区的登录后端、前端、三表迁移和会话边界。本次为只读审查；仅新增本报告，未修改运行代码、其他代理测试、真实商城数据库或服务，也未调用真实短信或微信。

## 结论

确认 **1 项 P1、1 项 P2**。P1 涉及未验证手机号密码账号与已验证短信身份的自动合并，会保留预注册者的已知密码和旧会话，登录功能因此**尚未通过安全验收**。JWT 签名/类型校验和既有测试通过不能抵消此账号归属问题。

P2 由独立登录测试代理先发现，本审查用单独 Node VM 复核。两项均已向主代理和登录测试代理同步。按本轮测试/审查职责，本报告不宣称已修复。

## P1：首次短信验证继承未验证密码账号，预注册者保留访问权

位置：

- app/auth_mvp.py:250–275，特别是 253–254 按 users.phone 查找旧用户，以及 273–275 绑定新凭证并签发会话。
- app/logic.py:145–154，公开密码注册不验证手机号即可建立账号与 legacy 会话。
- app/auth_mvp.py:183–187，新 JWT 登录只撤销旧 JWT Web 会话，不清理同用户 legacy 会话。

触发条件和证据：

1. 预注册者知道受害者手机号，以该号码和自己选择的密码调用 POST /api/auth/register，不需要持有该手机号。响应为 201，得到 user_id=1 和 legacy Cookie。
2. 手机号真实持有者通过受控短信供应商接收正确 OTP，调用 POST /api/auth/sms/login。响应为 200，也得到 user_id=1；后端把该手机凭证绑定到预注册账号。
3. 预注册者保存的旧 legacy Cookie 调用 /api/auth/me 仍返回 200。
4. 预注册者再用原来选择的密码和一次有效图形验证码调用密码登录，仍返回 200。图形验证码不证明手机号归属。

本审查用临时 SQLite、真实 WSGI 请求、AsyncMock 短信传输独立复现，输出：

    register_status: 201
    attacker_id: 1
    verified_sms_status: 200
    victim_id: 1
    attacker_existing_session_after_verification: 200
    attacker_known_password_login_after_verification: 200
    sessions: legacy + jwt + legacy（均为 user_id=1）

主代理也在两套 HTTP 后端的临时 SQLite fixture 独立复核：注册 201 → 短信登录 200 且同用户 → 保存的旧 Cookie /me 仍 200，原密码哈希仍能验证预注册密码。此问题不依赖绕过 OTP、伪造 JWT 或窃取 Cookie。

影响：真实手机号持有者之后使用的账号与预注册者持续共享。预注册者能继续访问该用户的已授权功能；即使仅撤销旧 Cookie，保留已知密码仍允许重新进入。仅给新表加唯一约束或增加 refresh 轮换不能解决身份归属。

最小修复方向：明确区分未验证手机号密码身份与已验证手机号凭证，禁止只凭 users.phone 相同就保留原登录能力并自动合并。可选实现包括要求已认证的旧账号显式验证并绑定，或在首次手机验证接管未验证账号时，以同一事务失效未验证密码并撤销该用户全部旧会话，再签发新会话。旧账号若含业务资产，需要明确数据归属/恢复策略，不能静默把预注册数据当成受害者已确认资料。修复后需同时断言旧 Cookie 不能访问、已知旧密码不能重登。

已核对边界：现有管理员在 _identity_login 中被拒绝，停用用户也被数据库状态检查拒绝；admin_setup 会撤销目标用户全部会话。当前证据不足以声称存在管理员验证码绕过或停用账号复活，故不扩大该结论。

## P2：refresh 网络拒绝跳过前端未登录清理

位置：app/static/app.js:63–84，特别是 69–71 的刷新 Promise 缺少网络异常处理。

触发条件：受保护请求先返回 401，随后 /api/auth/refresh 的 fetch() 因断网等原因拒绝。await authRefreshPromise 直接抛异常，执行不到下面的 401 清理分支。

独立测试代理使用完整页面脚本 harness 发现；本审查另提取实际 api() 函数，在单独 Node VM 中令 /cart 返回 401、refresh 抛出 TypeError('Failed to fetch')。结果：

    error: Failed to fetch
    user: {id: 7}
    cart: {items: [{name: 旧购物车}]}
    cleanupCalls: 0

影响：服务端并未继续授权，不能描述为认证绕过；问题是浏览器仍展示旧账号状态、旧购物车以及可能已打开的私人界面，与“刷新失败按未登录处理”的行为约定不一致。

最小修复方向：捕获共享刷新 Promise 的网络拒绝并统一进入原始 401 的用户/购物车/对话框/功能缓存清理分支；可以保留独立网络错误提示。补充 refresh HTTP 失败、网络拒绝以及多个等待请求都完成清理的测试，并保留同页面只刷新一次和原请求最多重试一次的约束。

## 已核对且未确认新缺陷的边界

- JWT 固定使用 HS256，必须包含 issuer、audience、subject、session ID、JTI、签发/过期时间和 token_use；access 与 refresh 的 typ 和用途分别检查。服务端再核对数据库中 kind=jwt 的会话、用户与启停状态。
- legacy 会话查询和退出删除均限定 kind=legacy；JWT sid 不能充当旧会话 Cookie。密码变更会删除该用户全部会话。除上述 P1 外，未确认新的跨类型会话绕过。
- refresh 的读取、当前 hash 比较、替换或重放撤销置于数据库事务中；SQLite 使用 BEGIN IMMEDIATE，MySQL 现有事务约束包含串行化守卫/用户行锁。未把未检查 UPDATE rowcount 本身报告为竞争漏洞，因为实际事务在该更新前已完成串行化。
- 对真实 AsyncDatabase 临时 SQLite 的受控取消实验：在实际 UPDATE sessions SET refresh_hash 已执行但事务提交前挂起并取消任务，事务回滚后保存的 hash 等于原值；原 refresh 随后可成功重试并轮换。实验只覆盖该取消点，不是所有网络/驱动/提交故障的证明。
- OTP 仅保存 HMAC 摘要，六位随机码有过期、五次尝试和发送/登录限流；正确码在锁内一次性消费，供应商失败不会武装可登录验证码。未发现验证码回显、固定验证码或调试登录入口。
- OAuth state 有时效、一次性消费，并绑定 HttpOnly nonce Cookie；仅在校验 state 后服务端交换授权码，不接受客户端提交 openid 建号。微信身份以 appid:openid 记录，不按昵称等字段自动合并。
- 两个 HTTP 后端的 API 写请求均要求自定义请求头，并检查存在的 Origin；项目未为这些接口开放跨域授权。JWT Cookie 为 HttpOnly、SameSite=Lax，生产 Secure 仍需按配置启用。
- 微信未绑定手机号的内部占位在公共用户与设置响应中转为空字符串；普通密码手机号输入不能使用该占位值。后台受权限保护的用户/订单/客服管理原始数据查询另有内部展示，不等同于公共接口泄漏。
- schema 采用新增 credentials 和 sessions 列的增量方式，旧 sessions 默认 legacy。同步/异步 MySQL schema 与迁移脚本包含对应结构。此次没有再次运行真实 MySQL；主代理此前的两个随机隔离 MySQL 验证由其结果及报告单独记录。

## 执行结果与未覆盖范围

本审查实际执行：

    .venv/bin/python -m pytest -q tests/test_auth_mvp.py
    33 passed，6 subtests passed，1 warning（既有 Starlette/httpx 弃用提示）

    临时 SQLite / WSGI 预注册接管复现：确认
    独立 Node VM refresh 网络拒绝旧态复现：确认
    临时 AsyncDatabase / SQLite 提交前取消回滚实验：通过

现有认证专项全绿只代表既有断言通过；P1 与 P2 的缺失断言已交给独立测试代理补充，不应把专项绿灯写成安全验收通过。

本期已记录的限制包括单 worker 的进程内 OTP/OAuth challenge 与限流、跨标签页同时刷新可能触发重放撤销、仅 Web 端以及未实现手机号绑定/资产合并。它们不重复计为新发现。真实短信供应商、真实微信扫码、生产 HTTPS/代理部署、浏览器视觉与真实端到端、跨进程负载以及提交完成后网络中断等均未由本审查实际验证。
