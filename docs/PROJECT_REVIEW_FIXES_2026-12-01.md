# 2026-12-01 项目审查修复记录

对应[项目审查报告](../reports/project-review-2026-12-01.md)，共 18 项：H1–H3、M1–M9、L1–L6。报告内容保留不变，根目录的重复副本已于 2026-12-30 清理。本记录说明实现、验证结果和部署要求；首次修复后执行的真实 MySQL 迁移及 GitHub CI 结果见文末。

## 逐项处理

2026-12-30 验收后的仓库清理删除了 `scripts/legacy/` 中未被运行入口或测试引用的历史手工脚本；下表保留当时的迁移和验证记录。正式测试、压测工具及验收报告继续保留。

| 编号 | 修复内容 | 主要验证 |
| --- | --- | --- |
| H1 | 移除 POST /api/admin/setup，管理员授权统一使用 manage_admin.py；GET 仅返回状态，can_setup 始终为 false。后台页面、README 和测试改为注册普通账号后由服务器 CLI 授权，授权时撤销已有会话。 | test_admin_cli_only.py；两后端真实 HTTP 黑盒；企业验收。覆盖回环代理、伪造转发头、未初始化库及旧会话。 |
| H2 | 新增 app/request_client.py，认证与图片搜索复用可信代理解析；仅信任明确配置的连接对端，按从右向左的 XFF 链识别客户端。禁用 Uvicorn 自动改写地址，并统一可信 HTTPS 协议的同源校验。 | test_request_client.py、test_rate_limit_proxy.py。覆盖 IPv4/IPv6、多级代理、非法或重复头、配置错误、真实限流桶和 Origin。 |
| H3 | 两后端的购物车与订单变更统一走 Commerce，删除 logic.py 内重复变更实现。共享连接协议和加锁顺序；库存条件扣减、优惠券占用均校验 rowcount，失败完整回滚。后台取消同样复用该实现。 | test_commerce_contract.py、并发订单回归、两后端黑盒。覆盖七个变更入口、强制扣库存/优惠券失败、事务内账号状态、过期支付及后台取消。 |
| M1 | 商品及店铺、订单明细及退款、物流和顾客信息按页批量预取；保持分页顺序、权限、返回字段及详情 404。 | test_batched_reads.py。商品列表 3 次、购物车 2 次、顾客订单 5 次、后台订单 6 次 SQL；不随页内行数增长，不含鉴权、过期处理或外部搜索调用。 |
| M2 | 密码校验对非法分段、算法、轮数、摘要和输入类型返回 false，限制轮数上界，兼容有效历史 hash；登录返回 401。 | test_security_passwords.py；两后端实际登录路径，失败不创建会话。 |
| M3 | 模块导入不执行 create_app；保留延迟 ASGI 兼容入口，run.py 使用工厂加载。 | test_startup_contract.py；检查导入不加载环境、不构造服务及正常启动。 |
| M4 | run.py 统一拒绝 workers 非 1 的配置，README 说明所有进程内状态的限制。 | test_startup_contract.py。 |
| M5 | 移出受版本控制的非 Markdown 运行产物；压测 HTML/JS 迁往 scripts/browser-stress；根目录五个历史脚本迁往 scripts/legacy，其中 Redis 检查脚本更名。修正归档后的根路径定位，去除硬编码连接覆盖，保留敏感报告忽略规则。 | 两后端黑盒均断言压测静态资源为 404；Python/JS 语法检查；凭证安全回归。 |
| M6 | .env.example 明确声明 COOKIE_SECURE=0，说明生产 HTTPS（含代理终止 TLS）应设为 1。 | 配置与 README 核对、认证 Cookie 回归。 |
| M7 | orders 新增 refund_status，使用 none/pending/approved/rejected；申请、审核与业务变更处于同一事务。统计统一按字段排除已退款收入。兼容旧 status，SQLite/同步及异步 MySQL 增量升级与历史回填保持一致。 | test_refund_status.py；后续已执行本机真实 MySQL 迁移及同步/异步订单集成回归，结果见文末。 |
| M8 | 商品检索转义字符串改为 escaped，保留 search 为搜索引擎对象。 | 商品 SQL/ES 路由回归与批量读取测试。 |
| M9 | stdlib 后台路由只鉴权一次，将结果传入业务分发；继续在解析受保护请求前鉴权。 | test_commerce_contract.py 及权限回归。 |
| L1 | OpenAPI operationId 包含方法与路径，原生与兼容文档保持唯一。 | test_api_route_contracts.py。 |
| L2 | 两后端统一验证订单 ID：长度 1–40，ASCII 字母、数字、下划线或连字符；保留历史 OLD_ORDER 等合法 ID。 | test_api_route_contracts.py；实际接口验证历史 ID 与非法边界。 |
| L3 | 删除 HTML 清洗中两分支相同的三元表达式。 | 页面及 HTML 清洗回归。 |
| L4 | 保留正在使用的 .venv，将旧 venv、.idea、.coverage、.pytest_cache 归档到 .local；pytest/coverage 后续产物指向 .local，补齐忽略规则。 | 根目录及配置核对、完整 pytest 回归。 |
| L5 | 依赖检查集中到 app/dependencies.py，按后端与启用服务选择；同步 pyproject 的可选依赖声明，增加声明一致性检查。 | test_startup_contract.py。 |
| L6 | 新增 scripts/test_javascript.py，登记并校验全部 8 个实际 JS 测试文件；GitHub Actions 分别运行 Python 和完整 Node/真实 Chromium 测试。 | 全部 7 个 Node/VM 文件、1 个真实 Chrome/CDP 文件通过；真实浏览器覆盖桌面和移动视口。GitHub 首次远程运行两个任务均成功，见文末。 |

## 保留的同批修复

- 企业验收按 Cookie 名识别有效的 heima_session，验证其安全属性，避免第一条清除旧 Cookie 的响应头造成误报。
- clear_tokens 的删除 Cookie 跟随 COOKIE_SECURE，两后端行为一致。
- 仅显式启用 SEARCH_INTEGRATION_TESTS=1 时恢复 ES/MQ 的导出配置或加载项目配置；普通测试继续隔离外部服务，避免 setdefault 无法覆盖测试导入时置空的配置。

## 最终验证

| 验证入口 | 结果 |
| --- | --- |
| .venv/bin/python -m pytest -q | 565 passed、29 skipped、731 subtests passed；1 条现有 Starlette/httpx 弃用警告。 |
| .venv/bin/python scripts/test_javascript.py --browser | 7 个 Node/VM 文件、1 个真实 Chrome/CDP 文件全部通过。 |
| .venv/bin/python scripts/blackbox_api.py --backend stdlib | 77/77，真实 TCP 服务与临时 SQLite。 |
| .venv/bin/python scripts/blackbox_api.py --backend fastapi | 77/77，真实 TCP 服务与临时 SQLite。 |
| .venv/bin/python scripts/enterprise_quality.py | 20/20，隔离的进程内 WSGI 验收。 |
| .venv/bin/python -m compileall -q app scripts tests | 通过。归档手工脚本仅检查语法，没有连接或变更商城业务库。 |
| node --check scripts/browser-stress/frontend_stability_5000.js | 通过。 |
| git diff --check | 通过。 |

本轮最终 HTTP 报告保存在 /private/tmp/heima-review-blackbox-stdlib-final-2026-12-01.json 和 /private/tmp/heima-review-blackbox-fastapi-final-2026-12-01.json，各有同名 Markdown；企业验收结果为 /private/tmp/heima-review-enterprise-final-2026-12-01.json。

首次修复的验证边界：29 项条件跳过不计入通过；当时未执行真实 MySQL 表迁移、行锁争用或全部外部服务集成。后续已补充本机真实 MySQL 迁移、并发集成测试和 GitHub CI 核查，详见文末；这仍不等同于所有外部服务均已验证。

## 升级与配置

1. 管理员：先注册普通账号，再由服务器管理员使用商城相同的环境和数据库配置运行 manage_admin.py --phone <已注册手机号> --super-admin，随后重新登录。HTTP 初始化不会恢复。
2. HTTPS：设置 COOKIE_SECURE=1。TRUSTED_PROXY_NETWORKS 只填写实际代理对端 IP/CIDR；入口代理须覆盖外部提供的 X-Forwarded-For 和 X-Forwarded-Proto。直接使用 Uvicorn 时加 --no-proxy-headers；启动方式仍为单 worker。
3. 退款迁移：其他已有 MySQL 库若日常运行使用 MYSQL_INITIALIZE_SCHEMA=0，更新代码后须先使用具备建表、改表和触发器权限的管理配置，执行 MYSQL_INITIALIZE_SCHEMA=1 .venv/bin/python scripts/check_mysql_async.py --initialize，完成 refund_status 添加与历史回填，再切回运行账号和 MYSQL_INITIALIZE_SCHEMA=0。迁移支持中断后重试，已初始化字段不在每次启动时重写。本机已配置数据库现已完成该迁移。
4. 产物归档：47 个原受版本控制的非 Markdown 报告（共 17,109,679 字节）保存在 /private/tmp/heima-review-artifacts-2026-12-01/reports/，工作区以删除呈现；未重写 Git 历史。该临时目录可能被系统清理，需要长期保存时应另行备份。
5. 本机开发状态：旧 venv、.idea、.coverage、.pytest_cache 曾归档到 .local/archived-dev-state-2026-12-01/，不进入版本控制。2026-12-30 清理了归档中的旧虚拟环境和测试缓存，保留 .idea 设置与当前可用的 .venv；审查报告统一保存在 reports/。

## 后续实际执行：MySQL 迁移与 GitHub CI

2026-12-01 根据用户指令执行，目标为项目当前配置的本机 MySQL 8.4.13；未打印或提交连接凭据。

- 迁移前确认实际订单表缺少 refund_status，并比对连接与备份容器的 server_uuid，确保备份和迁移作用于同一实例。
- 使用 mysqldump --single-transaction 完整备份表、触发器、存储过程和事件。备份为 data/private/review-migration-2026-12-01/20261201T100810Z-before.sql，大小 4,160,828 字节，文件权限 0600；该目录被 Git 忽略。相邻 verification.json 保存校验记录。备份仅存本机，不随代码推送。
- 执行正常异步初始化流程，退出码 0。refund_status 为 VARCHAR、NOT NULL、默认 none；8,191 条原订单均为 none，当前库没有历史退款，非法状态数及退款回填不一致数均为 0。
- 对 19 张业务表按主键排序核对迁移前后行数和 SHA-256 指纹；排除新增退款字段及三张缓存/同步控制表后，原业务数据完全一致。
- 补跑真实 MySQL 同步和异步集成测试，13/13 通过、0 跳过，覆盖订单优惠券、支付退款统计、最后一件库存竞争、后台取消与付款竞争、事务超时和取消回滚。所有测试使用随机隔离库并在结束后清理。
- 首次补跑发现两条异步管理员测试准备代码把 MySQL 的路径标识误作 SQLite 文件。现已改为传入数据库实例，按后端使用真实连接，并在线程中执行同步 CLI 授权与验证码读取；相关 MySQL 用例和 SQLite 回归均已通过。
- 修正测试夹具后重新执行完整 Python 回归：565 passed、29 skipped、731 subtests passed，1 条现有弃用警告。
- 原修复提交 542b29a7436ba6f623105c543ac2e2ef01860c49 已位于 origin/main。GitHub Actions Tests #1（运行 ID 46618245145）状态为 Success，Python 任务耗时 2 分 37 秒，JavaScript/真实 Chromium 任务耗时 51 秒；总耗时 2 分 41 秒。两条警告为官方 Actions 使用 Node.js 20 运行时的弃用提示，未导致失败。本机随后修正的测试夹具须以新提交对应的后续 CI 结果为准。
