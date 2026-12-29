# 黑马商城 验收测试报告

- **验收日期**：2026-12-15
- **代码基线**：`main` @ `e288f49`（工作区改动仅为既有未跟踪报告与本次验收产物）
- **验收环境**：macOS / Python 3.12.15 / `.venv` / Node.js 22.22.2；Docker 容器 MySQL 8.4、Redis 7、Elasticsearch 7.17.4、RabbitMQ 4、MongoDB 8.0、MinIO 均 healthy；本机 Chrome + Playwright Chromium 可用
- **验收结论**：**通过，可交付**。四层验收全部通过，未发现产品功能缺陷；发现 1 项低优先级测试命令易用性问题（见"发现与说明"）

---

## 一、验收范围与方法

采用四层验收，全部使用一次性临时数据库 / 独立 Redis 库 / 独立索引 / 临时索引目录，未触碰 `heima_mall` 开发库、Redis db0 与真实对象存储数据：

| 层次 | 手段 | 结果 |
| --- | --- | --- |
| 静态检查 | `compileall`、41 个 `app/*.py` 模块导入、15 项运行依赖版本、路由元数据 | ✅ 0 失败 |
| 自动化回归 | `pytest -q` 全量（WSGI + FastAPI 双适配器） | ✅ 907 passed / 34 skipped / 1624 subtests |
| 被跳过的 34 项 | 逐项以 opt-in 开关补跑真实依赖与真实浏览器 | ✅ 34/34 全部通过 |
| JavaScript 套件 | `scripts/test_javascript.py --browser`（11 个 Node/VM 文件 + 1 个真实 Chromium/CDP 文件） | ✅ 12/12 通过 |
| 真实 TCP 黑盒 | `scripts/blackbox_api.py` FastAPI 与 stdlib 两后端各 77 例 | ✅ 77/77 × 2 |
| 企业级门禁 | `scripts/enterprise_quality.py` | ✅ 20/20 |
| 全栈端到端 | 真实 FastAPI 进程 + 临时 MySQL schema + Redis db15，90 例 | ✅ 90/90 |

---

## 二、验收结果总览

| 验收项 | 结果 | 明细 |
| --- | --- | --- |
| 静态与依赖 | ✅ | Python 3.12.15；41 个模块导入 0 失败；15 项依赖齐全（FastAPI 0.163.1、SQLAlchemy 2.1.9、aiomysql 0.3.2、redis 6.4.0、PyMySQL 1.2.4、Pillow 12.3.0、PyJWT 2.15.1、elasticsearch 8.19.3、aio-pika 10.2.3、motor 3.7.1、minio 7.2.20、aiosqlite 0.22.1 等）；路由 94 条 / 76 个路径 |
| 全量回归测试 | ✅ 907 通过 | `907 passed, 34 skipped, 1624 subtests passed in 228.79s`，0 失败 0 错误 |
| 被跳过的 34 项 | ✅ 34/34 补跑通过 | 明细见下表 |
| JavaScript（Node/VM） | ✅ 11/11 | 管理登录、权限、认证契约、前端兜底、订单倒计时、页面/搜索、个人偏好、裁剪、图片搜索、系统设置 |
| JavaScript（真实 Chromium） | ✅ 1/1 | 图片裁剪真实浏览器测试通过（上轮环境阻塞项已解决） |
| 真实 TCP 黑盒 | ✅ 77/77 × 2 | FastAPI 与 stdlib 后端结果一致，覆盖安全头、写保护、认证、商品、购物车、订单、后台、跨账号隔离 |
| 企业级门禁 | ✅ 20/20 | 含并发抢库存、幂等指纹、事务回滚、CSRF 全路由、请求限制、会话 Cookie Secure、图片截断、备份恢复等 |
| 全栈端到端（MySQL+Redis） | ✅ 90/90 | 见下方清单 |

### 补跑的 34 项 opt-in 测试

| 套件 | 开关 | 结果 |
| --- | --- | --- |
| MySQL 同步集成 + 系统设置 MySQL 集成 | `MYSQL_TESTS=1` | ✅ 5 passed（2 subtests） |
| MySQL 异步 ORM 集成 | `MYSQL_ASYNC_TESTS=1` | ✅ 11 passed |
| MySQL 登录迁移 | `MYSQL_AUTH_TESTS=1` | ✅ 2 passed |
| Redis 目录缓存 | `REDIS_TEST_URL=redis://127.0.0.1:6379/0` | ✅ 1 passed |
| Redis 会话存储 | `SESSION_STORE_REDIS_TEST_URL=...` | ✅ 2 passed |
| MongoDB 一致性 | `MONGODB_TESTS=1` | ✅ 21 passed（10 subtests，其中含 6 项 opt-in） |
| Elasticsearch + RabbitMQ | `SEARCH_INTEGRATION_TESTS=1` | ✅ 5 passed |
| 商品内容链路（Mongo+MinIO+ES） | `PRODUCT_SERVICES_TESTS=1` | ✅ 1 passed |
| 真实浏览器裁剪 | `PHOTO_BROWSER_TESTS=1` / `--browser` | ✅ 1 passed |

---

## 三、全栈端到端验收清单（90/90）

在端口 8105 启动真实 FastAPI 进程，使用临时 MySQL schema `heima_accept_*` + Redis db15 + 临时视觉索引目录，经真实 HTTP 驱动，并在验收结束后重启服务验证持久化。脚本与逐条结果见 `e2e_acceptance.py`、`e2e-mysql-redis.json`。

- **页面、安全与基础（18 项）**：首页、`/admin`、`/admin/login`、`/admin/super-login`、`/docs`、OpenAPI（路径数 ≥60）、静态资源均 200；CSP / X-Content-Type-Options / X-Frame-Options 齐全；健康/存活/就绪探针、分类、店铺列表可用；缺 `X-Requested-With` 403、跨源 Origin 403、超限正文 413、错误 Content-Type 415、HTTP 管理员初始化入口已关闭
- **认证（10 项）**：验证码为 PNG data URI 且可读库中明文、错误验证码 400、注册自动登录、`/api/auth/me`、重复手机号 409、未登录 401、错误密码 401、第二个顾客注册、退出登录成功、退出后会话失效
- **商品与图片搜索（11 项）**：分页、详情、价格升序、关键词命中、`page_size=51` 422、不存在商品 404、店铺详情；离线脚本从临时库商品图构建视觉索引成功；图片搜索状态为 visual、上传 PNG 返回相似商品、非法图片 422
- **购物车、订单、库存与隔离（17 项）**：未登录购物车 401、加购、购物车合计、超库存 409；下单返回 15 分钟支付期限（实测窗口 900 秒）、同幂等键重放返回原单、同键改请求体 409、按幂等键查询、库存扣减 1、支付成功、重复支付幂等、已支付不可取消；他人读取/支付 404、购物车账号隔离
- **后台与权限（18 项）**：初始化状态 `can_setup=false`；服务器 CLI 授予终端管理员并撤销旧会话；超级管理员入口登录、身份、经营概览、订单列表、运行诊断、发货、买家确认收货；普通用户访问后台被拒；服务器 CLI 授予店铺管理员；店铺管理员不能从超级入口登录、只能从店铺入口登录、仅见本店商品、不能读取全站设置；超级管理员不能冒充店铺范围、不能从店铺入口登录
- **售后（3 项）**：申请退款、后台审核列表可见、管理员批准退款
- **系统设置（6 项）**：公开默认值（version 0）、管理员读取、保存后 version 1、公开接口同步、旧版本 409、普通用户拒绝
- **通知（2 项）**：通知列表、标记已读
- **缓存与持久化（5 项）**：Redis 存在会话键与目录/图片搜索缓存键；服务重启后顾客会话、管理员会话、全站设置均保留

---

## 四、发现与说明

### 发现 1（低）：README 的 MySQL 同步集成命令未自动加载 `.env`

按 README 直接执行：

```bash
MYSQL_TESTS=1 python3 -m unittest tests.test_services.MySQLIntegrationTests -v
```

在本机仅通过 `.env` 配置 `MYSQL_PASSWORD` 时 2 项均 ERROR：

```
Access denied for user 'root'@'172.18.0.1' (using password: NO)
```

原因：`tests/test_services.py` 的 `MySQLIntegrationTests` 未调用 `load_environment()`，而应用运行时和 `tests/test_mysql.py`、`tests/test_async.py::MySQLAsyncORMTests` 会加载 `.env`。在进程内先加载 `.env` 后同一批用例 **5/5 通过**（`integration/mysql-sync.log`，复现见 `integration/mysql-sync-unloaded-env.log`）。

影响仅限测试命令易用性，不影响商城运行。建议在 `MySQLIntegrationTests.setUp` 调用 `load_environment()`，或在 README 注明需先导出环境变量。

### 上轮缺陷复核

- 企业级门禁用例已修复：`scripts/enterprise_quality.py` **20/20 通过**（上轮 18/19）。
- `auth_mvp.clear_tokens()` 已按 `COOKIE_SECURE` 设置 `secure`（上轮加固缺口已补齐）。
- README 的 `SEARCH_INTEGRATION_TESTS=1` 命令已可用，**5/5 通过**（上轮装配缺陷已修复）。
- 真实 Chromium 图片裁剪测试本轮通过（上轮环境阻塞项已消除）。

### 环境与清理

- 验收开始时 Docker Desktop 未运行，启动后六个容器全部 healthy；未改动 `docker-compose.yml` 或容器数据。
- 验收结束后已删除全部临时 `heima_accept_*` / `heima_test_*` schema、清空 Redis db15、停止 8105 验收进程；`heima_mall` 与 Redis db0 未触碰。
- `scripts/blackbox_api.py` 运行时会覆写 `reports/blackbox-api.md`，已恢复该受版本控制文件；本次证据另存于本目录。
- 本轮未重跑万人压测与百万搜索压测（属性能验证，历史结论见 `reports/stress-*.md`）。

---

## 五、验收证据

| 文件 | 内容 |
| --- | --- |
| `static-check.json` | 模块导入、依赖版本、路由统计 |
| `pytest-full.log` | 全量回归 907 passed / 34 skipped |
| `skipped-enumeration.log` | 34 项跳过用例清单（均已单独补跑） |
| `javascript-node.log` / `javascript-browser.log` | JS 11 个 Node 文件 + 真实 Chromium |
| `blackbox-fastapi.log` / `.md`、`blackbox-stdlib.log` / `.md` | 真实 TCP 黑盒 77 例 × 2 后端 |
| `enterprise-quality.log` / `enterprise-quality-results.json` | 企业级门禁 20 例 |
| `integration/*.log` | MySQL 同步/异步/登录迁移、Redis/会话、MongoDB、ES+RabbitMQ、商品内容链路 |
| `e2e_acceptance.py`、`e2e.log`、`e2e-mysql-redis.json` | 全栈端到端 90 例脚本与逐条结果 |
| `e2e-server*.log` | 验收实例启动/重启日志（无 ERROR/Traceback） |
