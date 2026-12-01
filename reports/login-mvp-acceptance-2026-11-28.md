# 登录 Phase 1 MVP 验收记录

日期：2026-11-28。三个子任务分别负责登录开发、图片功能测试、图片代码质量审查；主代理进行了独立认证审查、真实临时 MySQL 迁移测试和最终全量回归。代码及报告均保留在当前工作区，未发布到实际商城服务。

## 已实现范围

- 手机号短信验证码登录/创建普通账号，以及微信开放平台网站扫码登录的服务端与浏览器接入。外部供应商未配置时，页面禁用相应入口，接口明确返回不可用。
- Access JWT 15 分钟、Refresh JWT 绝对会话期 7 天，均通过 HttpOnly Cookie 保存；刷新轮换、重放撤销、主动退出与用户停用校验。旧 opaque 会话与 JWT 会话按 kind 隔离。
- users、credentials、sessions 三张认证核心表；保留旧密码登录、管理员图形验证码及已有业务数据兼容，支持 SQLite、同步 MySQL、异步 MySQL 增量升级。
- 登录弹窗方式切换、短信发送倒计时、同页面共享刷新请求、原请求最多重试一次、微信回调先清除地址栏授权参数。
- 配置示例见 .env.example，接入与限制见 docs/LOGIN_MVP.md。启用短信或微信认证后，run.py 会拒绝多 worker 启动。

## 实际验证结果

| 验证 | 结果 |
| --- | --- |
| 最终隔离全量 pytest | 373 passed、28 skipped、122 subtests passed、1 warning，49.80 秒 |
| 新认证专项 | 33 passed、6 subtests passed；覆盖 WSGI/FastAPI 及 Node 控制逻辑 |
| 独立真实 MySQL 迁移 | 2 passed；同步和异步后端分别使用随机临时 schema |
| 登录 Node 控制逻辑 | 刷新合并、单次重试、字段切换、OAuth URL 清理、短信发送/倒计时/提交、配置请求失败回退通过 |
| 页面与搜索 Node 回归 | 导航、历史记录、隔离与异常场景通过；补齐旧测试环境的 URL/window.location 模拟 |
| JavaScript 语法、git diff --check | 通过 |
| 单 worker 启动保护 | 启用受控短信配置时，--workers 2 被明确拒绝，进程返回 2，未启动监听 |

最终全量命令：

```sh
MYSQL_TESTS=0 MYSQL_ASYNC_TESTS=0 MYSQL_AUTH_TESTS=0 MONGODB_TESTS=0 SEARCH_INTEGRATION_TESTS=0 PRODUCT_SERVICES_TESTS=0 REDIS_TEST_URL= .venv/bin/python -m pytest -q
```

真实 MySQL 的 opt-in 测试另以 MYSQL_AUTH_TESTS=1 执行，仅创建并清理测试自己分配的随机 schema；已验证旧用户/会话保留、增量升级、新凭证绑定、刷新轮换及重放撤销。实际商城数据库未迁移。

唯一 warning 为已有 Starlette/httpx 测试客户端弃用提示。全量中的 28 项跳过包括未启用的外部集成测试，不能将跳过项视为本轮通过。图片的 105 项 Python 测试、91 项子测试及前端 11 场景已包含或被全量测试调用，不能再次相加计算总数。

## 验收边界与环境清理

- 短信、微信流程使用受控 provider stub；没有发送真实短信，没有完成真实微信扫码联调。正式启用仍需短信中继、微信已审核网站应用、回调域名、HTTPS 及随机持久 JWT 密钥。
- OTP、OAuth challenge 和认证限流保存在进程内，MVP 只支持单 worker。多个浏览器标签页同时刷新可能触发重放保护，当前仅提供单页面合并；手机号绑定、UnionID、账号资产合并及 SSO 不在本期范围内。
- 微信未绑定手机号时，数据库保留内部占位值以兼容旧非空唯一列；公共用户/设置接口返回空手机号，页面显示未绑定，不能视为已验证手机号。
- 原生 Chrome 控制出现 AXError.invalidUIElement/noWindowsAvailable，截图与可访问性状态不同步；本轮未完成真实浏览器端到端或最终视觉验收，Node 控制测试不替代该验收。
- 已关闭本轮独立测试标签并恢复原标签，停止 8766 临时预览进程，删除该预览专用临时 SQLite 和目录；未重启或停止实际商城服务。

## 图片子任务交付

- reports/photo-search-independent-test-2026-11-28.md：新增测试、执行结果与缺图恢复问题证据。
- reports/photo-search-code-review-2026-11-28.md：确认 1 项 P1、4 项 P2 和 1 项 P3；运行代码问题尚未修复。
- 目前图片功能属于颜色/布局/边缘/dHash 相似检索，未验证任意实拍物品的语义识别准确率。
