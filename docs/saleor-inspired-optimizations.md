# 参考 Saleor 的结算与审计优化

日期：2026-12-23。对照基线：黑马商城 `aec878f`。Saleor 阅读版本固定为 `30e96205b5ec2045a8f298aea62f831a296eecfe`，避免把其不断变化的 main 分支当成稳定规范。

## 源码阅读与取舍

| 参考实现 | 可借鉴的机制 | 本项目的处理 |
| --- | --- | --- |
| [库存锁](https://github.com/saleor/saleor/blob/30e96205b5ec2045a8f298aea62f831a296eecfe/saleor/warehouse/lock_objects.py) | 对目标集合按主键排序并锁定 | 同步 MySQL、异步 ORM 均按商品 ID 升序、去重后每批最多 200 个锁定；空集合不查询，缺失 ID 保留为 None。 |
| [结算创建订单](https://github.com/saleor/saleor/blob/30e96205b5ec2045a8f298aea62f831a296eecfe/saleor/checkout/complete_checkout.py) | 在事务中批量创建明细，重复结算复用原订单 | 订单明细改用 executemany，每批最多 200 条；购物车按同一批商品删除。沿用当前幂等键与请求摘要校验。库存仍逐项条件更新并核验受影响行数。 |
| 同一结算模块的 transaction.on_commit | 订单写入和外部通知分离 | 保留现有搜索事务 outbox 与提交后参数镜像。商品管理事务内的鉴权与审计改用 SQL 行，不再读取 MongoDB 参数。 |
| [业务事件](https://github.com/saleor/saleor/blob/30e96205b5ec2045a8f298aea62f831a296eecfe/saleor/order/events.py) | 用结构化数据记录业务动作与操作者 | 修正当前商品修改/上下架审计，记录 SQL 的真实前后值、参数与版本，避免混入关联店铺展示字段和旧镜像。 |
| [DataLoader](https://github.com/saleor/saleor/blob/30e96205b5ec2045a8f298aea62f831a296eecfe/saleor/graphql/core/dataloaders.py) | 合并关联读取、控制查询数量 | 本项目的商品、购物车和订单列表已有批量装配；本轮保留这些接口，并对结算补充批量与回滚测试。 |

继续采用现有 FastAPI/WSGI、REST 和 MySQL/SQLite 架构。本次不迁入 GraphQL、Django、多仓库、真实支付或插件系统；这些需要单独的产品目标和迁移设计。参考实现仅用于设计对照，没有复制 Saleor 的业务实现。

## 落地行为

- 指定店铺结算时，仅选择并锁定该店商品。获取锁后再次按同一店铺读取，并逐个比较商品 ID；等待期间商品换店或集合变化时，拒绝本次结算。其他店商品、其他用户购物车不被删除。
- 所有库存扣减仍有 `stock>=quantity` 和上架状态条件，任何一项失败均回滚；没有用无法逐项检查成功数量的批量更新替代它。
- 订单、库存、明细、优惠券、购物车、地址和跟踪事件处于同一事务。后续批次失败时，前面批次也回滚。
- 商品审计直接记录数据库写入后的实际快照，包含 params、detail_html、version。商品写入和审计写入同事务提交；审计写入失败时商品修改回滚。
- 商品详情返回仍在提交后组装，保留 MongoDB 读修复与 SQL 回退；提交后的详情读取可能包含之后发生的更新，事务审计快照则固定为本次写入的版本。
- 审计搜索的 LIKE 显式声明反斜杠转义，使 `%`、`_` 和反斜杠在 SQLite 与当前 MySQL SQL 模式下都按字面量搜索。

## 数据库调用对比

在独立临时 SQLite 数据库中，通过 SQLAlchemy `before_cursor_execute` 统计一次异步结算的驱动调用。旧版使用 `aec878f` 的 Commerce 和原逐商品 ORM 锁查询，新版使用当前实现；相同种子和用户，每个购物车另含一件未结算店铺商品。金额和订单明细数量均校验。

| 本次结算商品数 | 优化前调用数 | 优化后调用数 | 调用数减少 |
| ---: | ---: | ---: | ---: |
| 1 | 18 | 17 | 5.6% |
| 50 | 214 | 66 | 69.2% |
| 205 | 834 | 224 | 73.1% |

205 件商品场景：SELECT 从 216 次降至 12 次，INSERT 从 207 次降至 4 次，购物车 DELETE 从 205 次降至 2 次。统计的是驱动调用次数，executemany 记作一次调用，不等同于数据库内部执行语句数、网络包数量或业务吞吐。SQLite 不提供 MySQL 行锁语义，因此锁竞争另用真实 MySQL 验证；未据此声称 QPS 提升比例。

## 验证

```bash
.venv/bin/python -m pytest -q
.venv/bin/python scripts/test_javascript.py
MYSQL_COMMERCE_TESTS=1 .venv/bin/python -m pytest -q tests/test_commerce_optimization.py::MySQLCommerceContentionTests
```

- Python 全量：933 passed、35 skipped、1630 subtests passed。跳过项包括未显式启用的外部服务和真实浏览器测试。
- JavaScript：11 个 Node/VM 文件通过。
- 新增默认回归：14 项通过，覆盖同步/异步适配器、205 件商品跨批次、后批次失败整体回滚、店铺切换、快照与幂等重放、审计参数、字面搜索、ORM 对象刷新及有界排序锁查询。
- 真实 MySQL：1 项通过。同步与异步后端同时争抢同一组 205 件商品的最后库存，输入锁集合顺序相反，结果一方 201、一方 409；仅生成一笔订单及 205 条明细，库存为零，失败方购物车保留。仅在随机测试数据库中操作并于结束后清理，未修改实际商城业务表。

本轮没有部署或重启商城，未调整真实数据库表结构，没有新增运行依赖。Saleor 源码副本和本地测量原始结果曾临时保存在被忽略的 `.local/` 中，已于 2026-12-30 验收后清理，测量结论保留在本文。Context7 当次不可用，SQLAlchemy 接口另对照其 [2.0 异步文档](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)。
