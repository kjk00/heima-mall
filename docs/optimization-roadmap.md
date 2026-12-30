# 分节点优化计划与验收记录

每个节点以可观察的问题为起点，完成实现、故障边界验证和记录后再进入下一节点。保留现有 FastAPI/WSGI、MySQL/SQLite 接口与数据契约；涉及实际部署的事项单独记录。

| 节点 | 目标与范围 | 验收条件 | 状态 |
| --- | --- | --- | --- |
| N1 结算与审计 | 商品批量锁定、限定店铺范围、明细批量写入、SQL 审计快照 | 跨批次回滚、幂等重放、历史快照、真实 MySQL 库存竞争通过 | 已完成，见 [设计和结果](saleor-inspired-optimizations.md) |
| N2 搜索同步可靠性 | outbox 精确删除、发布确认、索引切换失败边界、重建命令 | 真实 MySQL 提交乱序不丢事件；真实队列退回后可重试；索引切换后的清理或确认故障不删新索引 | 已完成，2026-12-23 |
| N3 请求追踪与资源生命周期 | 前后台请求、审计和运行日志串联；应用资源正常关闭 | Trace ID 在成功/失败、同步/异步请求中一致；并发无串号；关闭与初始化失败后资源可回收 | 已完成，2026-12-23 |
| N4 后台操作体验 | 日志/审计查询、错误反馈、权限与分页状态 | 真实浏览器验证筛选、跳页、刷新、权限变化和失败恢复 | 已完成，2026-12-23（自动化 UI 合同；真实 Chromium 需显式启用） |
| N5 发布验收 | 检查脚本、运维文档、隔离环境故障演练 | 自动检查与代表性业务场景可重复；明确外部依赖、迁移及发布步骤 | 已完成（本地验收），2026-12-23 |
| N6 真实浏览器与隔离环境发布演练 | 后台日志/审计真实 Chromium、外部依赖 opt-in 回归、真实备份与独立 MySQL 恢复 | 真实浏览器覆盖筛选/跳页/刷新/权限变化/失败恢复；外部服务临时资源全部清理；真实 mysqldump 备份、离线校验和异实例恢复通过 | 已完成（本地隔离环境），2026-12-24 |
| N7 搜索同步异常消息隔离 | 将格式错误的消息转存到独立持久队列，保留正常同步与重试 | 隔离确认后才确认原消息，后续商品可搜索；临时故障重试，取消可传递 | 已完成（本地隔离环境），2026-12-25 |
| N8 搜索索引并发重建 | 同一项目目录内按别名协调重建、对账和增量消费 | 同一别名只发布一个新索引，重建中的增删在切换后可检索验证 | 已完成（本机），2026-12-25 |
| N9 恢复库业务验收 | 在隔离恢复库上启动 FastAPI，连接一次性 MinIO、ES 和 RabbitMQ | 登录、历史订单、图片、搜索、下单、支付、退款及两阶段索引同步通过，演练资源清理完成 | 已完成（本地隔离环境），2026-12-25 |
| N10 搜索逐件对账 | 在商品数和版本总和相同时发现错配，分批复核并修复 | 同版本商品替换、版本互换、末批差异可修复，短暂延迟和部分响应不会直接触发重建 | 已完成（本机），2026-12-26 |
| N11 备份巡检与恢复前校验 | 统一清单校验，复核副本挂载与复制结果 | 错误清单在连接目标库前被拒绝，副本异常时保留主备份和旧副本 | 已完成（本地隔离环境），2026-12-29 |
| N12 搜索写入与刷新确认 | 核对 ES 各项写入结果、分片刷新和别名操作 | 写入结果缺失时重试，重复删除可完成，刷新不全时保留旧索引 | 已完成（本机），2026-12-29 |
| N13 订单恢复与购物车 | 区分首次下单、原单查询和重试 | 恢复提示符合当前订单状态，购物车刷新失败或迟到时保留新加商品 | 已完成（前端回归），2026-12-29 |
| N14 购物车并发更新 | 统一购物车读取、写入顺序与账号切换处理 | 迟到的读取保留新加购，写入失败后继续处理下一项，账号切换后丢弃旧请求 | 已完成（前端回归），2026-12-29 |
| N15 搜索消费者重连 | 识别订阅意外结束，报告异常并重建订阅 | 消费者返回、抛错和单独取消后恢复同步，应用关闭时释放连接 | 已完成（本机），2026-12-29 |
| N16 买家订单与退款 | 将订单和退款操作绑定到发起时的登录会话 | 退出后迟到的响应不会重新打开弹窗，同一买家再次登录可独立查询原订单 | 已完成（前端回归），2026-12-29 |
| N17 结算时核对购物车 | 在下单事务中复核买家打开结算页时的店铺商品与费用 | 同店商品、数量、单价或运费变化时阻止创建，跨店更新和原订单重放通过 | 已完成（本机），2026-12-29 |
| N18 真实浏览器结算验收 | 用临时 FastAPI 商城验证购物车冲突、重新确认和退出 | 首次拦截后订单数为零，重新核对后只生成一笔订单，明细与库存一致 | 已完成（本地隔离环境），2026-12-29 |
| N19 收货地址变更与默认地址 | 下单前核对已选地址，修复 MySQL 默认地址补选 | 收货信息变化后拦截下单，修改和删除地址后正确保留默认项 | 已完成（本地隔离环境），2026-12-29 |
| N20 个人中心异步响应 | 将地址、优惠券、历史和设置响应绑定到当前会话与页面请求 | 旧响应不覆盖新页面，退出后设置保存不恢复旧身份，重开地址编辑器后不受旧提交影响 | 已完成（前端回归），2026-12-30 |
| N21 商品相册与媒体生命周期 | 补齐演示主图、相册与详情图管理、按需缩略图、未引用上传清理 | 双 HTTP 适配器兼容旧客户端，图片与版本更新原子保存；真实浏览器上传与展示通过，清理保护历史引用且可重试 | 已完成（本机与真实浏览器），2026-12-30 |
| N22 商城与管理中心 UI | 统一页面视觉、商品展示、表格可读性与响应式布局 | 五种视口无整页溢出，大字号和深色标题可读性检查通过；真实浏览器图片与交易流程通过 | 已完成（本机与真实浏览器），2026-12-30，见 [UI 改造](ui-redesign.md) |

## N2 实现

1. `relay_once` 仅删除本次实际读取并成功发布的 seq 集合。原先的 `seq<=max_seq` 无法适配自增编号分配顺序与事务提交顺序不同的情况。同步和异步数据库适配器共用修复。
2. 消息持久化发布显式设置 mandatory 和 5 秒确认超时；通道启用 publisher confirms 与 on_return_raises。只有 Basic.Ack 才允许删除 outbox；退回、Nack、未知返回、超时和取消均保留事件。
3. 确认之后数据库删除失败时允许下一轮重复发布；消费者仍重读 SQL 现状，保持至少一次投递语义。
4. 索引构建或刷新失败时清理未发布的新索引；别名切换请求一旦发出，失败或取消均保留新索引，因为服务端可能已完成切换。未收到 acknowledged 时返回失败并保留现场。
5. 收到切换确认后，旧索引逐个尽力清理。普通删除错误记录索引名和异常类型，继续清理其他旧索引，不删当前新索引。取消继续向上传递。
6. `scripts/reindex_search.py` 使用异步数据库连接读取现有 schema，并关闭数据库与 ES 客户端；不再隐式运行数据库初始化，避免维护命令改变 outbox 触发器。
7. 真实搜索集成测试的业务操作、后台任务与关闭统一运行于同一事件循环，修复测试结束后 aiohttp 客户端未关闭的问题。

## N2 验收记录

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/test_search.py tests/test_search_reliability.py tests/test_search_integration_configuration.py
MYSQL_SEARCH_SYNC_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_reliability.py::MySQLOutboxCommitOrderTests
SEARCH_INTEGRATION_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_integration.py
```

- 全量 Python：951 passed、39 skipped、1650 subtests passed。默认跳过显式启用的真实服务与浏览器测试。
- 搜索专项：53 passed、28 subtests passed；后续增加的真实 MySQL 用例默认跳过。
- 真实 MySQL：1 passed。两个连接分别分配较早/较晚自增序号，较晚事务先提交；消息发布过程中较早事务才提交。第一轮仅发布较晚事件，保留较早事件，第二轮正常发布并清空。仅使用随机测试库并完成清理。
- 真实 ES/RabbitMQ：8 passed。含队列不存在时退回、声明队列后恢复发布、旧索引清理故障、服务端已切别名但客户端超时、增改删同步、对账、双 HTTP 适配器搜索。索引与队列均为临时数据库派生的独立命名空间，结束后清理。
- 同一事件循环修复后再验 8 项集成测试通过，退出不再出现未关闭客户端/连接日志。仍有 8 条 ES 7.x 的通配索引清理兼容性警告，未修改实际服务配置。
- `git diff --check` 通过。

Context7 当次连接失败；发布确认行为另对照 [aio-pika 文档](https://docs.aio-pika.com/rabbitmq-tutorial/7-publisher-confirms.html)、[API 说明](https://docs.aio-pika.com/apidoc.html)和本机已安装源码。

## N3 实现

1. FastAPI 和标准库 WSGI 入口统一接受合法的 `X-Trace-ID`，拒绝重复或不符合格式的值并生成新的 Trace ID；响应同时返回 Trace ID 和独立 Request ID。
2. 请求日志覆盖成功、404、校验失败、数据库故障和未处理异常；日志、审计写入和请求响应共享同一个 ContextVar Trace ID。
3. WSGI 请求结束时恢复线程上下文；异步资源在已有事件循环中销毁时改用短生命周期关闭线程，避免 `asyncio.run()` 抛错造成未等待协程。
4. FastAPI lifespan 使用 `AsyncExitStack` 注册数据库、缓存、搜索、会话、图片搜索和后台任务的逆序清理；初始化中途失败也会释放已创建资源，并清空应用日志缓冲引用。日志运行时暂时提升根日志级别到 INFO，关闭后恢复原级别。

## N3 验收记录

新增 `tests/test_trace_lifecycle.py`，覆盖 WSGI 成功/失败响应追踪、ASGI 12 路并发 Trace ID 隔离、事件循环中的 WSGI 异步关闭，以及 lifespan 初始化失败清理。专项结果：

```bash
.venv/bin/python -m pytest -q tests/test_trace_lifecycle.py tests/test_logging_buffer.py tests/test_resilience_wsgi.py
# 18 passed（含 3 个参数化子测试）
.venv/bin/python -m pytest -q
# 955 passed、39 skipped、1650 subtests passed
```

全量测试未启用真实外部服务和浏览器测试；未部署或重启商城。

## N4 实现与验收

后台日志和操作审计在筛选结果变少、刷新或权限切换后，若当前页超出最后一页，会自动回退到最后有效页并重新加载；避免筛选后误显示空白页。权限错误仍保留当前身份，只有会话失效或账号权限被撤销才跳转到对应登录入口。加载请求使用序列号丢弃过期响应，失败状态显示可读错误和“重新加载”，刷新按钮在当前请求结束后恢复。

新增 JavaScript 合同场景覆盖日志/审计分页回退。

```bash
.venv/bin/python scripts/test_javascript.py
# 11 个 Node/VM 文件通过；管理员登录场景 55 项
```

当轮未显式启用 `--browser` 的真实 Chromium 回归；真实浏览器筛选、跳页、刷新、权限变化与失败恢复已在 N6 补齐并通过。

## 运维边界

索引切换结果不确定或旧索引清理失败时，可能残留索引。应先查询别名实际指向，再人工核对并清理。SQL 和 ES 之间的最终一致性仍依赖 outbox 和周期对账。N7 已处理消息格式错误，N8 覆盖共享本机锁目录的并发写入。跨主机协调与多 worker 部署仍需单独评估。

## N5 发布检查和演练边界

新增一条可重复的本地发布检查入口：

```bash
.venv/bin/python scripts/release_check.py
.venv/bin/python scripts/release_check.py --list
# 如已安装 Chrome/Chromium，另运行真实页面测试：
.venv/bin/python scripts/release_check.py --browser
```

入口顺序执行 Python 全量回归、JavaScript/VM 回归与 `git diff --check`；任一失败即停止。`--browser` 额外要求 Chrome/Chromium 及 Node.js 22+。脚本不启动商城、不连接数据库或其他服务、不执行迁移或重建索引。真实 MySQL、MongoDB、Elasticsearch/RabbitMQ 和产品服务测试继续由各测试文件中的显式开关启用，需使用随机临时数据库/命名空间并按运行指引清理。

发布前仍需由目标环境单独完成：备份新鲜度和离线校验、隔离恢复演练、MySQL/OSS/MongoDB/ES/RabbitMQ 连通性、数据库迁移与回滚评估、单 worker 进程配置、反向代理和 Secure Cookie 校验、真实 Chromium 后台流程。当前环境没有 mysql/mysqldump 客户端，未运行真实 MySQL/OSS 恢复；因此 N5 表示本地自动检查入口与文档边界完成，不代表生产发布批准或目标环境演练完成。

本次实际运行 `.venv/bin/python scripts/release_check.py`：Python 958 passed、39 skipped、1650 subtests passed；JavaScript 11 个 Node/VM 文件通过；`git diff --check` 通过。13 项备份/恢复模拟子测试包含在 Python 全量结果内。当轮真实 Chromium 未启用，外部依赖和生产应用均未启动或写入。后续 N6 已在本机 Docker 隔离资源上完成真实浏览器、外部依赖和备份恢复演练，结果见下节。

## N6 实现（2026-12-24）

1. **后台日志/审计真实浏览器验收**：新增 `tests/test_admin_logs_browser.py` 与 `.js`，用独立临时 SQLite、随机超管账号和 uvicorn 启动真实 FastAPI 应用，通过 Chrome DevTools Protocol 驱动真实页面和真实验证码登录。覆盖：
   - 日志与审计真实表单筛选、连续跳页（2→3→4）、`page=4` 条件收窄后自动回退到第 1 页（核对真实请求序列 `page=4` 再 `page=1`）、刷新后页码保持与 Trace ID 列展示。
   - 通过 CDP `Fetch` 拦截对日志和审计分别注入一次 HTTP 503，核对可读错误、“重新加载”按钮、顶部刷新按钮恢复、会话身份保留，以及恢复后重新加载成功。
   - 超级管理员被降为店铺管理员时按既有 scope 合同跳转 `/admin/super-login?reason=forbidden`；随后从 `/admin/login` 真实登录店铺管理员，核对超管菜单隐藏、导航到 audit 被阻止，以及接口返回 `403 需要终端管理员权限` 时保留当前身份且不跳转；最后删除会话验证过期跳转 `/admin/login?reason=expired`。CSP 违规与未捕获脚本异常均为 0。
2. **纳入发布门禁**：`scripts/test_javascript.py` 的真实浏览器注册表新增上述驱动，`--browser` 同时传递 `PHOTO_BROWSER_TESTS=1` 与 `ADMIN_BROWSER_TESTS=1`；默认 Python/JS 测试仍隔离外部服务。当前 `--browser` 共运行 11 个 Node/VM 文件和 2 个真实 Chrome 文件（图片裁剪、后台日志/审计）。本机 WorkBuddy 沙箱内 Chrome 需 `CHROME_NO_SANDBOX=1`（只作用于访问本地隔离应用的测试浏览器），否则浏览器子进程会被系统信号终止。
3. **真实备份与独立 MySQL 恢复脚本**：新增 `scripts/isolated_recovery_drill.py`（`--pull=never` 使用本地已有镜像，默认 `mysql:8.4`）。每次运行创建专属标签的隔离 Docker 网络及全新源/目标容器：
   - 源容器初始化独立随机数据库和合成用户、会话、地址、已支付订单/明细、库存扣减、审计及 9 个触发器；目标容器启动时业务 schema 数为 0、`event_scheduler=OFF`、实例 UUID 与源不同。
   - 因宿主机无 mysql/mysqldump，包装器把临时 `client.cnf` 以 0600 权限送入源容器执行容器内原生客户端，凭据不进入进程参数或输出，并在每次调用后删除容器内临时文件。
   - 原样调用 `scripts/backup_recovery.py` 的 `backup`（包含本地媒体与配置桶当前对象的只读 OSS 快照）、`verify` 和 `restore-check --confirm-isolated-target`。恢复后核对核心表行数、订单金额/状态、明细数量/金额、9 个触发器以及目标事件调度关闭；最后仅删除带本次专属标签的容器和网络，并验证标签资源与工作目录均不存在。
4. **真实工具缺陷修复**：演练首次执行暴露 `scripts/backup_recovery.py` 将 `connect-timeout=5` 写在 `[client]` 下，真实 MySQL 8.4 `mysqldump` 报 `unknown variable 'connect-timeout=5'` 并退出 7。已将该选项移入仅 mysql 客户端读取的 `[mysql]` 段，新增配置段隔离回归测试；演练脚本本身另有 3 项离线单测（参数转发/凭据不入源码、远程 cnf 清理、非自有标签资源拒绝删除）。

## N6 验收记录

### 真实外部依赖 opt-in 回归

在本机 Docker 服务（MySQL 8.4、Redis 7、MongoDB 8、Elasticsearch 7.17.4、RabbitMQ 4、MinIO）上，先 `load_environment()` 再设置各显式开关和独立测试地址（Redis 使用空闲的 db15，业务为 db0），运行 10 个 opt-in 测试类：

```text
tests/test_services.py::{MySQLIntegrationTests,RedisIntegrationTests,ProductContentServicesTests}
tests/test_session_store.py::RealRedisSessionStoreTests
tests/test_async.py::MySQLAsyncORMTests
tests/test_auth_mvp_mysql.py::MySQLAuthMigrationTests
tests/test_mongodb.py::MongoDBDriverTests
tests/test_search_integration.py::SearchPipelineIntegrationTests
tests/test_search_reliability.py::MySQLOutboxCommitOrderTests
tests/test_commerce_optimization.py::MySQLCommerceContentionTests
```

结果：**35 passed、3 subtests passed（39.38s）**，含真实同步/异步 MySQL 库存争抢、提交乱序 outbox、登录 schema 迁移、ES 别名切换确认后超时保留现场、队列退回恢复、商品内容 MySQL+MongoDB+MinIO+ES 链路和 Redis 缓存/会话。测试后复核：临时 `heima_test_*` 等 4 类前缀 schema 为 0、Redis db15 DBSIZE=0、MongoDB 测试库无残留、MinIO `heima-test-*` 桶为 0、ES 无测试索引（仅原 3 个既有索引），业务 schema 未写入。仍有 8 条 ES 7.x 通配删除兼容性警告（ES 8 行为提示），未改服务配置。

### 真实备份与隔离恢复演练

命令：

```bash
.venv/bin/python scripts/isolated_recovery_drill.py \
  --json-output reports/isolated-recovery-drill-2026-12-24.json
```

最近一次完整结果（同时验证了硬清理检查）：

- `backup-complete` → `verify` 返回 `verified` → `restore-check` 返回 `restore-check-complete`。
- 源/目标 `server_uuid` 不同，目标初始无业务库、`event_scheduler` 全程 OFF；恢复 9 个触发器。
- 恢复行数核对：users 1、products 20、orders 1、order_items 1、sessions 1、audit_logs 1、addresses 1；订单总额/状态、明细数量/金额均与源一致。
- 本地媒体 2 个文件与 OSS 当前对象只读快照（`configured-bucket-current-objects`）均复制并逐文件通过大小与 SHA-256 核对，OSS 桶对象未增删。
- 耗时：备份 2.582s、离线校验 0.059s、恢复 2.162s，清理前总计 21.371s。仅为小样本合成夹具耗时，**不是生产规模 RTO 承诺**。
- 清理结果：专属标签容器、网络和临时工作目录均无残留；现有 `heima-mysql` 业务库未建临时库、未写入。

### 完整门禁

实际运行 `CHROME_NO_SANDBOX=1 .venv/bin/python scripts/release_check.py --browser`：

- Python 全量：**962 passed、40 skipped、1650 subtests passed（207.76s）**。默认跳过的 40 项均为显式开关控制的真实服务/浏览器测试；其中 2 个真实 Chrome 测试随后由 `--browser` 阶段单独显式启用并全部通过。
- JavaScript：**11 个 Node/VM 文件 + 2 个真实 Chromium 文件通过**（图片裁剪 3 视口、后台日志/审计 5 组真实流程）。
- `git diff --check` 通过。发布门禁不启动生产应用、不写外部业务数据。

后续可在发布前重复执行：

```bash
CHROME_NO_SANDBOX=1 .venv/bin/python scripts/release_check.py --browser  # 沙箱受限环境加此前缀
.venv/bin/python scripts/isolated_recovery_drill.py
```

## N7 搜索同步异常消息隔离与验收（2026-12-25）

消费者在访问 SQL 前校验整条消息，对格式错误、重复字段或非法编号的消息保留原始字节。隔离投递与正常中继共用发布确认逻辑。处理方式与重复投递边界见 [搜索同步与索引重建](resilience.md#搜索同步与索引重建)。

- 黑盒验证用真实 RabbitMQ 和 ES 在临时 SQLite 环境中发送非法编码消息，核对隔离消息的原始字节与持久化属性，再插入商品并检索命中。搜索集成测试共 9 项通过。WSGI 搜索线程采用单一取消信号，复测时启用 asyncio 调试和资源警告检查，退出时无未关闭客户端提示。
- 白盒验证覆盖非法编码、JSON、重复字段、商品编号类型与范围、历史大批次、发布确认顺序、拒绝或超时后的重试、取消传递以及下游异常。集成测试与搜索压测共用临时索引和两条队列的清理逻辑。压测入口恢复显式传入的 ES/MQ 配置。FastAPI 和 WSGI 各使用 100 件商品、4 个场景、并发 2，共 32 次计量请求，全部通过。
- 质量审查修复了日志队列已满时关停失败、发布检查继承真实服务测试开关、测试读取会话 Redis 配置，以及恢复演练在优化模式下跳过检查和重新加载宿主机 socket 的问题。使用 `python -O scripts/isolated_recovery_drill.py --local-media-only` 完成独立 MySQL 8.4 恢复，核对 7 张表、9 个触发器、订单与明细、2 个本地媒体文件，临时资源清理通过。
- `.venv/bin/python scripts/release_check.py --browser` 通过。Python 970 项通过、41 项按开关跳过、1680 个子测试通过。另有 11 个 Node/VM 文件与 2 个真实 Chrome 文件通过，`git diff --check` 通过。真实服务需通过各专项测试入口单独启用。

## N8 搜索索引并发重建与验收（2026-12-25）

全量重建从创建索引到清理旧索引全程持有别名锁。后台对账获取同一把锁后重新检查漂移，避免重复重建。增量消费者获得锁后才读 SQL，避免先把变更写入旧索引并确认消息，随后又切换到缺少变更的新索引。手动入口与锁目录要求见 [搜索同步与索引重建](resilience.md#搜索同步与索引重建)。

~~~sh
.venv/bin/python -m pytest -q tests/test_search.py tests/test_search_reliability.py tests/test_search_integration_configuration.py
SEARCH_INTEGRATION_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_integration.py -x
~~~

- 本地测试覆盖跨进程命令冲突、持锁进程异常退出、不同别名独立重建、启动等待取消、等待结束后重读 SQL 和对账复查。
- 真实 ES 与 RabbitMQ 共 11 项通过（27.27 秒）。在切换前发起第二次重建，确认只剩一个索引且别名指向正确。另在刷新后、切换前用同版本的新商品替换旧商品，商品总数和版本总和均相同，切换后仍能搜到新商品，旧商品消失。

## N9 恢复库业务验收（2026-12-25）

~~~sh
.venv/bin/python scripts/isolated_recovery_drill.py --with-app --json-output reports/isolated-recovery-drill-2026-12-25.json
~~~

1. 两个 MySQL 8.4 实例的 UUID 不同，目标初始业务库为零且事件调度关闭。恢复后核对 7 张表的行数、9 个触发器、订单与明细金额、2 个本地文件和独立 MinIO 中的商品图片。
2. FastAPI 通过 ASGI 接口验证买家和店长登录、历史已支付订单、目标桶图片 SHA-256，以及 20 件商品重建后的描述关键词检索。ES 启动期间出现短暂断连，后台任务重试后恢复。
3. 买家下单并支付后，库存减少 1、销量增加 1。买家审批退款返回 403 和“需要管理员权限”，店长审批通过后退款金额与支付金额一致，库存和销量回到下单前数值。两次 ES 搜索分别核对支付后版本 3 和退款后版本 4、对应销量以及空 outbox。
4. 备份 4.452 秒，离线校验 0.115 秒，恢复 5.680 秒，应用验收 8.560 秒，含容器启动在内清理前共 43.556 秒。专属标签容器、网络和工作目录清理通过。另用离线测试模拟容器已创建但启动报错，以及版本正确但销量过期的情况。演练专项 8 项通过。

完整执行 `.venv/bin/python scripts/release_check.py --browser`。Python 980 项通过、43 项按开关跳过、1680 个子测试通过（201.26 秒）。JavaScript 11 个 Node/VM 文件和 2 个真实 Chrome 文件通过，`git diff --check` 通过。真实搜索服务和 Docker 恢复演练通过上方命令单独执行。

## N10 搜索逐件对账与验收（2026-12-26）

旧实现仅比较商品数量和版本总和。真实 ES 测试复现了将 9001 换成同版本商品 9002 后，对账仍返回一致的问题。新实现将 ES 总数和版本总和合并为一次查询，分批比较 SQL 与 ES 的商品编号和版本。后台每次最多核对 1,000 件，复核同一差异后才重建。扫描上界、间隔和日志说明见 [搜索同步与索引重建](resilience.md#搜索同步与索引重建)。

~~~sh
.venv/bin/python scripts/release_check.py
.venv/bin/python scripts/test_javascript.py --browser
SEARCH_INTEGRATION_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_integration.py
MYSQL_SEARCH_SYNC_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_reliability.py::MySQLOutboxCommitOrderTests
~~~

- 本地发布检查通过。Python 996 项通过、44 项按开关跳过、1,691 个子测试通过。另跑浏览器套件，11 个 Node/VM 文件与 2 个真实 Chrome 文件通过。
- 真实 ES 与 RabbitMQ 集成测试 12 项通过，含停止增量消费时同版本商品替换后的搜索结果和再次对账。真实 MySQL 乱序提交测试 1 项通过。独立临时 MySQL 库和 ES 索引另验证了两件商品互换版本，异步连接修复后，同步和异步适配器复查均通过。
- 使用临时 SQLite、真实 ES 与 RabbitMQ 演练 10,031 件合成商品。同步适配器完整核对耗时 0.428 秒。将末件编号从 10031 改为 13001，保持版本相同且 outbox 为空。测试中继间隔设为 0.1 秒、全局检查间隔 1 秒，后台启动至观察到索引切换耗时 3.744 秒。检索结果只包含新编号，异步复查通过，继续观察 2.5 秒后别名稳定且只保留一个索引。已清理临时索引和队列。

## N11 备份巡检与恢复前校验（2026-12-29）

离线巡检已有的来源、时间和媒体检查已统一到备份校验流程。修复前，单独运行 `verify` 会接受来源 UUID 缺失、库名格式错误、时间缺时区、媒体标记缺失和对象数错误的清单。现在五种情况均在恢复连接目标 MySQL 前失败。使用示例见 [最新备份离线巡检](resilience.md#最新备份离线巡检)。

模拟导出期间副本挂载消失、复制时清单被改写，两种情况原本都报告成功。现在复制前和发布前复核挂载，暂存副本通过文件校验并与主清单一致后才发布。故障测试核对本次主备份和既有快照仍可用。

~~~sh
.venv/bin/python -m pytest -q tests/test_backup_recovery.py tests/test_isolated_recovery_drill.py
.venv/bin/python scripts/isolated_recovery_drill.py --with-app
~~~

专项 40 项通过，26 个子测试通过。副本挂载状态由测试模拟。真实隔离演练用两个 MySQL 8.4 实例和一次性 MinIO、ES、RabbitMQ，四个备份文件通过校验，最新备份巡检返回 `backup-healthy`。恢复后核对 7 张表、9 个触发器、2 个本地文件和商品图片。ES 启动时出现短暂断连，后台重试恢复。登录、历史订单、20 件商品索引、下单支付和退款通过，支付和退款后分别检索到版本 3 和 4，库存、销量与 outbox 核对通过，临时资源清理完成。

## N12 搜索写入与刷新确认（2026-12-29）

修复前，模拟批量响应缺项时，增量消费仍确认消息，全量重建仍切换别名。现在两个入口共用逐项校验。测试覆盖增量重试、整批和尾批写入、分片刷新不全、别名部分操作报错。切换请求发出前的失败只清理未发布的新索引，切换结果异常时保留现场。

~~~sh
.venv/bin/python -m pytest -q tests/test_search.py tests/test_search_reliability.py tests/test_search_integration_configuration.py
SEARCH_INTEGRATION_TESTS=1 .venv/bin/python -m pytest -q tests/test_search_integration.py -x
~~~

本地专项 78 项通过，76 个子测试通过，真实 MySQL 乱序提交用例按开关跳过。真实 ES 和 RabbitMQ 集成测试 13 项通过，含同一批商品写入和删除连续执行两次后核对检索结果。

## N13 订单恢复与购物车（2026-12-29）

发布检查在 `tests/test_frontend_fallbacks.js` 复现订单恢复后同店新加商品消失。页面此前会在查询到原订单时清除整店购物车，并提示继续支付。现在按订单的待支付、已支付、已取消或已过期状态提示。原单查询和重试由服务端刷新购物车，刷新失败保留当前内容，迟到的响应也会核对购物车是否已经更新。首次提交成功且购物车仍是提交时的版本时，页面立即移除已结算店铺并重新计算其他店铺合计。

运行 `node tests/test_frontend_fallbacks.js`，44 个场景通过。新增场景覆盖恢复刷新迟到时保留后续加购、首次下单刷新失败时保留其他店铺商品与合计。

## N11–N13 发布回归（2026-12-29）

重新运行 `.venv/bin/python scripts/release_check.py --browser` 通过。Python 1,011 项通过、47 项按开关跳过、1,711 个子测试通过。JavaScript 11 个 Node/VM 文件通过，真实 Chromium 图片裁剪和后台日志审计两个套件通过。`git diff --check` 通过。搜索集成和隔离恢复演练分别通过上面的专项命令执行。

## N14 购物车并发更新（2026-12-29）

复现了打开购物车的请求返回较慢时，页面会用旧的空购物车覆盖已经加购的商品。登录、打开购物车、订单恢复和后台刷新现共用读取逻辑，更新的读取和已完成的写入都能使旧读取失效。加购、改数量、单件和批量移除按当前页面内的操作顺序提交。切换账号时丢弃上一账号的待发请求，跨标签页同步发现账号变化时先清空旧购物车和订单列表。

运行 `.venv/bin/python scripts/test_javascript.py`，11 个 Node/VM 文件通过。前端故障恢复 49 个场景通过，含写入失败后继续删除、账号切换时迟到的成功或 401 响应、同一买家重新登录以及新账号购物车暂时无法读取。

## N15 搜索消费者重连（2026-12-29）

原先队列迭代器结束后，中继继续运行并更新消费者健康时间。消费者单独取消还会中断整个同步任务。现在后台发现消费任务提前结束时报告故障，关闭旧连接后再重连。正常关闭时收集子任务的取消结果，保留主任务的取消信号。

三种意外结束、主动关闭和对账调度均已回归。搜索专项 80 项通过、1 项按开关跳过、79 个子测试通过。在真实 ES 和 RabbitMQ 的临时资源上，让首次消费函数直接返回，确认第二次订阅使用新队列对象，此后插入的商品可检索。

## N16 买家订单与退款（2026-12-29）

复现了退出登录后，迟到的订单列表和退款详情分别重新打开弹窗。退出、登录失效和跨标签页更换买家现在共用清理逻辑，清空订单、分页、结算和退款表单。页面按登录会话核对订单请求，重新登录后可立即发起独立的原单查询。旧请求无法清除新的待确认记录，也无法关闭新买家的退款表单。

运行 `.venv/bin/python scripts/test_javascript.py`，11 个 Node/VM 文件通过。前端故障恢复 56 个场景通过，覆盖同账号重新登录、提交前切换账号、支付、取消、确认收货，以及退款详情和退款提交迟到。

## N17 结算时核对购物车（2026-12-29）

在临时 SQLite 库中，结算页显示 1 件共 79 元，另一次加购后用原页面信息提交，得到 2 件共 148 元的订单。现在购物车按店铺提供版本，结算页记录打开时的版本。新订单在买家与商品加锁后复核商品编号、数量、单价和运费，冲突时返回 409。页面刷新购物车，提示买家重新核对。已有订单先按原幂等键和请求指纹校验，兼容历史订单和待确认记录。

WSGI 和 FastAPI 的两项接口回归通过。交易与批量读取专项 30 项通过、3 项按开关跳过、24 个子测试通过。覆盖同总价下调换两件商品的数量、店铺清空、其他店铺数量变化、205 行分批结算、幂等重放，以及冲突时库存、优惠券和订单等数据保持一致。前端故障恢复 59 个场景通过，含购物车写入期间阻止结算、店铺消失后防止误选其他店铺、版本冲突后重新确认。

本机 MySQL 使用随机临时库，4 项专项通过。同步和异步买家分别取购物车版本，再同时争购 205 种商品。仅一笔下单成功，另一方收到 409，库存合计为 0，失败方保留 205 行购物车。另覆盖价格、运费变化和订单资源释放。

~~~sh
MYSQL_ASYNC_TESTS=1 MYSQL_COMMERCE_TESTS=1 .venv/bin/python -m pytest -q \
  tests/test_async.py::MySQLAsyncORMTests::test_checkout_rechecks_prices_and_shipping_for_the_selected_store \
  tests/test_commerce_optimization.py::MySQLCommerceContentionTests
~~~

## N18 真实浏览器结算验收（2026-12-29）

复用后台日志与审计测试的临时 SQLite 服务和独立 Chrome 配置目录。浏览器从商品详情加购，注册后继续原操作，打开 1 件商品的结算页。测试通过独立的购物车 API 请求将数量改为 2，保留页面上的原报价。首次提交后核对订单数为 0、提交按钮禁用、显示重新核对提示。重新打开购物车并确认 2 件后，订单数为 1，金额与更新后的购物车一致。退出后检查订单列表和地址输入已清空。直接查询临时数据库确认只有一条明细、数量为 2、库存扣减 2、购物车为空。

N14 至 N17 运行 `.venv/bin/python scripts/release_check.py --browser` 通过，Python 1,017 项通过、50 项按开关跳过、1,718 个子测试通过。N18 补充真实结算流程后重新运行 `.venv/bin/python scripts/test_javascript.py --browser`，11 个 Node/VM 文件和 2 个 Chromium 文件通过。MySQL 专项单独执行。

## N19 收货地址变更与默认地址（2026-12-29）

WSGI 与 FastAPI 均复现了已选地址在另一处被修改后，旧页面仍能按新地址下单。现在携带购物车版本并选择已存地址时，在买家锁内核对收货人、电话和详细地址。任一项变化返回 409，优惠券和购物车可继续使用。订单已创建后删除地址，重试仍返回原订单。旧客户端省略购物车版本时继续按地址编号取值。

真实 MySQL 测试还复现了修改唯一默认地址时返回 503。默认地址补选现先查候选编号，再按买家和地址编号更新，两个操作在同一事务内完成。取消默认优先选其他地址，删除默认优先选最新剩余地址。SQLite 专项 51 项通过、3 项按开关跳过、7 个子测试通过。真实 MySQL 的编辑与删除、结算冲突、旧客户端地址与优惠券测试 3 项通过。

## N20 个人中心异步响应（2026-12-30）

新增回归复现了关闭并重新打开地址页后，较早的慢请求覆盖新内容。地址、优惠券、浏览历史和账号设置现同时核对发起时的买家会话、请求序号、页码与弹窗状态。退出再登录同一账号也会使旧请求失效；过期请求的成功结果和加载错误均不再影响当前页面。

设置保存、密码修改和地址保存会在响应返回后检查当前会话，避免退出后迟到的设置响应重新写入旧身份或覆盖新买家的昵称。删除地址、领券和清空历史的旧响应不再触发新会话的刷新与成功提示。评论和客服提交也复用会话检查。地址编辑器每次打开有独立序号，旧保存响应不能关闭、报错或解锁新表单，重新打开时恢复提交按钮。

前端故障恢复从 62 个增加到 71 个实际脚本场景，包含四种个人中心页面重开、历史翻页乱序、同账号重新登录、退出和换账号后的设置成功/失败、地址编辑器重开、密码响应迟到以及正常保存成功。真实浏览器结算脚本补充等待地址与优惠券加载完成、提交按钮可用，避免点击加载中的禁用按钮。

~~~sh
.venv/bin/python scripts/release_check.py
.venv/bin/python scripts/test_javascript.py --browser
~~~

本地发布检查通过：Python 1,020 项通过、52 项按开关跳过、1,721 个子测试通过；11 个 Node/VM 文件通过，前端故障恢复 71 个场景通过，`git diff --check` 通过。此次未执行真实 MySQL、搜索服务或备份恢复专项，也未部署或重启商城。

真实 Chromium 两个套件通过：图片裁剪 1 项（3.82 秒）；后台日志/审计、权限恢复及买家购物车冲突与重新确认结算 1 项（4.33 秒）。浏览器仅访问临时 SQLite 商城，未使用业务数据库；新增个人中心乱序与会话场景由 Node/VM 控制响应回归验证。

## N21 商品相册与媒体生命周期（2026-12-30）

商品详情返回有序图片列表，含主图最多 9 张相册及 20 张详情图；主图始终位于相册首位。旧客户端省略图片列表时保留已有图片。图片列表与商品在同一事务中更新，版本冲突回滚，更新审计保存前后图片快照。商品列表保持只含主图，避免额外响应开销。SQLite 和 MySQL 定义新增 `product_images`、`media_assets`，迁移工具兼容旧源库。

后台支持批量上传、排序、设置主图、说明和删除；上传期间阻止保存与图片结构调整，编辑器重开后丢弃旧上传结果。商城支持缩略图、切图、键盘与触屏切换、原图放大及有序详情图。上传图片按需生成最长边 320 或 1280 像素的 WebP，缓存失败时保留原图可读。

图片登记约束店铺归属，商品 HTML 图片接受同样检查。清理命令默认预览且不连接对象存储，仅处理登记过、超过保留期、无商品和订单引用的图片。正式执行先标记、再删除原图和派生图；失败可重试，删除标记阻止旧引用复活。重复上传相同内容重新计算保留期，防止编辑器尚未保存时立即进入清理候选。远端故障时持久删除意图的语义和部署升级步骤见 [清理说明](resilience.md#商品上传图片清理)。

完整性检查发现商品 13–20 缺失主图，已补齐对应 8 张本地 SVG 素材；检查结果 20/20，并纳入发布检查。异常用途字段（数组、对象和布尔值）返回输入错误。回归覆盖双入口图片保存、旧客户端、版本冲突、历史订单与 HTML 引用保护、清理失败重试、重复上传保留期及无存储连接的预览。

~~~sh
.venv/bin/python scripts/check_product_images.py
.venv/bin/python -m pytest -q tests/test_product_images.py tests/test_release_check.py
.venv/bin/python scripts/test_javascript.py --browser
.venv/bin/python scripts/release_check.py
~~~

真实 Chromium 两个套件通过：图片裁剪 1 项（3.70 秒）；后台日志、权限恢复、相册/详情图上传与主图设置、商城切图/原图放大/缩略图及买家结算 1 项（4.97 秒）。11 个 Node/VM 文件通过，CSP 违规与未捕获脚本异常均为零。真实浏览器使用临时 SQLite 商城；未在业务数据库运行媒体清理，未部署或重启商城。

最终发布检查通过：Python 1,040 项通过、52 项按开关跳过、1,747 个子测试通过（192.89 秒）；11 个 Node/VM 文件、20/20 件演示商品主图及 `git diff --check` 通过。最后补充图片标识长度限制后，图片与发布检查专项再次通过：24 项测试、28 个子测试。此次未启用真实 MySQL、MinIO 或搜索服务专项，新表的目标环境升级与真实存储清理演练仍需单独执行。

## 仍需目标环境完成的事项

本地隔离环境验收通过不等于生产发布批准。以下仍需在目标环境由运维单独完成：

- 使用目标环境的备份、凭据和实际部署拓扑重复业务验收。N9 使用合成数据、进程内 ASGI 请求和独立服务容器，验收范围见 [本机隔离演练](resilience.md#本机可重复的真实隔离演练)。
- 加密与不可变/异机备份存储、专用备份账号权限、定时告警送达、与数据规模匹配的 RPO/RTO 目标及大库实测。
- 生产反向代理 HTTPS、可信代理头与 `COOKIE_SECURE=1` 会话 Cookie、单 worker 进程守护、迁移/回滚窗口及 DDL 锁表评估。
