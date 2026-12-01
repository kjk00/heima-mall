# 黑马商城 项目审查报告

- 审查日期：2026-12-01
- 审查对象：`/Users/jj/ai-project/heima-mall`（HEAD `8c863e7`，工作区干净）
- 代码规模：`app/` 34 个 Python 文件 / 6828 行；`tests/` 34 个文件 / 7253 行；git 跟踪 222 个文件
- 技术栈：FastAPI + SQLAlchemy 2 AsyncSession + aiomysql，可选 Redis / Elasticsearch / MongoDB / MinIO / RabbitMQ，前端原生 HTML/CSS/JS

## 一、测试与运行验证

```
python -m pytest -q
441 passed, 29 skipped, 1 warning, 237 subtests passed in 112.47s
```

测试套件规模（7253 行）与业务代码（6828 行）基本 1:1，覆盖了权限、并发下单、缓存、搜索、图片校验、视觉搜索、订单过期等关键路径，这个比例在同类项目中属于良好水平。

29 个 skip 主要是需要外部依赖（MySQL / Redis / ES / MongoDB）的集成用例，属于合理的条件跳过。

## 二、总体结论

**评级：B+（良好，可用于生产，但有 3 个需要优先处理的问题）**

架构分层清晰，安全基线扎实，外部依赖全部做了「熔断 + 回源」的降级设计，这是本项目最突出的优点。主要问题集中在**反向代理场景下的信任边界**、**双份业务实现**和**查询 N+1**。

## 三、做得好的地方

1. **认证体系完整且合规**
   - 密码：PBKDF2-HMAC-SHA256，600,000 轮，随机 16 字节 salt。
   - 会话：32 字节 urlsafe token，DB 只存 SHA-256 摘要。
   - JWT：access(15min) / refresh(7d) 双令牌，`sid` 绑定 DB 会话，refresh 轮换 + **重放检测**（`refresh_hash` 不匹配即撤销整个会话），`typ` 头与 `token_use` 双重校验，`strict_aud`。
   - 时序攻击防护：不存在的账号用 `dummy_password` 走完整 PBKDF2 校验。
2. **CSRF 三层防御**：`X-Requested-With: HeimaMall` 自定义头 + Origin 同源校验 + `SameSite=Lax` Cookie。
3. **输入校验前置**：`RequestGuard` 是纯 ASGI 中间件，在框架解析之前完成 content-type、长度、JSON 结构、字段类型校验，并用 `extra: forbid` 拒绝未知字段。请求体上限 16KB（图片接口 3MB）。
4. **XSS 防护**：服务端 `html_sanitize` 白名单清洗商品详情 HTML（`img.src` 只允许 `/media/<sha256>.<ext>`），前端统一 `escapeHTML()`，CSP 为 `script-src 'self'`。
5. **并发正确性**：加锁顺序一致（user → order → products 按 id 排序），下单幂等键 + 请求指纹（`checkout_fingerprint`），商品/店铺乐观锁 `version`，超时订单在事务内二次校验。
6. **优雅降级**：Redis、Elasticsearch、MongoDB、MinIO 四个可选依赖都有独立的熔断器（`_trip()` / `disabled_until`）与 SQL/本地磁盘回源，任一组件故障不影响主流程。
7. **凭证管理规范**：`.env`、`mima.txt`、`.mima.txt.swp`、`data/private/` 全部被 `.gitignore` 覆盖；**已核对全部 git 历史，敏感文件从未被提交过**。
8. **双数据库后端**：`translate_sql()` 处理 SQLite→MySQL 方言差异，且 `?` 占位符替换正确跳过了引号内的字符串。

## 四、需要处理的问题

### 高优先级

#### H1. 管理员初始化接口在反向代理后会被远程触达

`app/admin.py:65-75` 用 `request.client.host` 判断是否本机：

```python
def local_request(request):
    address = ipaddress.ip_address(request.client.host)
    return address.is_loopback or ...
```

当应用部署在**同机 nginx / Caddy 反代**之后（这是最常见的生产拓扑），所有外部请求的 `client.host` 都是 `127.0.0.1`，`local_request()` 恒为 `True`。攻击者只要抢在运维初始化之前访问 `POST /api/admin/setup`，就能创建超级管理员。

**建议**：改为一次性初始化令牌（从环境变量或 `manage_admin.py` 生成，写入 `.env`），或干脆禁用 HTTP 初始化、只允许 `manage_admin.py` CLI 创建首个管理员。项目里已经有 `manage_admin.py`，收口到 CLI 成本很低。

#### H2. 限流键统一用 `request.client.host`，反代场景会失效或误伤

涉及 `logic.login`、`logic.login_captcha`、`auth_mvp.sms_send`、`sms_login`、`wechat_start`。

- 反向代理后所有用户共享 `127.0.0.1` 一个桶 → 任意一个人刷 20 次登录，**全体用户**被 429 拒绝（可用性 DoS）。
- 同时单用户维度的限流完全失效。

值得注意的是，`photo_search.client_host()`（`app/photo_search.py:113-137`）已经实现了一套正确的可信代理 + `X-Forwarded-For` 解析。**建议把这套逻辑抽到公共模块，全站统一使用。**

#### H3. 订单核心逻辑存在两套并行实现

| 路径 | 入口 | 实现 |
|---|---|---|
| FastAPI（默认） | `run.py` → `app.main` | `app/commerce.py`（ORM） |
| stdlib WSGI（`--backend stdlib`） | `app/server.py` | `app/logic.py`（裸 SQL） |

`app/server.py:194` 按 `route.operation` 分发到 `logic`，所以 `checkout/pay/cancel/receive` 走的是 `logic.*` 那套裸 SQL 实现。两套代码需要同步维护同一批业务规则（库存扣减、优惠券核销、过期判定、幂等），已经出现可见差异：

- `logic.cancel()` 未检查 `refund_open`，而 `commerce.cancel()` 也未检查（但 `logic.pay` 检查了）——规则不一致。
- `logic.checkout()` 执行 `UPDATE user_coupons SET used_order_id=?` 时不校验 `rowcount`；`commerce.checkout()` 是先锁再更新。
- `logic.checkout()` 扣库存用 `UPDATE products SET stock=stock-?` 无 `stock>=?` 条件保护，依赖前置的 `lock_products`；`commerce` 用 ORM 读改写。

**建议**：`SyncConnectionAdapter` 已经实现了 `lock_user` / `lock_order` / `lock_products`，完全可以支撑 `Commerce` 跑在 stdlib 适配器上。让 server.py 也调用 `commerce`，然后删掉 `logic` 里的订单实现。

### 中优先级

#### M1. 商品列表 N+1 查询

`app/shops.py:19-27` 的 `product_data()` 每处理一行都会调 `store_row()` 单独查一次 `stores`：

- `GET /api/products?page_size=50` → 1 + 50 = **51 次查询**
- `cart_data()` → 购物车每个商品 +1 次
- `admin_orders()` → 每单再叠加 4~5 次（`admin_order` → `order_data` 3 次 + customer 1 次）

**建议**：`product_data` 增加可选的 `stores` 字典参数，批量 `SELECT * FROM stores WHERE id IN (...)` 后传入；`admin_orders` 同理批量预取。

#### M2. 密码校验对畸形 hash 会 500

`app/security.py:16-19`：

```python
def verify_password(password, encoded):
    _, rounds, salt, expected = encoded.split('$')   # 格式不符 → ValueError
```

`app/main.py` 只注册了 `MallError`、`SQLAlchemyError`、`sqlite3.DatabaseError` 三个异常处理器，`ValueError` 会冒泡成 500。若数据库中存在历史遗留/手工写入的非法 `password_hash`，登录接口会 500 而非返回 401。

**建议**：捕获 `ValueError` 返回 `False`，或先做 `pbkdf2_sha256$` 前缀与分段数校验。

#### M3. `create_app()` 在模块导入时执行

`app/main.py:385` 直接 `app = create_app()`。副作用包括：读 `.env` 并改写全局 `os.environ`、建连接池、连接 MinIO、构造 `PhotoSearch`/`AuthService`。这让单元测试隔离和多实例嵌入都变困难，也让 `import app.main` 变成一个重操作。

**建议**：保留 `app = create_app()` 作为 uvicorn 入口，同时确保所有内部代码只依赖 `create_app()` 工厂，测试一律走工厂。

#### M4. 进程内状态与多 worker 语义不一致

以下状态都是进程内的：`login_attempts`、`captcha_attempts`、`auth_mvp.codes/states/attempts`、`photo_search.in_flight`、`admission` 信号量。

`run.py` 只在**启用短信/微信登录时**才拒绝 `--workers > 1`，但即使不开这两个功能，`--workers 4` 下登录限流、图形验证码限流都会被放大 4 倍（每个进程一份桶）。

**建议**：把「必须单 worker」的条件扩展到所有依赖进程内限流的功能，或在 `run.py` 里明确只允许 `--workers 1`（当前架构下本来也不需要多 worker）。

#### M5. 仓库卫生：15MB 压测产物进了 git

- `reports/` 有 **74 个受版本控制的文件**，其中：
  - `reports/stress-purchase-10000.json` — **10.7 MB**
  - `reports/stress-purchase-10000-workers64.json` — **3.8 MB**
  - `reports/enterprise-stress-2026-11-17.json` — 938 KB
  - `reports/stress-purchase-1000.json` — 937 KB
- `app/static/frontend_stability_5000.html` / `.js` — 压测页放在生产静态目录，会通过 `/static/` 对外可访问。
- 根目录残留：`simple_simulation.py`、`simulate_purchase.py`、`simulate_mass_purchase.py`、`test_redis.py`、`test_redis_integration.py`。后两个 `test_*` 前缀会误导（它们不是 pytest 用例，`pytest` 也不会收集它们，但命名容易让人误解）。

**建议**：`reports/*.json`、`reports/*.png` 加入 `.gitignore`（只保留 `.md` 报告），压测页移到 `scripts/`，根目录脚本归档到 `scripts/legacy/`。

#### M6. `.env.example` 引用了未声明的变量

`.env.example:44` 写着：

```
# Production HTTPS deployments must also enable COOKIE_SECURE=1 above.
```

但整个文件里**从未出现 `COOKIE_SECURE` 的赋值**。运维按注释去找会找不到，很容易漏配，导致 HTTPS 环境下 Cookie 缺少 `Secure` 标记。

**建议**：补一行 `COOKIE_SECURE=0`，注释说明生产置 `1`。

#### M7. 退款缺少显式订单状态

`features.admin_decide_refund()` 审核通过后，只把 `refunds.status` 置为 `approved`，`orders.status` 仍是 `paid`。收入口径靠 `NOT EXISTS (SELECT 1 FROM refunds ... status='approved')` 在每个统计处重复反查，目前至少出现在 4 处：`admin_dashboard`（3 处子查询）、`admin_stores`、`admin_users.spent`。

**建议**：订单表增加 `refunded` 状态（或 `refund_status` 字段），在审核通过时同步更新，统计直接按状态过滤。这样更不容易漏。

#### M8. `logic.products()` 变量遮蔽

`app/logic.py:105` 的参数名是 `search`（SearchEngine 实例），第 127 行又被赋值为转义后的字符串：

```python
search = q.strip().replace('\\', '\\\\')...
```

虽然因为 ES 分支已提前 return 而不产生 bug，但同名变量承载两种类型是明确的坏味道。

**建议**：改名 `escaped`。

#### M9. stdlib 适配器重复鉴权

`app/server.py` 在 `dispatch()` 开头（151-153 行）为 `route.admin` 做了一次鉴权，第 209-210 行又做了一次。每次都是新开连接 + `asyncio.run`，属于纯冗余开销。

### 低优先级

- **L1** `app/main.py:375` 所有动态 endpoint 的 `__name__` 都设成 `route.operation`；`admin_save_coupon` 注册了 POST 和 PUT 两个方法，OpenAPI `operationId` 会重复，部分代码生成器会报错。
- **L2** `/api/orders/{order_id}` 的 `order_id` 是裸 `str`，没有长度或格式约束（其余路径参数都有 `ge/le`）。建议加 `max_length` 与 `^[A-Za-z0-9]{1,40}$` 之类的校验。
- **L3** `app/html_sanitize.py:44` 是死代码，三元表达式的两个分支完全相同：
  ```python
  self.parts.append(f'<{tag}{attributes}>' if tag not in VOID_TAGS else f'<{tag}{attributes}>')
  ```
- **L4** 目录里同时存在 `.venv/` 和 `venv/` 两个虚拟环境；`.idea/`、`.coverage`、`.pytest_cache/` 混在根目录。
- **L5** `run.py` 的依赖检查列表 `required = [...]` 是硬编码的，和 `requirements.txt` 存在漂移风险（例如 `motor`、`minio`、`elasticsearch` 未列入，虽然它们都是可选的）。
- **L6** `tests/` 下有 9 个 `.js` 浏览器用例，`pytest` 不会执行，需要 node/playwright 单独跑。若没有 CI 配置，这部分实际上是「孤儿测试」。

## 五、建议的处理顺序

| 顺序 | 事项 | 理由 |
|---|---|---|
| 1 | H1 管理员初始化收口 | 生产部署后即可被利用，且修复成本极低 |
| 2 | H2 统一可信代理解析 | 复用已有代码，改动小，同时修掉限流 DoS |
| 3 | M2 `verify_password` 异常处理 | 三行改动，消除一个 500 |
| 4 | M6 `.env.example` 补 `COOKIE_SECURE` | 一行改动，避免生产漏配 |
| 5 | M1 批量预取 stores | 最直接的性能收益 |
| 6 | H3 合并订单实现 | 工作量最大，建议单独排期，先补测试再删代码 |
| 7 | M5 / M7 / M3 | 技术债清理，可与其他迭代并行 |

## 六、审查范围说明

本次审查覆盖了 `app/` 全部 34 个 Python 文件、`run.py`、`docker-compose.yml`、`.env.example`、`.gitignore`、前端 `app/static/*.js` 的转义使用情况，以及 git 历史中的敏感文件排查。

未覆盖：`scripts/` 下的运维脚本、`tests/` 中各用例的断言质量、MySQL/Redis/ES/MongoDB 的实际集成行为（本机未启动这些服务，29 个集成用例被跳过）。
