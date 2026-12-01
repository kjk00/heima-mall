# 登录 MVP 独立测试报告

本文为修复前的测试快照，保留原始 3 个 xfail 证据；后续安全策略与去除标记后的回归结果见[登录修复记录](login-fixes-2026-11-29.md)。

日期：2026-11-28。范围：手机号验证码、微信网站 OAuth、JWT 双令牌、Cookie 会话及完整前端脚本的异常路径。本任务仅新增测试与报告，没有修改认证运行代码。

## 实际结果

| 执行内容 | 实际结果 |
| --- | --- |
| 既有 tests/test_auth_mvp.py 基线 | 33 passed，6 subtests passed，1 warning，5.27 秒 |
| 新增 tests/test_auth_mvp_independent.py | 32 passed，3 strict xfailed，70 subtests passed，1 warning，5.49 秒 |
| 新增 Node 完整脚本正常场景 | 8 个场景通过，由上述新增 Python 用例执行 |
| P1 两后端禁用 xfail 后复现 | 2 failed；均在最后的账号安全断言失败 |
| P2 Node 网络失败独立复现 | 退出码 1；在旧 user UI 应清空的断言失败 |

警告为既有 Starlette/httpx 弃用提示。没有将 3 个 xfail 计为通过；目前不能因正常用例通过而宣称登录安全验收完成。

新增 35 个 Python 用例，其中 26 个双适配器 HTTP 用例（含 2 个已知失败），1 个 WSGI 并发用例，3 个 JWT 边界用例，3 个 provider/挑战异步用例，2 个 Node 驱动用例（含 1 个已知失败）。Node 的 8 个场景已包含在 Python 执行结果中，不重复相加。

## 运行命令

    .venv/bin/python -m pytest -q tests/test_auth_mvp.py
    .venv/bin/python -m pytest -q -rx tests/test_auth_mvp_independent.py
    node tests/test_auth_mvp_independent_browser.js

保留失败断言的独立复现命令：

    .venv/bin/python -m pytest -q --runxfail tests/test_auth_mvp_independent.py::IndependentAuthWSGITests::test_verified_phone_owner_is_not_exposed_to_preregistrants_password_or_session tests/test_auth_mvp_independent.py::IndependentAuthFastAPITests::test_verified_phone_owner_is_not_exposed_to_preregistrants_password_or_session
    node tests/test_auth_mvp_independent_browser.js --known-refresh-network-failure

## 覆盖与隔离

- 测试复用既有登录 fixture 的初始化及 HTTP 适配器辅助方法，不继承既有测试类，也不重复收集原有用例。
- WSGI、FastAPI 均使用每用例临时 SQLite、受控短信/微信 provider；没有发真实短信、兑换真实微信 code、连接真实商城库或使用真实密钥。
- JWT：逐一缺失必填 claim；issuer/audience/type/use；字符串/整数/bool 边界；sub、sid、jti 格式；iat/exp/nbf 时间边界；超长和非字符串令牌；跨账号 sid/sub 绑定。
- 会话：refresh 只接受正确类型的 HttpOnly Cookie；刷新不延长数据库绝对期限；退出一个账号不撤销另一个账号；无效 Authorization 不能回退至有效 Cookie。
- Cookie/CSRF：分别检查 access/refresh 的 Secure、HttpOnly、SameSite、Path 和 JSON 不泄漏令牌；跨源、Origin:null、缺少请求头的 refresh/logout 均拒绝且不改变会话；未配置 JWT 时所有新 provider 入口先明确失败。
- OTP：重发使旧码失效；验证码与手机号绑定；短信发送未完成时不能登录；发送任务取消会清理未就绪 challenge；发送超时、连接错误和非 200 脱敏。
- OAuth：过期 state 不访问 provider；兑换失败后 state 仍一次性消费；相同已验证 openid 复用身份并撤销旧 JWT；同一 state 并发仅一个成功；非法/错误/超时 provider 返回不会当成成功身份。
- 前端：加载完整 app.js、pages.js、search.js，执行真实 initialize 和已注册的表单/按钮处理器；验证 options 初始化顺序、配置失败密码回退、短信发送失败、错误 OTP 保留可重试窗口、不安全微信跳转拒绝、OAuth 不完整/拒绝时清 URL 与显示登录窗口、refresh HTTP 失败清理旧 UI。
- 完整脚本测试复用 tests/test_pages.js 的 DOM/network harness，并补齐 account_features.js 在商城中提供的 checkoutCartChanged 回调替身；没有通过吞异常来忽略缺失依赖。它仍不是实际浏览器布局、原生 Cookie 策略或微信扫码 E2E 测试。

## 未修复问题

### AUTH-P1-001：未验证手机号预注册者仍可访问后来经短信验证的同一账号

两个 HTTP 后端均复现：

1. 使用受害者测试手机号和攻击者已知密码调用密码注册；接口实际返回 201，并签发 legacy Cookie。
2. 用 stub 短信 provider 提供的正确验证码模拟手机号真实持有者完成短信登录。
3. 使用注册时保留的 legacy Cookie 再访问 /api/auth/me，实际仍为 200。
4. 获取正常图形验证码并使用预注册密码登录，实际仍为 200。

最后的测试安全断言明确要求旧 legacy 会话与预注册密码均不能继续访问；实际与预期如下：

    actual   = {old_legacy_session: 200, preregistered_password: 200}
    expected = {old_legacy_session: 401, preregistered_password: 401}

已使用 --runxfail 确认：注册状态 201、短信验证、图形验证码读取等所有前置均成功，两个后端真正失败位置都是上述最后安全断言，而不是被前置错误“误标已知失败”。

对应测试为 test_verified_phone_owner_is_not_exposed_to_preregistrants_password_or_session，使用 pytest.mark.xfail(strict=True)。原因与审查代理发现一致：按未验证 users.phone 自动合并，保留攻击者密码与旧会话。应在真实开放短信自动合并账号前解决身份归属及旧凭证处置策略；本轮未改运行代码。

### AUTH-P2-002：refresh 网络异常保留旧账号与购物车 UI

完整脚本 harness 复现：已有 user={id:42}、购物车 count=1，受保护请求先返回 401，随后 refresh fetch 因网络错误拒绝。api 直接抛网络异常，绕过统一 401 清理，实际旧 user 和购物车仍保留。

对应 Node 回归在 state.user 应为 null 的真实断言失败；Python 驱动用例 test_refresh_network_failure_clears_old_account_ui 使用 strict xfail。正常的 refresh HTTP 401 清理场景则真实通过，未与网络错误混为一谈。

此问题是客户端旧 UI/账号状态清理缺陷，不代表服务端允许失效令牌继续访问。未修改运行代码。

## xfail 管理

三个已知失败都有明确安全/行为断言和缺陷编号，strict=True 意味着修复后意外通过会令测试失败，提醒移除或调整该标记，不能静默遗留。本报告所列问题仍未修复；正常 32 个用例的通过不覆盖这两个风险。

## 未验证范围

- 真实短信供应商投递、真实微信开放平台扫码/域名配置、HTTPS 部署和浏览器原生 Cookie 行为。
- 本任务默认不连接 MySQL；已有 tests/test_auth_mvp_mysql.py 是显式开关的独立临时 MySQL 库测试，本轮没有执行。
- 多 worker/多机 OTP 与 OAuth challenge 共享（文档明确不支持）、真实网络压测、跨标签页刷新体验、完整人工浏览器验收。
- 未提供真实身份或业务数据，因此未进行线上账号合并迁移或真实用户密码/会话处置。

## 交付文件

- tests/test_auth_mvp_independent.py
- tests/test_auth_mvp_independent_browser.js
- reports/login-independent-test-2026-11-28.md
