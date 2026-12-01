# 历史手工工具

这里归档原项目根目录中的模拟购买与 Redis 手工检查脚本。它们不是自动化测试，未纳入验收入口；部分模拟脚本会修改指定数据库的库存、销量或测试数据，仅供参考，不应对商城业务库运行。

原 test_redis.py、test_redis_integration.py 分别改名为 redis_connection_check.py、redis_integration_check.py，避免被误认为 pytest 用例。项目根目录定位已随目录迁移修正；连接配置统一读取运维提供的环境与 .env，不再覆盖为硬编码本机账号。

需要可重复验证时，使用项目根目录 README 中的 scripts/enterprise_quality.py、scripts/blackbox_api.py、scripts/stress_purchase_wave.py 和正式测试套件。这些入口使用独立临时测试数据。
