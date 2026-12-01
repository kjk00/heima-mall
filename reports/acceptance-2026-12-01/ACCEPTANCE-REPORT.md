# 黑马商城 验收测试报告

- **验收日期**：2026-12-01
- **代码基线**：`main` @ `8c863e7`（工作区干净，无未提交改动）
- **验收环境**：macOS / Python 3.12.15 / `.venv`；MySQL 8.4.13、Redis、Elasticsearch 8.19.3、RabbitMQ、MongoDB、MinIO 均通过 Docker 运行且 healthy
- **验收结论**：**主流程功能通过，可以交付试用**；但存在 **1 个验收门禁用例失效** 和 **2 个测试/加固缺陷**，真实浏览器端到端因环境阻塞未执行（详见"缺陷与风险"）

---

## 一、验收范围与方法

采用四层验收，全部使用一次性临时数据库 / 独立 Redis 库 / 独立索引，未触碰 `heima_mall` 开发库数据：

| 层次 | 手段 | 数据隔离 |
| --- | --- | --- |
| 静态与依赖 | 34 个 `app/*.py` 模块导入、16 项依赖版本核对、86 条路由 / 68 个 OpenAPI 路径 | — |
| 自动化回归 | `unittest discover` 全量（含 WSGI 与 FastAPI 两套后端） | 临时 SQLite |
| 真实依赖集成 | MySQL 同步/异步、MySQL 登录迁移、Redis、MongoDB、ES+RabbitMQ、MongoDB/MinIO/ES 内容链路 | 随机 `heima_test_*` / `heima_accept_*` 库，结束即删 |
| 黑盒与端到端 | 真实 TCP 黑盒 70 例；真实 MySQL + Redis 全栈端到端 50 例 | 临时 SQLite / 临时 MySQL schema + Redis db15 |

---

## 二、验收结果总览

| 验收项 | 结果 | 明细 |
| --- | --- | --- |
| 模块导入 / 依赖 | ✅ | 34 个模块全部可导入，0 失败；16 项依赖齐全 |
| 全量回归测试 | ✅ 470 通过 | `Ran 470 tests in 112.982s / OK (skipped=29)`，0 失败 0 错误 |
| 被跳过的 29 项 | ✅ 28 项已补跑 | 仅"真实浏览器裁剪"1 项因 Chrome 崩溃无法执行 |
| MySQL 同步集成 | ✅ 2/2 | 并发抢最后一件不超卖；订单-优惠券-支付-退款-看板全链路 |
| MySQL 异步集成 | ✅ 11/11 | 行锁、事务取消回滚、超时回滚、幂等指纹、前后台支付/取消竞争 |
| MySQL 登录迁移 | ✅ 2/2 | 旧用户/会话保留、增量升级、刷新轮换与重放撤销 |
| Redis 集成 | ✅ 1/1 | 目录缓存命中与写入后失效 |
| MongoDB 集成 | ✅ 21/21 | 并发 upsert 收敛、读修复、版本漂移、`$` 前缀数据安全 |
| ES + RabbitMQ 集成 | ✅ 5/5 | 增量增改删同步、对账修复、别名切换重建、两后端真实 HTTP 命中 |
| 商品内容链路 | ✅ 1/1 | MongoDB + MinIO + ES 发布→同步→详情装配 |
| 真实 TCP 黑盒 | ✅ 70/70 | 安全头、写保护、认证、商品、购物车、订单、后台、跨账号隔离 |
| 全栈端到端（MySQL+Redis） | ✅ 50/50 | 见下方清单 |
| 企业级验收门禁 | ❌ 18/19 | 1 项用例自身失效（缺陷 A） |
| 真实浏览器端到端 | ⚠️ 未执行 | 本机 Chrome 启动即崩溃（环境阻塞，非代码问题） |

---

## 三、全栈端到端验收清单（50/50）

在端口 8100 启动一套 **真实 MySQL（临时 schema）+ 真实 Redis（db15）** 实例，通过真实 HTTP 驱动：

- **页面与安全**：首页 / 后台 / 接口文档 / 静态资源均 200；CSP、X-Content-Type-Options、X-Frame-Options 齐全；缺 `X-Requested-With` 的写请求 403；跨源 Origin 403；3 MB 正文 413
- **认证**：验证码下发为合法 PNG、错误验证码拒绝、注册自动登录、重复手机号 409、未登录 401、退出后会话立即失效
- **商品**：分页、详情、价格排序、关键词命中、`page_size=51` → 422、不存在商品 404
- **购物车**：加入、读取合计、超库存 409、未登录 401
- **订单**：创建（返回 `payment_expires_at`、`is_expired=false`）、同幂等键重放返回原单、同键改地址 409、支付成功、重复支付幂等、已支付不可取消、库存准确扣减 1
- **隔离**：他人订单读取/支付均 404
- **后台**：初始化状态、首次建管理员、管理员登录、经营概览、订单列表、发货、买家确认收货、普通用户访问后台 403
- **售后**：买家申请退款、后台审核列表可见、管理员批准退款
- **图片搜索**：状态可用（visual 模式）、上传图片返回相似商品结构、非法图片被拒
- **缓存**：Redis 写入 6 个版本化 key（`heima:catalog:*`、`heima:photo-search:*`），TTL 21–53 秒，符合设计

---

## 四、缺陷与风险

### 缺陷 A（中）：企业级验收门禁恒失败，README 给出的验收命令不可信

`scripts/enterprise_quality.py:127` 只取**第一条** `Set-Cookie` 断言含 `secure`：

```python
cookie = next(v for k, v in response['headers'] if k.lower() == 'set-cookie').lower()
for attribute in ('httponly', 'secure', 'samesite=lax', 'path=/'):
    self.assertIn(attribute, cookie)
```

登录/注册响应现在会先下发 3 条**清除旧 cookie** 的响应头（`heima_access`/`heima_refresh`/`heima_wechat_state`），第一条必然是删除头，故断言恒失败：

```
AssertionError: 'secure' not found in 'heima_access=""; httponly; max-age=0; path=/; samesite=lax'
```

实测真正的会话 cookie 是带 `Secure` 的：

```
heima_session=...; HttpOnly; Max-Age=604800; Path=/; SameSite=lax; Secure
```

→ 功能正确，**是门禁用例写错**。建议改为遍历全部 `set-cookie`，并断言至少一条会话 cookie 含 `Secure`。

### 缺陷 B（低）：清除 cookie 未跟随 `COOKIE_SECURE`，属加固缺口

`app/auth_mvp.py:175 clear_tokens()` 使用 `response.delete_cookie(...)` 未传 `secure`，因此即使 `COOKIE_SECURE=1`，HTTPS 部署下仍会下发不带 `Secure` 的删除头。浏览器仍能正常清除（Secure 不参与 cookie 身份匹配），不影响功能，但与"全站 Secure"的安全基线不一致。建议按同一开关补齐。

### 缺陷 C（中）：ES 集成测试按 README 命令必然报错

README 提供的命令 `SEARCH_INTEGRATION_TESTS=1 python -m unittest tests.test_search_integration` 实测 10 个 error：

1. `tests/__init__.py` 在导入时把 `ELASTICSEARCH_URL`/`RABBITMQ_URL` 强制置空；
2. `app.config.load_environment()` 用 `os.environ.setdefault` 写入，无法覆盖空串；
3. 测试模块在导入时读取该常量 → `ES_URL=''` → `ValueError: URL must include a 'scheme', 'host', and 'port'`，`engine` 为 `None`。

删除上述键后重新加载 `.env`，同一批用例 **5/5 通过**，说明 ES + RabbitMQ 链路本身正常，问题在测试装配顺序。建议 `tests/__init__.py` 只在未显式启用集成测试时置空，或集成测试内部直接读取 `.env`。

### 风险 D（环境）：真实浏览器端到端未执行

`tests/test_photo_crop_browser.py` 依赖真实 Chrome。本机 Chrome（158.0.8127.88）无头启动即崩溃（`sandbox initialization failed` / crashpad 报错，DevToolsActivePort 未生成），在关闭工具沙箱后同样失败，故：

- 图片裁剪 UI 的**真实浏览器**行为（拖拽裁剪、三种视口、CSP 违规、脚本报错）**本轮未验证**；
- 但图片裁剪的服务端逻辑与前端脚本模拟已由全量回归中的 Python 测试与 Node 控制逻辑测试覆盖并通过（`tests/test_photo_crop.js`、`tests/test_photo_search_visual_integration.py` 等）。

需在有可用 Chrome 的环境补做，或接入浏览器自动化通道。

### 其他说明

- 全量回归 29 项跳过均为 opt-in 真实服务测试，本轮已补跑 28 项；**不能把"跳过"计入通过**，此处已单独列出。
- 本轮未重跑万人压测与搜索压测（属性能验证，历史结论见 `reports/stress-*.md`）；异步架构的容量结论仍需真实 MySQL 压测支撑。
- 图片搜索在验收实例中为 visual 模式，上传任意图片可返回 200 与结果结构；因商品图为 SVG 且本机缺少 CairoSVG 原生库，未能验证"同款图命中排序"，该项由 `tests/test_photo_search_visual_integration.py` 在回归中覆盖并通过。

---

## 五、验收证据

| 文件 | 内容 |
| --- | --- |
| `reports/acceptance-2026-12-01/unittest-full.log` | 全量回归 470 项明细 |
| `reports/acceptance-2026-12-01/e2e-mysql-redis.json` | 全栈端到端 50 例逐条结果 |
| `reports/acceptance-2026-12-01/blackbox-fastapi.md` / `.json` | 真实 TCP 黑盒 70 例 |
| `reports/acceptance-2026-12-01/enterprise-quality.log` | 企业级门禁 19 例（含缺陷 A 复现） |
| `reports/acceptance-2026-12-01/enterprise-quality-results.json` | 门禁原始结果 |

验收结束后已删除临时 MySQL schema、清空 Redis db15、停止 8100 验收实例；开发库 `heima_mall` 与 8000 运行实例未受影响。
