# 登录 P1 / P2 修复与统一回归

完成日期：2026-11-29（Asia/Shanghai）。本轮延续 2026-11-28 的登录审查发现，在用户授权继续修复后修改运行代码、更新安全回归并完成独立复审和全项目验证。原始发现与修复前失败证据保留，不覆盖历史结果。

## 修复结果

### AUTH-P1-001：阻止未验证手机号自动合并

`app/auth_mvp.py` 的 `_identity_login()` 不再将 `users.phone` 相同作为复用旧密码账号的充分依据：

- 已有身份必须具有可信的 `credentials` 记录和正数 `verified_at`；孤儿凭证、手机号与所属用户不一致、凭证归属异常均拒绝。
- 锁定用户后重新读取用户及凭证，再核对归属、验证状态、用户启停与管理员限制，避免沿用锁前状态签发会话。
- 手机号仅存在于未绑定短信身份的旧密码账号时，正确 OTP 也返回 409，提示“该手机号已有密码账号，尚未绑定短信登录，请使用账号密码登录或联系客服核实”。不新建绑定或 JWT，不改旧密码、会话、资料或资产。
- 新手机号可正常创建独立用户、可信凭证和 JWT；已有可信手机/微信凭证继续登录原用户。用户、凭证及会话仍在一个事务内处理，提交后才设置 Cookie。

这是阻止新自动合并的保守策略，而不是让短信持有人接管旧账号。旧身份保留密码与会话符合当前策略，因为短信请求没有获得该身份或其资产。真正的旧用户也可能获得 409；本期未新增找回、自助绑定或资产合并流程。正确 OTP 在进入业务事务前即消费，冲突或事务失败后需重新获取，不能重放。

### AUTH-P2-002：refresh 网络失败统一清理旧状态

`app/static/app.js` 中共享 refresh Promise 的网络拒绝分支转换为刷新失败，继续执行原受保护请求的 401 清理。用户、购物车、订单列表、私人对话框和功能缓存都会清理；不会由网络异常提前跳过。

保持已有约束：重叠请求共享一次刷新、成功后原请求最多重试一次、失败后释放共享 Promise，允许后续独立请求重新尝试。网络失败后的界面清理不代表服务器上的会话已经被撤销。

## 自动化与独立验证

原 3 个 strict xfail 已移除并转为普通回归。P1 测试按新安全策略验证“拒绝合并且原身份不变”，而不是继续要求短信登录成功后撤销旧身份。还同步修改可选 MySQL 用例，避免默认跳过掩盖旧的自动合并预期。

| 验证 | 实际结果 |
| --- | --- |
| 登录专项，测试代理最终稳定版本 | 78 passed、2 skipped、100 subtests passed，无 xfail |
| 主代理最终全项目回归 | **439 passed、28 skipped、226 subtests passed，无失败、无 xfail**；58.04 秒 |
| 主代理真实本机 MySQL 随机隔离库 | **2 passed**；2.90 秒，测试库自动清理 |
| 主代理原有 Node 登录契约 | 通过 |
| 主代理完整页面脚本 harness | **11 scenarios passed**，已包含在 Python 测试执行中，不重复相加 |
| 主代理 refresh 网络失败/并发清理/恢复专项 | 通过 |
| `git diff --check`、目标 Python 编译及 Node 语法检查 | 通过 |

每套 Python 结果仅出现既有 Starlette TestClient/httpx 弃用警告。全项目 28 项跳过包括显式关闭的外部服务测试，不计为通过。MySQL 专项首次因沙箱拒绝本机连接，未完成测试；获准后重新执行实际通过，未修改商城业务库。

最终全项目命令：

```bash
MYSQL_TESTS=0 MYSQL_ASYNC_TESTS=0 MYSQL_AUTH_TESTS=0 MONGODB_TESTS=0 SEARCH_INTEGRATION_TESTS=0 PRODUCT_SERVICES_TESTS=0 REDIS_TEST_URL= .venv/bin/python -m pytest -q
```

认证及前端专项命令：

```bash
.venv/bin/python -m pytest -q tests/test_auth_mvp.py tests/test_auth_mvp_independent.py tests/test_auth_mvp_mysql.py
MYSQL_AUTH_TESTS=1 .venv/bin/python -m pytest -q tests/test_auth_mvp_mysql.py
node tests/test_auth_mvp_browser.js
node tests/test_auth_mvp_independent_browser.js
node tests/test_auth_mvp_independent_browser.js --refresh-network-failure
```

独立复审分别在两套 HTTP 适配器验证数据完整快照、OTP 消费、异常凭证、管理员/停用边界及真实会话写入后注入异常的回滚；另完成 8 轮注册与短信创建竞争、4 组实际 `api()` Node VM 实验，未确认新的阻断缺陷。详见[修复独立复审](login-fixes-review-2026-11-28.md)。这些临时实验不计入 pytest 数量。

## 变更文件

- 运行代码：`app/auth_mvp.py`、`app/static/app.js`。
- 回归：`tests/test_auth_mvp.py`、`tests/test_auth_mvp_independent.py`、`tests/test_auth_mvp_independent_browser.js`、`tests/test_auth_mvp_mysql.py`。
- 当前行为文档：`docs/LOGIN_MVP.md`、`README.md`。修复前报告添加后续记录链接，保留原发现和结果。

## 上线与历史数据边界

- 本补丁阻止新的错误合并，**不能从现有三表自动识别历史错误绑定**。若旧自动合并版本曾上线，其错误凭证同样带正数 `verified_at`；部署前需核实相关账号，再依据明确的业务归属处理密码、会话及资产。本轮没有读取或重分配真实账号，也没有批量撤销既有会话。
- 未重启商城服务、未迁移商城业务库或重建真实图片索引；MySQL 写入仅限随机测试库。
- 仍使用受控短信/微信供应商；未验证真实短信投递、微信扫码、生产 HTTPS、浏览器原生 Cookie 或视觉端到端。完整脚本 harness 和 Node VM 不等同实际浏览器验收。
- 单 worker 的 OTP/OAuth challenge 与跨标签页 refresh 竞争等既有限制继续适用；此次通过不等同于对所有认证风险或生产环境的全面安全认证。
