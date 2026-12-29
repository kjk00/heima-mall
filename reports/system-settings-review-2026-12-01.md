# 系统设置模块质量审查

日期：2026-12-01。审查对象：工作区未提交的「系统设置」功能（`app/system_settings.py`、`app/static/admin_settings.js`、`admin_settings.css`、`admin.html` 设置分区、`index.html`/`app.js`/`pages.js` 品牌接入、两套 schema 与迁移脚本、`tests/test_system_settings.*`）。

本次为只读审查：除本报告与工作区记忆文件外，未修改任何运行代码、测试、数据库或服务。

## 结论

**评级 A-（8.5/10），相对项目基线（B+）是完成度最高的模块之一。** 权限、乐观锁、输入校验、并发语义、两套服务器与 OpenAPI 同步、测试深度均达到可交付水准，未发现安全缺陷或数据损坏风险。

确认 **3 项 P1、7 项 P2、5 项 P3**，其中只有 1 项是「对外承诺与实现不符」的实质问题：

1. 表单帮助文案与 README 都声称「每页商品数量适用于首页、商品搜索和**店铺列表**」，但店铺列表根本没有分页（`GET /api/stores` 返回全部在营店铺，前端只用于下拉筛选），后台店铺列表固定 10 条。这是本次功能唯一对外说不准的地方。
2. 模块注册表在 `routes.py` / `server.py` / `main.py` 各有一份，加模块要改三处，漏改即运行时 KeyError。
3. 可写字段由 `PUBLIC_FIELDS[:4]` 切片 + SQL 列顺序 + 参数顺序三处隐式耦合，调整默认值字典顺序会静默错位。

## 验证记录（本次实测）

| 项目 | 命令 | 结果 |
| --- | --- | --- |
| 后端契约测试 | `.venv/bin/python -m unittest tests.test_system_settings -v` | 18/18 通过，6.28s（WSGI 9 + FastAPI 9） |
| 前端脚本测试 | `node tests/test_system_settings.js` | 15 个场景通过（跑真实 `admin_settings.js`） |
| 相邻回归 | `node tests/test_admin_permissions.js`、`node tests/test_pages.js` | 通过 |
| 全量回归 | `.venv/bin/python -m unittest discover -q` | 614 通过 / 29 跳过，93.3s |
| 缺表行为 | 临时库 DROP 表后 `GET /api/system/settings` | 503「数据库暂时繁忙」，并写 ERROR 日志（见 P2-1） |
| 公开接口响应头 | 同上 | `Cache-Control: no-store`，无 ETag（见 P2-2） |
| 展示字段边界 | 直接构造 `SystemSettingsInput` | 换行、制表符、零宽字符、60 个 emoji 均通过（见 P2-6、P2-7） |

## 做对的地方（不建议改动）

- **权限闭环**：`require_super_admin` 同时校验 `role`、`is_active`、`is_super_admin`；匿名 401、顾客/店铺管理员 403、停用超管持旧 Cookie 仍 403，全部有断言。
- **乐观锁正确**：版本比对 + `WHERE id=1 AND version=?` + `rowcount` 复核，且读-比-写整体落在项目既有序列化事务内（SQLite `BEGIN IMMEDIATE` / MySQL 守卫行 `FOR UPDATE`）。测试用线程屏障真跑并发，首次保存与二次保存都只允许一个赢家。
- **校验严格**：`extra=forbid` 挡住 `id`/`updated_at`/`smtp_password` 等注入；`type(x) is int` 挡住 `True`/`24.0`/`'24'`；trim 与长度/枚举边界均覆盖。
- **默认值不落库**：读接口不写库，首次保存才 `INSERT`（`version=0` 语义清晰），测试断言 snapshot 为空。
- **前端竞态处理**：请求序列号 + 身份对象比对，旧响应不会覆盖新账号状态；加载/保存互斥；失败 fail-closed（字段保持禁用）；409 单独文案；错误文本用 `textContent`，站名/公告/页脚一律 `textContent` 写入，无 XSS 面。
- **测试深度**：后端用例同时覆盖 WSGI 与 FastAPI 适配器；前端 418 行用例覆盖 409、迟到响应、跨账号、权限变化、XSS 文本。

## P1

### P1-1 「店铺列表」分页承诺未实现

位置：`app/templates/admin.html:25`（`<small>适用于首页、商品搜索和店铺列表。</small>`）、`README.md:118`。

实测：`app/shops.py:55 async def stores(connection, q='')` 无分页参数，`app/static/account_features.js:106 loadStores()` 只把 `/stores` 结果填进下拉框；后台店铺列表 `app/shops.py:105 admin_stores(..., page_size=10)` 固定 10 条，也不读取 `catalog_page_size`。因此该设置实际只作用于商品目录（首页 / 搜索 / 分类 / 店内商品）。

影响：管理员会以为改了就能控制店铺列表的条数，属于对外承诺与实现不符；这类文案偏差在验收时最容易被当成「功能没生效」。

修复方向：二选一。要么把文案改成「适用于首页、搜索结果与店内商品列表」，README 同步；要么真的给 `/stores` 与后台店铺列表接上分页并读取该设置（改动面明显更大，不建议为演示项目做）。

### P1-2 模块注册表三处重复

位置：`app/routes.py:184`、`app/server.py:201`、`app/main.py:340`。

三处各维护一份 `{'shops':…, 'features':…, 'photo_search':…, 'auth_mvp':…, 'system_settings':…}`。本次新增模块必须三处同时改，漏一处就会出现「OpenAPI 有、真实路由 500」或反之。

修复方向：抽 `app/modules.py` 暴露单一 `MODULES` 字典，三处改为引用；顺带可让 `openapi_document()` 不再 `import` 具体模块。

### P1-3 可写字段三重隐式耦合

位置：`app/system_settings.py:17-18`（`EDITABLE_FIELDS = PUBLIC_FIELDS[:4]`）、`:41`（`values = tuple(getattr(payload, f) for f in EDITABLE_FIELDS)`）、`:44-51`（INSERT/UPDATE 列顺序）。

字段顺序同时被三处依赖：`DEFAULT_SETTINGS` 的字典序、`EDITABLE_FIELDS` 的切片、SQL 列与占位符顺序。任何人往 `DEFAULT_SETTINGS` 里插一个键（或调序），切片就会包含 `version`/`updated_at`，写入会静默错位——因为类型恰好兼容，错误不会立刻暴露。

修复方向：显式声明 `EDITABLE_FIELDS = ('site_name', 'announcement', 'catalog_page_size', 'footer_text')`，并据此生成列名与占位符（`', '.join`），去掉切片。

## P2

### P2-1 缺表时公开接口 503 并持续刷日志

`app/system_settings.py:21-25` 未捕获数据库异常。老部署若「先起进程、后建表」，或使用 `MYSQL_INITIALIZE_SCHEMA=0` 而忘记初始化，`GET /api/system/settings` 会稳定 503（实测），商城端因为 `app.js:137` 的 catch 回退到默认值而「看起来正常」，但每客户端每 30 秒写一条 ERROR 日志，排障成本高。

建议：捕获 `sqlite3.OperationalError`/SQLAlchemy 对应异常返回 `DEFAULT_SETTINGS`，或启动时自检 `system_settings` 表并在缺失时显式失败退出（比 503 更好定位）。README 已写明升级步骤，代码侧再兜一层更稳。

### P2-2 公开接口无缓存，30 秒轮询直打数据库

`app.js:797-798` 每 30 秒 `syncStorefront()` → `loadSystemSettings()`；响应头 `Cache-Control: no-store` 且无 ETag。单行表查询压力可控，但这是每客户端每 30 秒一次的固定开销，且可被任意匿名请求放大。

建议：进程内 TTL 缓存（5–10 秒）或 ETag/`If-None-Match` 返回 304；项目已有 `app/cache.py` 与 Redis 熔断回源，接入成本低。

### P2-3 `updated_at` 用 `VARCHAR(20)` 刚好卡满

`app/mysql_schema.sql:12 updated_at VARCHAR(20)`，而 `%Y-%m-%dT%H:%M:%SZ` 恰好 20 字符。将来若加毫秒（23）或改时区写法，MySQL 严格模式会直接截断/报错。建议 `VARCHAR(32)` 或 `DATETIME(3)`，格式化留在应用层。

### P2-4 没有记录「谁改的」

表里只有 `version`/`updated_at`，无 `updated_by`。多超管环境下无法追溯站名/页脚的修改人。项目整体没有审计表（属基线问题，非本功能回归），但系统设置是最该有的一条。建议加 `updated_by BIGINT NOT NULL DEFAULT 0`，写入 `user['id']`。

### P2-5 MySQL 路径的并发语义未被测试

18 个用例全部跑在 SQLite（FastAPI 用例也是 aiosqlite），而生产用 MySQL，序列化依赖 `mall_transaction_guard` 行锁。SQLite 的 `BEGIN IMMEDIATE` 与 MySQL 的守卫行锁行为不同，建议在现有 opt-in MySQL 测试里补一条「双连接同时首存 / 同时改版」用例，与 `tests/test_mysql.py` 同风格。

### P2-6 展示类字段接受控制字符

实测 `site_name` 接受 `黑\n马`、`黑\t马`、`黑\u200b马`。这些值会进入 `<title>`、页头、页脚，虽不构成安全问题，但会产生难以排查的排版/复制异常。建议对 `site_name`/`announcement`/`footer_text` 增加「禁止控制字符与零宽字符」校验（`re.search(r'[\x00-\x1f\x7f\u200b-\u200f]', value)`）。

### P2-7 长度口径不一致（服务端码点 vs 前端 UTF-16）

实测 60 个 emoji 服务端通过（`len` 按码点），而 `admin.html` 的 `maxlength="60"` 按 UTF-16 计数，UI 最多只能输 30 个 emoji。不是 bug，但会造成「界面输不进去、API 却接受」的认知差。建议在 README/接口文档注明按 Unicode 码点计长，或前端改用 `Array.from(value).length` 校验。

## P3

- **P3-1** `admin.js:230-240 loadCurrent()` 在设置页调 `load()` 未带 `force`，有未保存修改时被 `admin_settings.js:59` 的 `isDirty()` 静默挡住：点顶部「刷新当前页面」没有任何反馈。建议改为 force 或给出「有未保存修改」提示。
- **P3-2** `admin_settings.css:1` 塞了 `.sidebar{overflow-y:auto;overscroll-behavior:contain}` 这类全局布局改动，应归 `admin.css`；`:9` 的 `.system-settings-form :disabled{cursor:wait}` 让「无权限/未加载」的字段也显示等待光标，语义不对，建议仅加载/保存期间生效。
- **P3-3** 品牌只在客户端生效：`index.html:6,8` 的 `<meta name="description">` 与 `<title>` 仍硬编码「黑马商城」，首屏、SEO、禁 JS 场景都是旧名。演示项目可接受，README 里说明一句更诚实。
- **P3-4** `admin.js:166` 的 `navigate()` 依赖运行时写入的 `titles.settings`（由 `admin_settings.js:3` 赋值）。若该脚本 404 或被 CSP 拦截，侧栏「系统设置」按钮点击后静默无反应。
- **P3-5** 无「重置为默认值」；切换分区时草稿保留但状态栏文案会过期（显示的是上次加载/保存时间）。

## 建议修复顺序

1. P1-1 文案与 README（10 分钟，对外承诺必须先对齐）
2. P1-3 显式字段元组（低风险，消除静默错位）
3. P1-2 抽出 `app/modules.py`（一次性还掉三处重复）
4. P2-1 缺表兜底 + P2-3 `updated_at` 加宽（都改一处 SQL/一行 try）
5. P2-5 MySQL 并发用例，P2-4 `updated_by`，P2-2 短 TTL 缓存
6. P3 按体验优先级清理

## 附：复现命令

```bash
cd /Users/jj/ai-project/heima-mall
.venv/bin/python -m unittest tests.test_system_settings -v
node tests/test_system_settings.js
.venv/bin/python -m unittest discover -q
```

缺表行为复现（临时库，不触碰真实数据）：

```python
from pathlib import Path; import tempfile
from app.database import Database
from app.server import MallApplication
from tests.client import Client
d = Path(tempfile.mkdtemp())/'m.db'; db = Database(d); app = MallApplication(d)
Client(app).request('GET', '/api/system/settings')          # 200，默认值
with db.connection() as c: c.execute('DROP TABLE system_settings')
Client(app).request('GET', '/api/system/settings')          # 503 + ERROR 日志
```
