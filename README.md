# 黑马商城

一个可以本地运行的 Python 异步电商项目，包含多店铺商城、店铺管理、个人中心、优惠券、售后退款、订单跟踪及公共商品评论。默认使用 **FastAPI + SQLAlchemy 2 AsyncSession + aiomysql + redis.asyncio**，接入本地 MySQL；前端保留 HTML / CSS / 原生 JavaScript。SQLite 用于独立测试，标准库 WSGI 后端用于兼容原有本地开发流程。

2026-12-01 审查的 18 项修复、回归结果与升级配置见 [修复记录](docs/PROJECT_REVIEW_FIXES_2026-12-01.md)。

参考 Saleor 的结算批处理、商品锁范围和审计快照优化，见 [设计对照与验证结果](docs/saleor-inspired-optimizations.md)。
商城与管理中心的界面改造、开源设计参考和响应式验证见 [UI 改造说明](docs/ui-redesign.md)。
各节点的目标、状态与验收记录见 [优化计划](docs/optimization-roadmap.md)。
本地发布前回归可运行 `.venv/bin/python scripts/release_check.py`；含真实 Chrome（图片裁剪、后台日志与审计、买家结算）时加 `--browser`。发布检查会屏蔽外部服务测试开关，真实服务测试通过专项命令单独运行。
在恢复库上验证商城登录、搜索、商品图片、下单和退款，运行 `.venv/bin/python scripts/isolated_recovery_drill.py --with-app`。此模式使用一次性 MySQL、MinIO、Elasticsearch 和 RabbitMQ 容器。镜像要求和其他演练模式见 [隔离演练说明](docs/resilience.md#本机可重复的真实隔离演练)。

## 立即运行

完整的一键部署、日常运行和服务器配置见 [部署与运行文档](DEPLOYMENT.md)。已安装 Python 3.12+ 和 Docker Compose v2 时，可直接运行 `python3 scripts/deploy.py`。

需要 **Python 3.12 或更高版本、MySQL 8.0.16 或更高版本**。先启动本地 MySQL，并在项目根目录配置连接：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
chmod 600 .env
```

编辑 `.env` 中的 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD`。默认连接 `127.0.0.1:3306/heima_mall`，用户为 `root`；如果本机 root 有密码，请填写实际密码。密码只保存在本机 `.env` 或环境变量中；`.env` 已被忽略，不应提交。应用自动读取 `.env`，已导出的环境变量优先。

先验证异步驱动连接并初始化表结构：

```bash
python scripts/check_mysql_async.py --initialize
```

仅检查已有数据库连接时省略 `--initialize`。如使用本机套接字，可在 `.env` 设置 `MYSQL_UNIX_SOCKET=/tmp/mysql.sock`。

启动商城：

```bash
python run.py
```

macOS 也可以在 Finder 中双击项目里的 `start.command`，它会自动进入项目目录、优先选择 `.venv` 并启动异步服务。终端显示 Uvicorn 的 `Application startup complete` 后，下面的地址才能访问。请保持启动服务的终端窗口打开；关闭窗口或按 `Ctrl+C` 会停止服务。

打开：

- 商城：<http://127.0.0.1:8000>
- 管理后台：<http://127.0.0.1:8000/admin>
- 可交互的接口文档：<http://127.0.0.1:8000/docs>
- OpenAPI：<http://127.0.0.1:8000/openapi.json>

首次启动自动创建配置的 MySQL 数据库与 InnoDB 表，导入 20 件演示商品及演示店铺。再次启动会保留用户、购物车、订单和库存。初始化账号需要建库、建表及创建触发器权限；可先用本地管理账号初始化，再设置 `MYSQL_INITIALIZE_SCHEMA=0` 并使用具备读写业务表权限的账号运行。图片、图标和字体设置均在本地，无需外部图床或 CDN。

待支付订单的支付期限为创建后 **15 分钟**。商城运行时每 5 秒检查超时订单，自动取消并恢复预留库存、释放优惠券；启动时会补处理停机期间过期的订单。支付接口在事务中再次检查期限，满 15 分钟后拒绝支付。订单窗口显示剩余支付时间，超时关闭后显示“已过期”；接口保留 `status=cancelled`，通过 `is_expired` 区分超时与手动取消，并返回 `payment_expires_at` 和 `server_time`。

继续使用 SQLite 时，安装 `requirements-dev.txt` 中的 `aiosqlite`，在 `.env` 设置 `DATABASE_BACKEND=sqlite` 和 `DATABASE_PATH=data/mall.db`。显式执行 `python run.py --backend stdlib` 可使用旧 WSGI 后端；它配合 SQLite 不需要数据库第三方依赖。原有 SQLite 文件会保留，MySQL 接入不会自动迁移或删除它。

需要迁移已有数据时，先停止商城写入，将 `MYSQL_DATABASE` 设置为一个新数据库，再执行：

```bash
python3 scripts/migrate_sqlite_to_mysql.py --source data/mall.db
```

迁移工具以只读快照读取 SQLite，按外键顺序复制账号、会话、商品、订单及扩展业务表，在一个目标事务中逐表验证行数。目标库已有任何业务数据时拒绝迁移；源文件保留。上传素材仍在 `data/uploads/`，切换数据库时也应保留它。

端口被占用时使用 `python run.py --port 8001`。按 `Ctrl+C` 停止服务。

## 开始使用后台

如果商城服务已经在运行，更新代码后需要先在启动服务的终端按 `Ctrl+C`，再运行 `./start.command`。后台、商城和所有接口使用同一个端口。

管理员有两个独立登录入口，商城页脚也提供对应链接：

- **店铺管理登录**：`/admin/login`，仅允许已启用、已绑定店铺的店铺管理员；登录成功进入 `/admin?scope=store#stores`，商品、订单和经营数据仍按绑定店铺隔离。
- **超级管理员登录**：`/admin/super-login`，仅允许已启用的终端管理员（超级管理员）；登录成功进入 `/admin?scope=super#dashboard`，可进入全部店铺及全站管理功能。

两个页面共用现有手机号、密码和一次性图形验证码认证，分别调用 `POST /api/admin/auth/store-login` 与 `POST /api/admin/auth/super-login`。后端在签发会话前校验对应角色，普通用户无法通过这些入口获得管理权限；店铺与超级管理员登录入口不能相互替代。已经登录且权限匹配时直接进入后台，权限不匹配时提示切换入口，不自动退出已有账号。未登录、会话过期或主动退出后台后返回独立登录页。成功跳转使用固定后台地址，不采纳外部 `next` 参数。原 `POST /api/admin/auth/login` 保留供兼容客户端使用。

商城顾客、店铺管理员与超级管理员分别使用独立的 HttpOnly 会话 Cookie。同一浏览器可在不同标签页同时登录三个身份，店铺与超级管理员后台切换页面、刷新或退出时只操作各自会话，商城顾客身份也不受影响。后台地址的 `scope=store` 或 `scope=super` 在导航中保留，后台请求据此携带 `X-Admin-Scope`；会话令牌不会放入浏览器本地存储。不带 `scope` 的 `/admin` 和不带范围请求头的旧接口保留原有兼容行为。

登录页不会创建或提升管理员账号，也不会迁移 SQLite 和 MySQL 之间的权限。账号必须在当前运行数据库中完成下面的终端授权；旧数据库中的管理员账号不会自动在新数据库生效。

1. 先在商城注册一个普通账号，记下该账号的手机号。
2. 由服务器管理员在项目目录、使用商城相同的环境和数据库配置，运行 `python3 manage_admin.py --phone 13800138000 --super-admin`，将示例手机号替换为已注册账号的手机号。
3. 打开 <http://127.0.0.1:8000/admin>；如果页面仍提示配置管理员，点击“重新检查”。
4. 使用该账号原有密码和图形验证码登录。命令行授权会撤销该账号的已有会话，需要重新登录。

管理员权限只通过服务器终端授予，浏览器不提供创建或提升管理员的入口。`GET /api/admin/setup` 仅返回配置状态，`can_setup` 始终为 `false`；原 `POST /api/admin/setup` 已移除，包括从本机或反向代理发起的请求。

管理员分为两类：**终端管理员**可查看和管理全部店铺；**店铺管理员**只查看和管理绑定店铺的商品、订单、客服、优惠券、退款、评论及该店顾客的消费统计。新增店铺和启用、停用商城账号仅允许终端管理员操作。主页的管理后台入口默认隐藏，登录后确认具备管理权限才显示，退出或会话失效后隐藏。

已有平台管理员自动保留为终端管理员，账号和密码不变。在服务器终端设置已注册账号的权限（设置后该账号需要重新登录）：

```bash
python3 manage_admin.py --phone 13800138000 --store-id 2
python3 manage_admin.py --phone 13800138000 --super-admin
```

为尚未分配管理员的店铺随机生成账号，每家店绑定一个独立账号，并在交互终端隐藏输入、再次确认各账号的密码（8–128 位）：

```bash
python3 manage_admin.py --generate-store-admins
```

不含密码的账号清单默认保存在 `data/private/store-admin-accounts.md`，只列出店铺、昵称与手机号；密码仅以带随机盐的 PBKDF2-SHA256 安全哈希保存在数据库，不写入清单或终端输出，也不接受命令行参数、管道或环境变量传入。请通过安全渠道单独交付操作者设置的密码。非交互终端、无法隐藏输入、确认不一致或输入取消均会停止创建账号。`data/private/` 已被 Git 忽略，目录权限为 `700`、清单文件权限为 `600`；已有账号密码、店铺绑定和已有清单均不会被覆盖。指定 `--database` 可操作其他数据库，`--output` 可选择新的清单文件；仓库内只允许写入 `data/private/`，也可选择仓库外的安全位置。权限只允许从服务器终端设置，商城注册接口不能指定管理员角色或店铺权限。

旧版本生成的账号密码文件仍须单独保护：先使用加密归档或系统密码管理器保存需要保留的凭据，再清理明文副本；仅移动到私有目录或加入 Git 忽略规则不会加密内容。旧路径、本地 `mima.txt`、对应 Vim 交换文件及 `.env.*` 均已加入忽略规则，`.env.example` 继续作为无真实凭据的配置样例维护。已有数据库账号密码不会因此重置。忽略规则不会清除 Git 历史：如旧凭据已提交或共享，应通过账号设置修改相关账号密码，并单独处理历史记录。

本机数据库连接检查记录、原始覆盖率数据及含本机路径的调试报告仅在本地保存，相关输出路径已加入忽略规则；已有本机副本可存放在 `data/private/repository-artifacts/`。需要共享测试结论时，应另行整理不含凭据、连接信息和个人路径的报告。

全平台优惠券由终端管理员管理；店铺管理员创建的优惠券自动归属本店，并且只能用于本店订单。

后台提供：

- **经营概览**：真实订单的支付总额、订单数、用户数、在售商品数、近 7 天下单趋势、待发货和库存提醒。日期按北京时间统计。
- **店铺管理**：终端管理员可新增和管理所有店铺；店铺管理员只管理本店名称、介绍、客服电话、基础运费、包邮门槛及营业状态，查看本店商品、订单、净实付金额和客服会话。
- **商品管理**：新增、编辑、选择所属店铺、分类、售价与划线价、可售库存、商品详情、标签、背景色、上下架和搜索分页。商品、订单与客服会话均可按店铺筛选。
- **商品图片**：选择本地素材，或上传最大 2 MB 的静态 PNG、JPEG、WebP 图片。相册含主图最多 9 张，另支持 20 张详情图，可批量上传、排序、设置主图和填写图片说明；单张上传失败时保留本批已成功的图片。商城详情页支持缩略图选择、左右切图、触屏滑动及原图放大。发布前验证并解码图片，限制每边最多10000像素、总计最多1600万像素；截断文件与伪造文件头被拒绝。未安装 Pillow 的旧后端只支持经校验的非交错PNG。上传图片存放在数据库所在目录的 `uploads/` 中。
- **订单管理**：搜索、状态筛选、订单详情、关闭未支付订单、填写物流公司和单号后发货。
- **店铺客服**：按店铺查看顾客会话、未读消息和历史记录并人工回复；同一用户在不同店铺有独立会话，消息每 5 秒同步。
- **优惠券管理**：创建满减券或折扣券，设置门槛、有效期、领取上限和启用状态。已领取券的优惠规则固定，可新建不同规则的券。
- **退款审核**：批准或拒绝整单演示退款。未发货订单自动恢复库存；已发货订单仅在确认退货已收到并可销售后勾选恢复库存。
- **评论与评价**：查看公共评论或购买评价，隐藏或恢复显示内容。
- **用户管理**：查看账号、订单数和已支付金额；启用、停用普通用户。停用会立即撤销该用户的登录会话，管理员账号受保护。
- **个人与系统设置**：商城页头“个人设置”对所有访客开放，提供外观、通知、地区格式和操作偏好；全站品牌与默认配置的后台编辑、保存仅限终端管理员。

商品详情接口返回有序 `images`，每项包含 `image`、`alt` 和 `kind`（`gallery` 或 `detail`），列表接口仍仅返回主图。后台创建或更新商品可提交同名字段；更新时省略或传 `null` 保留已有相册，传空数组仅保留主图。相册与商品在同一事务保存，并受商品版本冲突校验保护。店铺管理员的上传图片只能用于本店，历史未登记图片继续兼容。

上传图片的 `/media/<key>?size=thumb` 和 `?size=detail` 分别生成最长边 320、1280 像素的 WebP，默认 URL 或 `?size=original` 返回原图。派生图片生成或缓存失败时返回可读原图。离线核对全部演示商品主图运行 `.venv/bin/python scripts/check_product_images.py`，此检查已加入发布检查；未引用上传的预览与清理见 [商品上传图片清理](docs/resilience.md#商品上传图片清理)。

后台与商城直接读写同一数据库。商品保存后，商城接口立即返回新信息；下架商品会从商城隐藏，且无法继续加入购物车或下单。不同标签页之间会通知刷新，页面切回前台或每 30 秒也会同步数据。

在订单详情中可更新“打包中”，填写物流公司和单号后进入“已发货”，再手动更新为“运输中”或“已到货”。用户的“我的订单”显示进度条与时间线，并可确认收货。物流由店铺更新，不自动模拟快递轨迹。支付状态仍为 `pending` / `paid` / `cancelled`，发货进度使用 `fulfillment_status` 的 `unfulfilled` / `shipped` / `completed` 表示。

后台与商城共用 Cookie 登录会话。在任一页面退出或切换账号，其他标签页会同步登录状态；需要同时体验管理员与客户时，可用不同浏览器或隐私窗口登录。

商品和库存采用版本检查：如果打开编辑窗口后发生了下单、取消订单或其他管理员修改，旧版本保存会被拒绝。重新打开编辑窗口可获得最新库存，避免覆盖真实库存变化。已有数据库会自动增补管理所需字段，保留账号、购物车、订单、库存和原有登录会话。

## 系统设置

商城页面右上方的“个人设置”对未登录访客、普通用户和管理员均可见；管理中心也有相同入口。原先重复的“页面设置”页头按钮已移除。个人偏好按账号保存在当前浏览器，访客单独保存，前后台共用，不跨浏览器或设备同步，也不修改全站默认值。账号设置（昵称、密码）仍从个人账号菜单进入，全站品牌与默认配置从终端管理员后台“系统设置”修改。

点击“保存个人偏好”后生效；“恢复默认偏好”移除当前账号在此浏览器的个人覆盖，语言和每页数量之后跟随全站配置，其他偏好采用产品默认值。浏览器存储不可用时仍可在本次页面应用，并明确提示刷新后可能丢失。同账号同步保留未保存草稿，换账号重置为新身份偏好。

- **外观与显示**：中文/部分英文、小/标准/大字号（同步缩放界面）、浅色/深色/跟随系统、舒适/紧凑布局，首页精选展示、服务说明和生活灵感模块显隐。商品详情中的评论草稿在刷新显示偏好时保留。
- **通知与提醒**：页头“通知”进入通知中心，可单项或批量标为已读。站内弹出提示、浏览器桌面通知、订单/库存/安全事件提示分别控制；按所选时区计算免打扰，支持跨午夜，起止相同表示不限制，未读新来源登录安全提醒不受免打扰限制。浏览器通知只在页面打开且用户点击授权后可用，关闭站内提示仍可查看通知中心。短信、邮件、关闭页面后的后台推送尚未实现，表单明确禁用，不会伪装发送成功。
- **地区与格式**：支持有效 IANA 时区、年/月/日顺序、中文/英文/德文数字格式，作用于已接入的商品金额和业务日期。后台今日订单与近七天趋势按所选时区的每日 UTC 边界重新统计，支持夏令时的 23/25 小时日。kg/lb 可切换，明确标注重量参数中的 kg/g/lb 会实际换算，并提供转换预览；不猜测无重量字段的商品。当前结算仅支持人民币分，USD 只保存参考货币意愿，因未接入参考汇率服务，实际标价仍为 CNY 并显示说明，不改变符号冒充换汇。
- **操作偏好**：默认进入首页/商品/订单/购物车，后台将前三项映射至对应管理页面，购物车偏好只在商城生效；深链优先。可启用 `/` 搜索、`H` 首页、`P` 商品、`O` 订单、`C` 购物车、`N` 通知、`,` 个人设置，输入框、组合输入、修饰键或打开对话框时不截获导航。支持默认加购数量（1–99，受库存限制）、购物车勾选后批量移除及是否二次确认、每页 12/24/36/48 条；页量变化回到第一页并保留当前筛选。批量移除部分失败时保留失败项并反馈真实成功/失败数量。

通知接口为登录后的 `GET /api/notifications?stock_threshold=10&order_min_total=0` 与 `POST /api/notifications/read`（`{"ids":["事件编号"]}`，1–100 项）。库存阈值为 0–1000000 件，订单最低金额为 0–100000000 人民币分（10000 分为 100 元），阈值影响列表。返回最多 100 条当前订单状态、低库存状态与近期成功登录事件摘要，兼顾各类型并优先重要安全事件；不是完整历史消息归档。普通用户只看到本人订单和安全事件，店铺管理员的经营通知限制本店，终端管理员可看全站经营通知；安全事件始终仅本人。已读状态保存在数据库，以查看者和事件编号隔离；旧状态标读不影响新状态通知。

成功密码、短信或微信登录会记录来源摘要；首次与已知来源为普通登录提醒，已有近期记录后出现不同设备/网络来源为重要提醒。失败登录与令牌续期不生成成功事件，不把新来源判定宣称为账号已遭入侵。来源仅保存用户、IP/浏览器信息的 SHA-256 摘要，不保存原始 IP、User-Agent 或令牌，成功登录时清理超过 90 天的该用户记录。新增 `login_events`、`notification_reads` 表随数据库初始化创建，SQLite→MySQL 迁移保留两表；旧备份缺表时按空表处理。自动建表关闭的部署应先升级表结构再重启服务。

使用终端管理员账号登录后台，打开左侧“系统设置”。支持修改商城名称（最多 60 个 Unicode 码点）、首页公告（最多 120 个码点）、每页商品数量（12、24、36、48 件，默认 24 件）、页脚说明（最多 200 个码点）和界面语言（简体中文 `zh-CN`、英语 `en-US`，默认简体中文）。前后端均按 Unicode 码点计长，例如单个 😀 计 1；展示文字不接受换行、制表符等控制字符及零宽、双向控制符等不可见格式字符（Unicode Cc/Cf，包括组合 emoji 中的零宽连接符）。公告、页脚说明可留空以隐藏对应文字。商品数量同时作用于首页、搜索结果与店内商品列表，不改变店铺筛选下拉框或后台店铺管理的分页；API 显式传入的分页参数仍按原合同生效。

全站配置保存在当前数据库的单例表中，重启后保留；首次读取返回默认值，不产生配置记录。默认名称为“黑马商城”，默认公告为“给日常多一点灵感”，默认页脚为“学习演示项目 · 商品与支付仅用于演示”，默认语言为 `zh-CN`。前台在首次打开、切回标签页、收到后台更新通知以及每 30 秒同步时读取公开设置；读取失败时保留上次配置或使用默认值。同步全站配置不会覆盖已保存的个人语言、每页数量偏好。

语言设置作用于商城公共页面已接入的导航、搜索入口、首页介绍及部分表单文案，并更新页面的 `lang` 属性。英文支持仍有范围限制，商品卡片、购物车、订单与详情页的动态文案尚未全部翻译；后台界面保持中文，商品和店铺内容、自定义商城名称、公告及页脚按原文展示。后台的全站语言设置随其他全站设置一起保存、同步和恢复默认值；旧客户端省略 `language` 时按 `zh-CN` 保存。

后台保存采用版本校验，其他管理员已修改时返回 409 并保留当前输入。点击“重新加载设置”会替换尚未保存的草稿；“恢复默认值”只填入默认内容，仍需点击保存才会生效。后台自动同步不会覆盖未保存的输入，顶部刷新遇到草稿时会提示先保存或重新加载。数据库内部记录最后修改人的用户编号，不通过公开接口返回。公开接口仅返回上述展示设置、版本和更新时间，不提供数据库、认证密钥或服务连接配置。

公开读取使用按数据库隔离的 5 秒进程内缓存，保存提交后清除当前进程缓存，其他进程最多 5 秒收敛。缺少设置表的旧部署暂时返回默认值，管理端会明确提示初始化表结构，其他数据库异常仍正常报错。商城品牌文字和浏览器标题在客户端读取配置后更新；静态 HTML 的初始标题和 description 仍为默认品牌，不提供搜索引擎服务端渲染，禁用 JavaScript 时不会应用自定义品牌。

接口为公开的 `GET /api/system/settings` 和仅终端管理员可用的 `GET/PUT /api/admin/system/settings`。更新已有部署时，先初始化新增表结构，再重启商城进程；启用自动建表的开发环境重启会自动建表，使用 `MYSQL_INITIALIZE_SCHEMA=0` 的部署需先由具备建表权限的账号运行 `MYSQL_INITIALIZE_SCHEMA=1 python scripts/check_mysql_async.py --initialize`，之后继续以原有最小权限账号运行。SQLite 与 MySQL 均支持，跨库迁移脚本也会保留已保存的设置。

验证真实 MySQL 下的双连接首次保存、改版冲突及旧表升级：

```bash
MYSQL_SETTINGS_TESTS=1 .venv/bin/python -m pytest -q tests/test_mysql.py::MySQLSystemSettingsIntegrationTests
```

该测试默认跳过，显式启用后使用随机 `heima_settings_test_` 专库，只清理本次创建的专库，不初始化或修改实际商城数据库；需要所配置 MySQL 账号具备创建及删除临时数据库的权限。旧设置行升级后修改人默认为 0（历史未知），下一次成功保存记录实际管理员编号，原设置、版本与时间保持。

## 店铺、搜索与结算

每件商品属于一家店铺。点击商品图片或名称进入独立商品详情页（如 `/products/1`），显示图片、名称、价格、库存、销量、商品介绍、公共评论及购买评价。详情页显示所属店铺和配送规则，点击“进入店铺”前往店铺页（如 `/stores/2`），查看店铺介绍及该店在售商品，也可联系本店客服。商品页与店铺页支持直接打开链接、刷新和浏览器返回；商品下架或店铺暂停营业时显示提示。

点击搜索框，显示当前账号最近浏览的商品、相关品类的热门商品及热门店铺。未登录用户看到公开热门推荐，其他账号的浏览记录不会出现在推荐中。输入商品名或店铺名均可搜索；搜索店铺名时显示店铺卡片及店内商品，点击“进入店铺”浏览该店铺。推荐基于浏览记录、商品品类与销量排序。

搜索框还显示最近搜索的关键词，点击记录可再次搜索，也可一键清空。仅记录实际提交的非空搜索，重复关键词移到最前，最多保留10条。记录保存在当前浏览器，刷新后保留；不同账号与未登录访客分别保存。

购物车按店铺分组，点击“结算本店”只创建该店铺的订单，保留其他店铺的购物车商品。每家店独立计算运费、包邮和优惠门槛。一次结算对应一张店铺订单，每单最多用一张全平台优惠券。

后台“店铺管理”可配置基础运费与包邮门槛，门槛为0表示始终包邮；默认满199元包邮，不足收取10元运费。暂停营业后，本店商品不在商城展示，无法新增购物车、下单或支付待付款订单。已支付订单仍可发货和处理售后，既有客服会话仍可查看工作人员的历史及后续回复。

已有数据库会自动增补店铺归属。未分配的商品按品类归入演示店铺，之后的后台调整会保留。历史订单的店铺名称及运费保留快照，不随商品移店或店铺改名而变化；旧客服消息归入“黑马自营店”，聊天消息编号与已读位置保留。

## 个人中心、优惠券与商品讨论

登录后点击右上角昵称，进入个人中心：

- **店铺客服**：选择店铺发送商品或订单问题，工作人员从对应会话回复。未读提醒可在账号设置中关闭；查看消息后才更新已读状态。
- **地址管理**：新增、编辑、删除地址并设置默认地址；结算可选择保存的地址，也可手动填写并保存。订单保留下单时的地址快照。
- **账号设置**：修改昵称、客服提醒和密码。修改密码保留当前登录，撤销其他设备会话。
- **我的优惠券**：领取和查看优惠券。导航“领券中心”进入同一页面；默认提供满99减10、满199享9折（最多减50元）两种演示券。
- **浏览历史**：显示当前账号看过的商品详情，最近查看的排在前面，可清空记录。

导航“折扣专区”显示划线价高于售价的在售商品。结算可以使用一张已领取、未使用且在有效期内的优惠券。使用门槛及包邮按本店优惠前商品金额计算，优惠只抵扣商品金额。未支付订单取消或整单退款批准后，优惠券恢复可用；已过期的券仍不能使用。

每件商品的详情页包含两个独立区域：**公共评论区**允许登录用户讨论，访客也可浏览；**购买评价**要求当前账号购买并支付过该商品，支持1–5分评分及修改自己的评价。退款中的购买不能作为评价凭据。公开内容只显示昵称、时间、正文及评分，不公开手机号或订单资料。后台隐藏的评价在作者修改后仍保持隐藏。

“我的订单”中，已支付订单可申请整单演示退款并查看审核说明；被拒绝后可重新申请。退款处理中暂停发货、物流更新及确认收货。审核通过后，从后台收入和用户消费金额中扣除订单实付，减少商品销量；重复审核不会重复更新库存或金额。支付和退款均不涉及真实资金。

## 异步架构

所有 API 端点与数据库业务函数使用 `async def`。FastAPI 的数据库请求使用 SQLAlchemy 异步连接池和 `AsyncSession`；两个 HTTP 后端的购物车、下单、支付、取消及收货统一调用 `Commerce`，通过同一异步连接契约执行参数化 SQL 与显式行锁。标准库后端使用同步驱动适配该契约，避免维护另一份订单规则。密码哈希和图片文件操作放在线程中执行，避免阻塞事件循环。

已有虚拟环境时，安装依赖并启动：

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
python run.py --backend fastapi
```

开发时也可以执行：

```bash
python -m uvicorn app.main:create_app --factory --reload --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

`python run.py` 和 `--backend auto` 都选择异步 FastAPI；依赖缺失会明确报错。旧后端必须显式选择 `--backend stdlib`，它在独立WSGI线程中运行同步数据库兼容适配器，不属于ASGI异步性能路径。

启动依赖检查集中在 `app/dependencies.py`：仅检查所选 HTTP/数据库后端和已配置功能。SQLite 异步服务需要 `aiosqlite`，MySQL 异步服务需要 `PyMySQL[rsa]` 和 `aiomysql`；Redis、Elasticsearch、RabbitMQ、MongoDB、MinIO 在对应功能未配置时不阻止启动。`requirements.txt` 提供全部运行依赖；包安装也可按 `pyproject.toml` 的 `sqlite`、`cache`、`search`、`mongodb`、`storage` 扩展选装。`app.main` 导入仅声明工厂和延迟 ASGI 兼容入口，不读取 `.env`、创建连接池或图片搜索执行器；`run.py` 使用工厂启动。

默认每进程最多32条数据库连接、不启用溢出连接；API最多128个请求进入处理，排队超过3秒返回503和 `Retry-After: 1`。数据库操作与整个业务事务默认最多10秒，超时返回503，取消请求或失败的事务回滚。ASGI入口限制正文大小（普通请求16KB、图片上传JSON 3MB）、最多20个查询字段，并在框架自动转换类型前校验原始JSON。数据库错误不会向客户端暴露SQL或连接密码。

当前仅支持单工作进程 `--workers 1`，启动脚本对其他值统一报错。密码登录、图形验证码、短信/微信 challenge、图片处理并发和 API 准入仍依赖进程内状态，即使未启用短信/微信也不能通过增加 worker 扩容；图片分钟配额使用 Redis 不会消除此限制。生产环境完成数据库初始化后可设置 `MYSQL_INITIALIZE_SCHEMA=0`，连接池上限仍需按 MySQL 容量调整。

登录窗口 Phase 1 MVP 增加手机号验证码、微信网站扫码登录、JWT 双令牌及 users/credentials/sessions 三表身份与会话管理，旧密码登录继续兼容。详见 [登录 MVP 配置与验收](docs/LOGIN_MVP.md)。外部短信/微信未配置时相应入口明确禁用，不会模拟发送成功。

短信登录只复用已有可信手机凭证；未绑定短信身份的旧密码账号返回 409 并引导密码登录或客服核实，不按手机号自动合并账号、资料和资产。历史版本若已发生自动合并，需另行核实相关账号，本补丁不会追溯重分配真实数据。

## 功能

- 商品：首页精选、分类、搜索、价格排序、人气排序、新品排序、分页、商品详情。
- 用户：地址管理、昵称与密码设置、店铺客服、浏览历史；手机号注册、密码登录、退出登录、会话保持；注册后自动登录。登录（含后台登录）需填写本地生成的图形验证码，防止脚本批量尝试密码。没有预置账号，请使用测试信息注册，密码至少 8 位。
- 购物车：按账号保存、增减数量、删除商品、计算总额和运费。
- 结算：选择店铺和地址，选择优惠券，创建订单后移除本店购物车商品。
- 订单：列表、详情、演示支付、取消未支付订单、退款申请、配送阶段时间线、物流信息和确认收货；不同账号只能访问自己的订单。
- 管理后台：经营统计、商品和图片管理、订单发货、用户启用停用，以及独立的管理员权限校验。
- 库存：下单扣减库存，取消订单恢复库存。异步核心交易使用InnoDB事务、买家与订单行锁、按商品编号获取的商品锁；前后台取消、退款和发货也协调订单锁。SQLite使用 `BEGIN IMMEDIATE` 写事务。保留模块仍有共享事务守卫，商品与店铺写入还会更新共享目录版本行；这些瓶颈仍需真实MySQL压测评估，异步改造本身不能证明万人容量。
- 幂等：下单传入 `idempotency_key`，同一请求重试返回原订单；新订单会保存请求指纹，同一键换地址、优惠券或店铺返回409。历史订单无指纹时保留兼容行为。每一笔新订单使用新的键；支付和取消也支持重复请求。
- 结算时，商城页面将购物车所选店铺的 `groups[].cart_revision` 随 `store_id` 一起提交给 `POST /api/orders`。创建前若商品、数量、单价或运费变化，服务端返回 409，买家需重新打开购物车核对。该字段可选，省略时按当前购物车结算。已创建订单的幂等重试仍返回原订单。

所有金额在数据库和 API 中使用**整数分**，页面展示为人民币元。每家店默认商品满 **199 元包邮**，不足时收取 **10 元运费**，可在店铺管理调整。订单保存商品名称、图片和价格快照，商品信息更新不会改变已有订单。

## 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/stores?q=店铺名` | 搜索营业中的店铺 |
| GET | `/api/stores/{store_id}` | 店铺详情 |
| GET | `/api/search/suggestions` | 最近浏览、兴趣品类热门商品与店铺推荐 |
| GET / POST | `/api/admin/stores` | 管理店铺列表 / 新增店铺 |
| GET / PUT | `/api/admin/stores/{store_id}` | 管理详情 / 编辑店铺 |
| PATCH | `/api/admin/stores/{store_id}/status` | 暂停 / 恢复营业 |
| GET / POST | `/api/addresses` | 地址列表 / 新增 |
| PUT / DELETE | `/api/addresses/{address_id}` | 编辑 / 删除本人地址 |
| GET / PUT | `/api/settings` | 获取 / 修改设置 |
| POST | `/api/settings/password` | 修改密码 |
| GET | `/api/coupons` | 优惠券与领取状态 |
| POST | `/api/coupons/{coupon_id}/claim` | 领取优惠券 |
| GET / POST / DELETE | `/api/history` | 查看 / 记录 / 清空浏览历史 |
| GET / POST | `/api/products/{product_id}/comments` | 公共评论列表 / 发布 |
| GET / PUT | `/api/products/{product_id}/reviews` | 购买评价列表 / 保存自己的评价 |
| POST | `/api/orders/{order_id}/refund` | 申请整单演示退款 |
| GET | `/api/support/conversations` | 本人咨询过的店铺及未读总数 |
| GET / POST | `/api/support/messages` | 本人指定店铺会话 / 发送消息 |
| POST | `/api/support/read` | 标记已展示消息为已读 |
| GET / POST | `/api/admin/coupons` | 优惠券管理 / 新增 |
| PUT | `/api/admin/coupons/{coupon_id}` | 编辑优惠券 |
| GET | `/api/admin/refunds` | 退款审核列表 |
| POST | `/api/admin/refunds/{refund_id}/decision` | 批准 / 拒绝退款 |
| POST | `/api/admin/orders/{order_id}/tracking` | 更新配送阶段 |
| GET | `/api/admin/discussions?kind=comments` | 管理公共评论，kind=reviews 查看购买评价 |
| PATCH | `/api/admin/discussions/{comment_id}?kind=comments` | 隐藏 / 恢复内容 |
| GET | `/api/admin/support` | 客服会话列表 |
| GET / POST | `/api/admin/support/{conversation_id}/messages` | 查看 / 回复会话 |
| POST | `/api/admin/support/{conversation_id}/read` | 客服标记已读 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/categories` | 分类列表 |
| GET | `/api/products` | 商品搜索、分类、排序和分页 |
| GET | `/api/products/{product_id}` | 商品详情 |
| POST | `/api/auth/register` | 注册并登录 |
| GET | `/api/auth/captcha` | 获取登录图形验证码（5 分钟有效） |
| POST | `/api/auth/login` | 登录（需 captcha_id 与 captcha_code） |
| GET | `/api/auth/me` | 当前用户 |
| POST | `/api/auth/logout` | 退出登录 |
| GET / POST | `/api/cart` | 查看购物车 / 添加商品 |
| PATCH / DELETE | `/api/cart/{product_id}` | 更新数量 / 移除商品 |
| GET / POST | `/api/orders` | 订单列表 / 创建订单 |
| GET | `/api/orders/{order_id}` | 订单详情 |
| POST | `/api/orders/{order_id}/pay` | 演示支付 |
| POST | `/api/orders/{order_id}/cancel` | 取消未支付订单 |
| POST | `/api/orders/{order_id}/receive` | 确认收货 |
| GET | `/api/admin/setup` | 只读管理员配置状态（权限须通过服务器终端授予） |
| POST | `/api/admin/auth/login` | 管理员登录 |
| GET | `/api/admin/auth/me` | 当前管理员 |
| GET | `/api/admin/dashboard` | 经营概览 |
| GET | `/api/admin/options` | 商品分类及图片素材 |
| GET / POST | `/api/admin/products` | 管理商品列表 / 新增商品 |
| GET / PUT | `/api/admin/products/{product_id}` | 详情 / 编辑商品与库存 |
| PATCH | `/api/admin/products/{product_id}/status` | 商品上下架 |
| POST | `/api/admin/images` | 上传商品图片 |
| GET | `/api/admin/orders` | 管理订单列表 |
| GET | `/api/admin/orders/{order_id}` | 管理订单详情 |
| POST | `/api/admin/orders/{order_id}/ship` | 发货并填写物流 |
| POST | `/api/admin/orders/{order_id}/cancel` | 关闭未支付订单 |
| GET | `/api/admin/users` | 用户列表及消费统计 |
| PATCH | `/api/admin/users/{user_id}/status` | 启用或停用普通用户 |

创建订单传入 `store_id` 选择店铺；仅有一家店铺的购物车可省略，多店购物车省略会返回409。商品搜索的 `q` 同时匹配商品名和店铺名，`store_id` 可限定店铺。客服消息 GET 使用 `store_id` 查询参数，发送消息及已读 POST 在正文传入同一 `store_id`。旧接口请求不传店铺时，兼容指向黑马自营店（编号1）。店铺列表、商品与订单管理支持分页，店铺管理还可按名称和营业状态筛选。

写请求必须携带 `X-Requested-With: HeimaMall` 标头。浏览器提交的 Origin 必须与服务端同源。登录后通过 HttpOnly Cookie 认证，不需要在前端存储 Token。

登录和后台登录必须先调用 `GET /api/auth/captcha`，返回 `captcha_id` 和 Base64 PNG 图片；登录正文携带 `captcha_id` 与图片中的 4 位 `captcha_code`（不区分大小写）。验证码 5 分钟有效、一次性使用，校验失败即作废，需重新获取。验证码由标准库本地生成，不依赖外部服务；获取接口按 IP 每分钟限 30 次。图像对字符分别施加随机旋转、缩放、剪切和波浪变形，使用统一墨色、不规则间距及分层曲线和背景噪点增加自动分割与识别难度；保留点击换图。视觉干扰不能保证阻止所有自动识别，仍需配合现有登录限流。

`/docs` 使用本地脚本，可直接选择接口、填写参数、发送请求并查看 JSON 响应。该页面会操作当前数据库，登录与商城共用 Cookie。

## 项目结构

```text
heima-mall/
├── run.py                   # 启动入口
├── app/
│   ├── main.py              # 异步FastAPI入口、准入与生命周期
│   ├── async_database.py    # AsyncSession、aiomysql连接池与事务
│   ├── models.py            # 类型化SQLAlchemy ORM实体
│   ├── commerce.py          # 异步核心交易与行锁
│   ├── async_cache.py       # redis.asyncio公共目录热点缓存
│   ├── async_contract.py    # 异步事务契约、旧WSGI兼容适配
│   ├── request_guard.py     # 有界ASGI正文和原始JSON校验
│   ├── image_validation.py  # 上传图片解码校验
│   ├── server.py            # 兼容旧流程的WSGI HTTP入口
│   ├── logic.py             # 商品、用户、购物车和订单业务
│   ├── admin.py             # 管理员权限、商品、订单和用户管理
│   ├── shops.py             # 店铺管理、商品归属与搜索推荐
│   ├── features.py          # 地址、优惠、售后、讨论、历史及客服业务
│   ├── database.py          # 数据库选择、SQLite表结构与共用事务
│   ├── mysql.py             # 本地MySQL连接与SQL适配
│   ├── mysql_schema.sql     # MySQL/InnoDB表结构
│   ├── cache.py             # Redis公共目录热点缓存
│   ├── search.py            # ES检索路由、wildcard查询与故障降级
│   ├── search_sync.py       # outbox→RabbitMQ→ES同步、对账与别名重建
│   ├── config.py            # 本机.env配置加载
│   ├── schemas.py           # 两个后端共用的请求校验
│   ├── security.py          # 密码哈希与会话
│   ├── media.py             # 上传图片的公开访问
│   ├── routes.py            # 路由及 OpenAPI 文档
│   ├── seed.py              # 演示商品
│   ├── templates/           # 商城、后台与接口文档页面
│   └── static/              # CSS、JavaScript、本地 SVG 图片
├── scripts/generate_assets.py
├── tests/                   # HTTP 接口与并发库存测试
├── scripts/check_mysql_async.py    # 检查/初始化本地MySQL异步连接
├── scripts/stress_purchase_async.py # 独立ASGI并发下单压测
├── scripts/stress_search.py   # 商品目录搜索压测（唯一命中/同类关键词/深翻页，可选ES）
├── scripts/reindex_search.py  # 手动全量重建ES搜索索引
├── requirements.txt         # 异步服务依赖
└── requirements-dev.txt     # ASGI/SQLite及其他测试依赖
```

## 验证

安装开发依赖后运行核心接口测试：

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -v
```

测试会使用临时数据库，通过真实 WSGI 请求入口调用接口，不监听网络端口、不修改商城数据库。覆盖注册登录、会话过期、参数校验、购物车、运费、订单快照、支付、取消、跨账号访问、并发抢最后一件商品以及重复提交，并覆盖登录验证码的缺失、错误、一次性使用、过期与获取限流。

后台测试还覆盖 HTTP 管理员初始化入口关闭、命令行授权与旧会话撤销、管理员权限隔离、商品更新同步到商城和购物车、下架拦截、图片上传、发货和确认收货、账号停用与会话撤销、并发库存与管理员编辑冲突，以及旧数据库兼容升级。

店铺测试覆盖店铺管理权限和版本冲突、商品归属、单店结算与运费、暂停营业拦截、订单快照、各店客服隔离、旧会话迁移、店铺名称搜索与推荐数据隔离。

页面测试覆盖商品和店铺链接的直接访问、刷新及详情数据关联。有 Node.js 时，还会执行真实前端脚本的模拟 DOM 测试，检查商品点击、进店筛选、搜索、浏览器返回、异步响应顺序及加载失败提示；未安装 Node.js 时会明确跳过这一项。

全部 JavaScript 用例使用统一入口，注册表会检查遗漏或已删除的脚本：

```bash
python scripts/test_javascript.py --list
python scripts/test_javascript.py
python scripts/test_javascript.py --browser
```

默认运行 11 个 Node/VM 测试文件，含两个使用模拟 DOM 的登录脚本。加 `--browser` 后，Python 驱动会准备临时数据库和本机 HTTP 服务，再运行两个真实 Chrome/Chromium 测试文件。图片裁剪覆盖桌面和移动视口。后台日志与审计测试完成后，同一隔离环境还会验证买家注册、加购、购物车修改后拦截旧结算请求、重新确认下单和退出清理。

完整模式需要 Node.js 22+、`requirements-dev.txt` 及 Chrome/Chromium；缺少依赖会直接失败。可用 `CHROME_BIN` 指定浏览器路径。需要独立安装 Chromium 时执行 `python -m pip install -r requirements-browser.txt` 和 `python -m playwright install --with-deps chromium`，再把 `CHROME_BIN` 设置为 `python -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()'` 的输出。Playwright 仅负责安装浏览器，现有用例直接使用 CDP。

GitHub Actions 的 `.github/workflows/tests.yml` 分别执行完整 Python 回归和上述 `--browser` 入口，自动安装 Node、Python 依赖及 Chromium。浏览器只在隔离 CI 中设置 `CHROME_NO_SANDBOX=1`；本机默认保留 Chrome 沙箱。测试失败会使对应 CI 任务失败，真实浏览器用例不会在 CI 静默跳过。

扩展功能测试还覆盖默认地址与权限、密码修改后的会话撤销、优惠券领取并发与整数分抵扣、退款幂等和库存/收入变化、物流阶段约束、浏览历史隔离、购买评价验证、公共评论管理，以及客服消息分页与已读竞态。

异步控制测试会验证事件循环、热key回源合并、锁释放、取消回滚、流式正文上限和原始数值类型。同一命令还会运行真实FastAPI/AsyncSession测试（独立SQLite），覆盖最后一件库存竞争、前后台支付/取消竞争、事务超时/取消回滚、幂等指纹、地址优惠券及异步路由。完整回归需要 `requirements-dev.txt`；部分可选集成测试另有启用条件。

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -v
```

测试使用显式临时 SQLite 数据库，覆盖业务回归、缓存击穿保护、缓存版本一致性、Redis 故障降级、MySQL SQL 方言与结果类型以及迁移工具。缓存单元测试使用可控的内存后端；它们不等同于真实 Redis 集成测试。当前环境无法下载依赖或访问本地数据库套接字，真实 MySQL、Redis、FastAPI 和浏览器验证需要在允许连接服务的环境中执行。

本地 MySQL 和 Redis 可用后，执行真实服务集成测试。MySQL 测试创建独立的 `heima_test_*` 数据库并在结束后删除；Redis 测试只清理自己的随机命名空间，不执行 `FLUSHDB`：

```bash
MYSQL_TESTS=1 python3 -m unittest tests.test_services.MySQLIntegrationTests -v
MYSQL_ASYNC_TESTS=1 python -m unittest tests.test_async.MySQLAsyncORMTests -v
REDIS_TEST_URL=redis://127.0.0.1:6379/0 python3 -m unittest tests.test_services.RedisIntegrationTests -v
SEARCH_INTEGRATION_TESTS=1 .venv/bin/python -m unittest tests.test_search_integration -v
```

ES 搜索集成测试需要本机 Elasticsearch 与 RabbitMQ 在线，使用独立临时 SQLite 与按路径哈希隔离的索引/队列，结束后清理自己的别名与队列，不触碰商城数据；覆盖异常消息隔离和后续同步、增量增改删同步到 ES、对账修复漂移、别名切换重建，以及两个后端经真实 HTTP 入口搜索命中 ES 文档。搜索路由与 outbox 同步链路的单元测试（`tests/test_search.py`）全部使用可控 stub，无需真实 ES/RabbitMQ，包含在上面的 `unittest discover` 中。

仅显式设置 `SEARCH_INTEGRATION_TESTS=1` 时加载搜索集成配置：已导出的 `ELASTICSEARCH_URL` / `RABBITMQ_URL` 优先，其次读取项目 `.env`，未配置时使用本机默认地址；显式空值会报配置错误。配置只在该集成测试中启用，普通回归仍隔离外部服务。

企业级补充验收及万人到达压测：

```bash
python3 scripts/enterprise_quality.py
python3 scripts/stress_purchase_wave.py --users 10000 --workers 256 --stocks 10000 100 1
```

上面的旧压测使用临时 SQLite 和 WSGI 请求入口，万人指统一提交的虚拟买家，实际处理并发受工作线程限制。历史结果见 `reports/stress-purchase-10000.md`，它是接入MySQL、Redis及异步架构之前的测量，不能作为新后端的容量证明。

异步ASGI压测使用HTTPX `ASGITransport` 和真实AsyncSession，不监听网络端口。测试预置独立买家、会话和购物车，再统一释放10000个虚拟买家；实际并发由客户端、应用准入和数据库连接池共同限制。报告包含排队/处理/总延迟、成功订单吞吐、HTTP失败、库存/销量守恒及数据库一致性；它不包含真实TCP连接、代理和网络延迟。

```bash
python scripts/stress_purchase_async.py --users 10000 --concurrency 256 --stocks 10000 100 1
python scripts/stress_purchase_async.py --backend mysql --users 10000 --concurrency 256 --stocks 10000 100 1 --redis-url redis://127.0.0.1:6379/0 --hot-read --output reports/async-mysql-redis-wave.json
```

SQLite场景仅使用临时文件；MySQL场景强制创建随机 `heima_test_async_*` 库并在结束后删除，需要测试账号有建库、触发器和删除测试库权限。Redis使用测试数据库自己的命名空间，不清空现有Redis数据。`--concurrency 10000` 可提交万人同时请求波，但仍受服务端准入限制。依赖不足时脚本会退出并说明未执行，不产生性能结论。最新改造与验证情况见 `reports/async-migration-report.md`。

搜索压测在独立临时 SQLite 中按 `--products` 铺商品（默认 1 万件，含 1 件唯一目标商品与 1200 件含同一关键词的同类商品；`--products 1000000 --only unique` 可复现百万级唯一商品搜索），对比唯一商品搜索、同类关键词搜索、深翻页与无关键词浏览在并发 1/16/64 下的吞吐与延迟分位；`--backend stdlib` 走 WSGI 多线程，`--backend fastapi` 走 ASGI 异步并发（需 requirements-dev 依赖）。默认关闭 Redis 目录缓存，测得搜索引擎本身的速度。设置 `ELASTICSEARCH_URL` 与 `RABBITMQ_URL` 后压测改走 ES：脚本先铺数据再重建索引（FastAPI 由生命周期内的同步任务独占重建并轮询就绪，stdlib 无同步任务则由脚本重建），随后测量经真实请求入口的 ES 搜索：

```bash
python3 scripts/stress_search.py
.venv/bin/python scripts/stress_search.py --backend fastapi --output reports/stress-search-fastapi.json
ELASTICSEARCH_URL=http://127.0.0.1:9200 RABBITMQ_URL=amqp://guest:guest@127.0.0.1:5672/ DATABASE_BACKEND=sqlite \
  .venv/bin/python scripts/stress_search.py --backend stdlib --products 1000000 --only unique keyword browse \
  --output reports/stress-search-1m-es.json
```

百万级实测（独立临时 SQLite，100 万件商品）：数据库 `LIKE` 唯一商品搜索 P95 约 1.16 秒、并发 64 时升至约 57 秒（见 `reports/stress-search-1m.md`）；引入 ES 后同一场景 P95 降至约 5 毫秒、并发 64 约 168 毫秒，吞吐与延迟分位见 `reports/stress-search-1m-es.md` 与 `reports/stress-search-1m-es-fastapi.md`。ES 为异步派生副本，该对比只反映搜索读路径，不含商品写入到可搜索的同步延迟。

## Redis 热点缓存

安装 `redis` 依赖并启动本地 Redis 后，在 `.env` 设置 `REDIS_URL=redis://127.0.0.1:6379/0`。留空则直接读取数据库。`REDIS_CACHE_TTL_SECONDS` 默认为30秒，实际过期时间加入最多20%的随机偏移。

缓存覆盖公共商品详情、商品列表、分类、店铺详情和店铺列表；账号、购物车、订单及个性化推荐继续直接访问数据库。每个数据库独立命名空间，key 包含数据库实例标识、商品/店铺版本及规范化查询摘要。产品或店铺的新增、修改、删除通过数据库触发器在同一事务中推进版本，旧缓存随TTL过期，不会在Redis失联后恢复时重新命中新版本请求。

FastAPI使用 `redis.asyncio`，连接池最多64条，不启用自动重试。同进程使用 `asyncio.Lock` 合并热点回源，跨进程使用Redis的 `SET NX EX` 锁，释放锁时用Lua核对持有者；取消回源任务会释放锁。连接和命令超时为100毫秒，等待回填最多200毫秒；故障后暂停访问Redis两秒并回源数据库。库存、订单、支付和退款判断仍在数据库事务内执行；缓存命中仍读取一行数据库版本号，因此缓存主要减少目录详情的业务查询，不消除所有数据库读请求。

## Elasticsearch 商品搜索

数据量到达百万级、追求搜索性能时，可引入 Elasticsearch 承担商品检索，MySQL/SQLite 仍是唯一权威数据源。同时设置 `ELASTICSEARCH_URL` 与 `RABBITMQ_URL` 即启用；任一留空则完全回到数据库 `LIKE` 搜索，不产生任何额外开销。依赖见 `requirements.txt` 的 `elasticsearch`、`aiohttp`、`aio-pika`。

**同步链路（事务 outbox → RabbitMQ → 消费者）**：商品变更与 `product_sync_outbox` 事件在同一事务内写入。中继批量发布商品编号，收到 RabbitMQ 确认后删除本批事件。消费者按 SQL 当前状态更新或删除 ES 文档，整批成功后才确认消息。数据库或 ES 故障时重新入队。FastAPI 在应用生命周期内运行同步任务，旧 WSGI 后端由 `run.py` 启动专用线程。

**异常消息隔离**：格式错误的消息原文写入同一数据库对应的持久队列 `heima.product.sync.<hash>.invalid`。只有隔离发布获确认后才确认原消息。隔离队列由运维核对和清理，处理流程见 [故障兜底与恢复](docs/resilience.md#搜索同步与索引重建)。

**搜索路由**：`GET /api/products` 先向 ES 发起 wildcard 查询（等价于 `LIKE '%关键词%'`，大小写不敏感，转义 `\ * ?`），只取回命中商品的 `id` 与总数，再按 ES 顺序回表读取最新行并装配店铺信息；营业状态过滤、店铺名匹配都在查询时实时读数据库，店铺改名或停业立即生效，无需重建索引。ES 返回的总数用于分页。深翻页（`from+size` 超过 10000）或 ES 故障时自动降级为数据库查询：故障会触发 5 秒熔断并限频告警，期间搜索走 SQL，恢复后自动回到 ES。

**对账与重建**：同步任务启动时和每隔 300 秒（默认）比对数据库与 ES 的商品数量和版本总和。即使总数与总和相同，也会按编号分批核对商品和版本，每个中继周期最多检查 1,000 件。后台发现差异后至少等 1 秒再复核，相同差异持续存在时全量重建。别名缺失时立即重建。

重建在带随机后缀的新索引中批量写入，刷新后通过**原子别名切换**对外生效，确认切换后再清理旧索引。构建期间失败会清理未发布的索引，切换结果不确定时保留新旧索引供核对。每个数据库按路径哈希独立命名别名（`heima_products-<hash>`）与队列（`heima.product.sync.<hash>`），多套数据互不干扰。手动全量重建：

```bash
python scripts/reindex_search.py
```

在同一项目目录下，手动重建、后台对账和增量消费按别名互斥。命令提示“稍后重试”时，等当前操作完成后重试。运行账号需能写入 `.local/search-reindex-locks/`。跨主机或使用独立项目副本时，需另行协调写入和重建。见 [重建操作说明](docs/resilience.md#搜索同步与索引重建)。

**本机安装（macOS arm64）**：

```bash
brew trust elastic/tap
brew install elastic/tap/elasticsearch-full   # 7.17.x
brew install rabbitmq
brew services start elasticsearch-full
brew services start rabbitmq
```

Apple Silicon 上 7.17 自带的 JDK 与机器学习原生组件是 x86_64，需两处调整：安装 `brew install openjdk@17`，并在 LaunchAgent plist（`~/Library/LaunchAgents/sh.brew.elasticsearch-full.plist`）的 `EnvironmentVariables` 中加入 `ES_JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home`；在 `/opt/homebrew/etc/elasticsearch/elasticsearch.yml` 追加 `xpack.ml.enabled: false`。注意 `brew services restart` 会重新生成 plist 并丢失 `ES_JAVA_HOME`，重启后需重新写入再 `launchctl kickstart -k`。RabbitMQ 默认 `amqp://guest:guest@127.0.0.1:5672/`，管理界面 <http://127.0.0.1:15672>。本机 ES 关闭了安全认证，仅限本地开发，生产必须启用认证与网络隔离。

**一致性与降级**：ES 是异步派生副本，商品写入到可搜索之间存在秒级延迟（中继间隔默认 2 秒）；库存、下单、支付等强一致判断始终在数据库事务内完成，不依赖 ES。ES 或 RabbitMQ 不可用时，搜索自动降级为数据库 `LIKE`，同步任务持续重试连接，恢复后通过对账补齐索引，商城功能不中断。

## 商品内容存储：MySQL + MongoDB + MinIO

### 图片搜索商品

搜索栏中的“图片搜索”支持选择本地照片，不使用机器学习模型或外部识图 API。服务端用 Pillow 提取 64 位差分感知哈希、粗粒度 RGB 直方图、4×4 空间颜色布局和边缘方向直方图，再用加权距离全量排序商品特征；SQL 仍以当前商品和店铺状态、库存、可选类目及店铺条件过滤候选。图片只在商城服务器处理，查询原图不会写入索引或商品目录；持久索引保存商品图片键和轻量特征。

这是传统图像特征检索：适合找颜色、构图、轮廓或重复图相近的商品，不能理解文字语义、材质和商品用途。材质等属性仍需结构化标签过滤。索引使用线性全量比对，商品规模增长后需基于实测延迟决定是否换用更快的非模型索引结构。

用人工核验的查询图和相关商品 ID 建立 JSONL 标注集，每行一条记录；图片路径相对于 JSONL 文件所在目录：

```json
{"image":"queries/blue-mug.jpg","relevant_product_ids":[12,18],"category":"家居生活","store_id":3}
```

`category` 和 `store_id` 可省略。相关 ID 应属于该查询的筛选范围，并对应当前上架、有库存且店铺营业的商品；评估工具会校验并按 JSONL 行号报告不符合条件的标注。运行 `.venv/bin/python scripts/evaluate_visual_search.py data/visual-eval/queries.jsonl --k 10`，工具会按当前目录状态、库存、类目和店铺条件过滤结果，并输出逐查询结果及宏平均 HitRate@K、Precision@K、Recall@K、MRR；其中 Precision@K 的分母固定为 K。评估使用只读数据库事务和只读商品图访问，不运行数据库初始化或创建 OSS bucket；商品目录版本落后时，搜索会刷新本地特征索引。评估准确率需用真实商品图和人工标注集测量。

栅格商品图片无需额外依赖；目录含 SVG 演示素材时，可安装 CairoSVG：`.venv/bin/pip install -e '.[visual]'`。设置 `VISUAL_SEARCH_INDEX_PATH`（默认 `data/visual-search`）和 `VISUAL_SEARCH_CANDIDATES`（默认 200，允许 20–1000），首次部署或图片特征算法升级后运行 `.venv/bin/python scripts/rebuild_visual_index.py`。脚本只读取当前上架、有库存且店铺营业的商品图。商品图、库存或店铺营业状态变化后，搜索会按目录版本增量更新本地特征索引；类目和库存仍由 SQL 实时过滤。

2026-11-28 的透明背景统一处理将图片索引升级为 manifest v3（`pHash-color-layout-edge-white-v2`）；已有 v2 索引需重新运行上述重建命令后再启用本地图片搜索，不能混用旧特征。重建成功后原子替换索引，全部商品图不可读时保留原索引文件；暂时缺图按 30 秒冷却重试，目录版本变化也可触发恢复。

macOS 使用 Homebrew 时，还需运行 `brew install cairo` 安装 Cairo 原生库。如果仍提示找不到 `libcairo.2.dylib`，在本地 `.env` 设置 `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`（Intel Homebrew 通常为 `/usr/local/lib`；已有路径时用冒号追加），再运行索引脚本并重启商城。浏览器检查 `GET /api/search/photo/status`，响应应为 `{"enabled":true,"mode":"visual"}`。静态图片请求返回 `304 Not Modified` 表示命中缓存，不是图片识别失败；排查识别应查看状态响应和实际的 `POST /api/search/photo` 响应。

选图后会先打开本地裁剪区，默认保留整张图片。支持鼠标或触屏拖动选区、拖拽四角调整大小、重新框选，也可用方向键移动、Shift + 方向键调整大小。点击“使用裁剪区域”或“使用整张图片”后查看预览；“重新裁剪”始终使用原图，取消重裁则保留上次确认结果。裁剪在浏览器内完成，点击“开始搜索”后才发送处理后的图片。原图支持 JPG、PNG、WebP，最大 15 MB、3200 万像素。

裁剪原图和预览使用浏览器本地 `blob:` URL，页面 CSP 的 `img-src` 需包含 `blob:`（两个后端入口均已配置）。若有效图片选中后提示无法读取，并且控制台出现 CSP 图片拦截，检查实际页面响应头及反向代理附加的策略。更新后端响应头后，未启用热重载的进程需重启，再刷新页面。真实页面浏览器回归：`PHOTO_BROWSER_TESTS=1 .venv/bin/python -m pytest tests/test_photo_crop_browser.py -q`，需 Chrome 和支持内置 WebSocket 的 Node.js；测试使用临时数据库和图片，不调用外部识别 API。

若本地特征索引未配置，仍可用文字搜索；如显式配置旧版兼容用的 `PHOTO_SEARCH_API_KEY`，系统会优先使用本地特征搜索，否则可将处理后的图片发给所配置的关键词识别服务。上传照片在浏览器裁剪后压缩至最长边 1280 像素、最多 2 MB，并将透明背景铺为白色 JPEG，后端再次验证并移除 EXIF 等元数据。两种模式均使用每客户端每分钟 5 次、全局每分钟 30 次、同时最多 2 次请求的限流；配置 `REDIS_URL` 后分钟配额在多进程间共享。若应用位于反向代理后，使用下文的通用 `TRUSTED_PROXY_NETWORKS` 配置，与认证限流共用客户端地址解析。

接口：`GET /api/search/photo/status` 返回 `{enabled, mode}`；`POST /api/search/photo` 接收 `{filename, data_base64, category?, store_id?}`，返回 `{mode, keywords, items, total, has_more}`，最多展示 12 件商品。`mode` 为 `visual` 时 `keywords` 为空，`total` 是实际返回数，`has_more` 表示当前候选中还有符合业务过滤的商品。写请求沿用 `X-Requested-With: HeimaMall` 与同源校验。回归测试：`.venv/bin/python -m pytest tests/test_photo_search.py tests/test_photo_search_blackbox.py tests/test_photo_search_whitebox.py tests/test_visual_search.py -q`；测试不下载模型、不调用外部 API。

商家发布商品时按内容类型分流存储，读取时再组装，兼顾事务一致性与高并发读：

- **写入**：基础信息（名称、价格、库存等）与**详情 HTML** 写入 MySQL `products` 表（`detail_html` 列）；**商品参数**（键值对）在同一事务中写入 MySQL `params_json` 列，提交后再尽力镜像到 **MongoDB** `product_params` 集合（文档包含商品 `_id`、`params` 和 SQL 商品 `version`）。MongoDB 按版本原子更新，延迟到达的旧写入不能覆盖新版本；**图片**上传到 **MinIO**（S3/OSS 兼容对象存储），URL 仍为 `/media/<sha256>.<ext>`。
- **同步**：商品写入触发事务 outbox → RabbitMQ → 消费者，把名称、短介绍、描述、详情 HTML 的纯文本（`detail_text`）与参数文本（`params_text`）一并批量写入 Elasticsearch；搜索关键词可命中参数与详情内容。
- **读取与一致性**：MySQL `params_json` 是参数的权威来源。详情读取与 ES 批量索引共用一致性校验：发现 MongoDB 文档缺失、版本落后、参数不符或旧文档无版本时，返回当前 SQL 快照的参数并尝试读修复；参数清空也会同步。旧 SQL 快照不会覆盖较新的 MongoDB 文档。详情组装结果放入既有 Redis `product` 缓存（商品/店铺写入触发器推进版本自动失效）。
- **安全**：详情 HTML 经 `app/html_sanitize.py` 白名单过滤（仅保留段落、列表、表格、图片等展示标签，丢弃 script/iframe/事件属性，图片 src 仅限 `/media/` 对象键），写入时即净化，前端直接渲染净化后的 HTML。
- **降级**：MongoDB 未配置、不可达或修复失败时，仍返回 SQL 参数；故障期间提交的参数不会因 MongoDB 恢复而回退，后续未命中缓存的详情读取或索引同步会重试修复（没有独立后台参数同步任务，未被访问的文档不会立即补齐）。MinIO 未配置或不可达时，图片回退本地 `uploads/` 目录；配置完整但启动连接失败时，保留连接配置，冷却 5 秒后由下一次存储访问重试，无需重启应用，并发请求只允许一次重连、其余继续使用本地存储。恢复后新上传优先写入 MinIO，故障期间的本地图片仍可通过原 `/media/` URL 读取，不会自动搬迁。MongoDB 库名按数据库路径哈希隔离（`heima_params_<hash>`），测试互不污染。

MongoDB 一致性回归测试：`.venv/bin/python -m pytest tests/test_mongodb.py -q`。启用真实 MongoDB 原子写入和并发验证：`MONGODB_TESTS=1 .venv/bin/python -m pytest tests/test_mongodb.py -q`，默认连接 `mongodb://127.0.0.1:27017`，可用 `MONGODB_TEST_URL` 覆盖；每个测试创建随机临时库并在结束后删除，不改动商城数据库。

依赖见 `requirements.txt` 的 `motor`、`minio`。本地可用 `brew install minio` 启动 MinIO（默认 `minioadmin/minioadmin`，端口 9000）；MongoDB 可用官方发行包启动 `mongod --bind_ip 127.0.0.1 --port 27017`。

## 使用 Docker 运行后端依赖

六个后端依赖服务已容器化（`docker-compose.yml`），Python 应用仍在宿主机运行，通过 `127.0.0.1` 的原生端口访问容器，因此 **`.env` 无需改动**。所有端口仅绑定 `127.0.0.1`。数据采用 **bind mount（目录映射）**，直接落在项目 `docker-data/<服务>` 主机目录，可在 Finder 浏览/备份（已加入 `.gitignore`）。

| 服务 | 镜像 | 宿主端口 | 主机数据目录 |
| --- | --- | --- | --- |
| MySQL | `mysql:8.4` | 3306 | `docker-data/mysql` |
| Redis | `redis:7-alpine` | 6379 | `docker-data/redis` |
| Elasticsearch | `elasticsearch:7.17.4` | 9200 | `docker-data/elasticsearch` |
| RabbitMQ | `rabbitmq:4-management` | 5672 / 15672 | `docker-data/rabbitmq` |
| MongoDB | `mongo:8.0` | 27017 | `docker-data/mongodb` |
| MinIO | `bitnamilegacy/minio:latest` | 9000 / 9001 | `docker-data/minio` |

**目录映射注意事项（macOS）：**

- 所有权：容器以非 root 用户运行（MySQL/Mongo/RabbitMQ uid 999、ES uid 1000、MinIO uid 1001）。Docker Desktop 的 VirtioFS 会做所有权映射，主机目录显示为当前用户所有，容器内按各自 uid 读写；迁移时已用辅助容器按卷根所有权 `chown`，MinIO 目录归一到 1001。
- MySQL 大小写敏感：macOS 主机文件系统**大小写不敏感**，MySQL 据此强制 `lower_case_table_names=2`，与原先在大小写敏感卷上初始化的数据字典（`0`）冲突而无法启动。解决办法是在映射目录上**重新初始化** MySQL 再导入 `backups/docker-migration/mysql_heima_mall.sql`，并跑一次应用 schema 初始化补回 `product_sync_outbox` 表与触发器（应用标识符均为小写，`lctn=2` 无影响）。
- 性能：bind mount 经 VirtioFS 转发，重 IO 服务（MySQL/ES）吞吐低于命名卷；如需极致性能可改回命名卷。数据持久性不受影响——删容器不丢数据，删 `docker-data/` 目录才会丢。

凭据不写入编排文件：MySQL 根密码经 `${MYSQL_PASSWORD}` 从 `.env` 注入，MinIO 经 `${OSS_ACCESS_KEY}/${OSS_SECRET_KEY}` 注入。RabbitMQ 通过 `docker/rabbitmq.conf` 的 `loopback_users = none` 允许 `guest` 经发布端口连接（应用使用 `durable` 队列，符合 RabbitMQ 4.x 默认策略）。

常用命令（`scripts/docker_services.sh`）：

```bash
scripts/docker_services.sh up        # 启动并查看状态
scripts/docker_services.sh status    # 健康检查
scripts/docker_services.sh reindex   # 从 MySQL 重建真实目录的 ES 索引
scripts/docker_services.sh down      # 停止容器（保留 docker-data/ 数据）
scripts/docker_services.sh rollback  # 打印回退到原生运行的重装+恢复指引
```

**从原生服务迁移数据（已执行一次）：** 先备份再停原生服务，再导入容器——

- MySQL：原生为 Homebrew `26.7.0`，其数据目录与官方容器镜像不兼容，故用 `mysqldump --databases heima_mall` 逻辑导出后导入 `mysql:8.4`（保留真实 `heima_mall` 数据）。
- MongoDB：用 `mongo:8.0` 容器内 `mongodump`（经 `host.docker.internal` 连原生）导出全部 `heima_params_*` 命名空间，再 `mongorestore` 入容器。
- MinIO：原生与容器镜像版本不同、对象为 erasure 编码（`xl.meta`），故经 S3 API 下载对象再上传入容器（避免原始数据目录格式不兼容）。
- Elasticsearch：容器启动后用 `scripts/docker_services.sh reindex` 从 MySQL 重建索引（保证与权威数据一致）。
- Redis / RabbitMQ：缓存与队列状态，使用全新卷，无需迁移。

备份留存于 `backups/docker-migration/`（已加入 `.gitignore`，含数据请勿提交）。**原生服务已卸载并清理其数据目录**，活数据现位于主机 `docker-data/`（bind mount），另保留 `backups/` 与项目 `data/`；`mongosh`/`mongodb-atlas-cli` 作为客户端保留。切换映射前的旧命名卷（`heima-mall_*_data`）仍作为冗余副本留存，确认无误后可用 `docker volume rm heima-mall_{mysql,redis,es,rabbitmq,mongo,minio}_data` 清理。如需回退到原生运行，`rollback` 子命令会打印重装与从备份恢复的指引。

## 故障兜底与恢复

商城、店铺后台和终端后台共用有截止时间的请求处理：断网、网关非 JSON 响应和服务繁忙会显示可读提示；写请求不会自动重试。下单前仅在浏览器保存用户编号、随机幂等键、请求摘要和店铺编号，不保存地址、手机号、密码或令牌。提交结果不确定时保留原标识，可通过同用户鉴权的 `GET /api/orders/by-idempotency/{key}` 确认订单；刷新后继续恢复，不能用新键盲目重下。

FastAPI 商品浏览有独立并发预算，给交易请求保留数据库连接空间。数据库暂不可用时，可返回本进程最近成功读取、默认不超过 300 秒的公开商品快照；快照带时间和只读标识，库存不作为购买依据。没有对应快照或快照已过期则返回 503。进程重启会清空快照，快照不适用于登录、购物车、订单或结算。`/livez` 检查进程存活，`/readyz` 和 `/api/health` 用独立预算检查数据库就绪；终端管理员可访问 `/api/admin/diagnostics` 查看任务心跳、积压、降级计数和告警。WSGI 开发适配器支持订单恢复及存储兜底，运行监控仅返回有限诊断，不提供上述 FastAPI 快照和探针能力。

图片新上传先落可靠本地副本，MinIO 暂时失败时保留持久补传记录，FastAPI 后台周期重试；旧远端图片在成功读取后补本地缓存。未读过且仅存在远端的旧图不能凭空恢复，需备份或预热。多实例必须使用共享持久卷或其他跨实例可读的媒体副本，不能把单机磁盘当成异地备份。

使用 `check-latest` 离线核对最新备份的文件、年龄、可用空间和可选挂载副本，见 [最新备份离线巡检](docs/resilience.md#最新备份离线巡检)。完整故障验收、MySQL 与媒体备份、隔离恢复演练、定时和应用进程守护配置见 [故障恢复操作说明](docs/resilience.md)。调度与异机目标需要按部署环境启用，仓库工具不会自动覆盖生产数据库或安装定时任务。

## 配置与使用范围

- `DATABASE_BACKEND`：默认 `mysql`，可设为 `sqlite`。
- `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_DATABASE` / `MYSQL_USER` / `MYSQL_PASSWORD`：本地 MySQL 连接信息；可用 `MYSQL_UNIX_SOCKET` 选择本地套接字。
- `DATABASE_PATH`：SQLite 模式下的文件位置，默认 `data/mall.db`。
- `DB_POOL_SIZE`：每个异步进程连接池上限，默认32，范围1–128，无额外溢出连接；获取连接最多等待5秒。
- `DB_OPERATION_TIMEOUT_SECONDS`：数据库操作和整个业务事务超时，默认10秒，范围大于0且不超过120秒。
- `MAX_IN_FLIGHT_REQUESTS` / `REQUEST_QUEUE_TIMEOUT_SECONDS`：每进程API处理准入与排队超时，默认128个/3秒。
- `REDIS_URL` / `REDIS_CACHE_TTL_SECONDS`：可选公共目录热点缓存及过期时间。
- `ELASTICSEARCH_URL` / `RABBITMQ_URL`：两者同时设置才启用 ES 搜索与异步同步（如 `http://127.0.0.1:9200`、`amqp://guest:guest@127.0.0.1:5672/`）；任一留空则回到数据库搜索。
- `ELASTICSEARCH_ALIAS`：索引别名前缀，默认 `heima_products`，实际别名按数据库路径哈希追加后缀。
- `SEARCH_SYNC_SECONDS` / `SEARCH_RECONCILE_SECONDS`：同步中继间隔（默认2秒，范围0–60）与对账间隔（默认300秒，范围0–86400）。
- `SEARCH_ES_TIMEOUT_SECONDS`：搜索请求 ES 的超时，默认2秒，范围0–30；超时即降级数据库查询。
- `MONGODB_URL` / `MONGODB_DATABASE`：商品参数读优化存储（如 `mongodb://127.0.0.1:27017`）；留空或不可达时回退 MySQL `params_json`。库名默认按数据库路径哈希隔离。
- `OSS_ENDPOINT` / `OSS_ACCESS_KEY` / `OSS_SECRET_KEY` / `OSS_BUCKET` / `OSS_SECURE`：MinIO 对象存储（如 `127.0.0.1:9000`、`minioadmin`、`minioadmin`、`heima-mall`）；留空或不可达时图片回退本地 `uploads/`。
- `uploads/`：SQLite 模式下位于数据库目录中，默认 MySQL 模式使用 `data/uploads/`；作为 MinIO 的本地回退与备份，请一并保存。
- `APP_ENV`：设置为 `production` 或 `prod` 时启用生产配置校验；生产环境必须同时设置 `COOKIE_SECURE=1`。
- `COOKIE_SECURE`：只接受 `0` 或 `1`。`.env.example` 默认 `0`，用于本地 HTTP；通过 HTTPS 提供服务（包括反向代理终止 TLS）时设置为 `1`，为认证 Cookie 的设置和清除启用 Secure 属性。生产环境若未启用 Secure Cookie，服务会在启动时拒绝配置。
- 密码登录采用 Cookie + Session，并通过 Redis 共享会话元数据。`SESSION_REDIS_URL` 默认复用 `REDIS_URL`，显式空值禁用会话缓存；MySQL 保留七天持久会话和每次认证的撤销校验。详见[登录状态与 Redis Session](docs/login-sessions.md)。
- `TRUSTED_PROXY_NETWORKS`：逗号分隔的实际反向代理 IP/CIDR，例如 `127.0.0.1/32,::1/128`；默认空值不信任代理头。仅当连接对端在可信网段内，登录、图形验证码、短信、微信及图片搜索限流才使用 `X-Forwarded-For`，从右向左跳过可信代理，采用首个不可信客户端 IP；支持 IPv4/IPv6，并统一 IPv4-mapped IPv6 写法。无效配置、无效或缺失的地址链、重复头或超长链均回退到连接对端；全为可信地址时也回退。旧 `PHOTO_SEARCH_TRUSTED_PROXY` 仅在通用变量完全未声明时兼容使用，显式空值不会回退。可信连接对端的唯一 `X-Forwarded-Proto: http` 或 `https` 也用于同源校验；多值、重复或非法协议头回退连接协议，`Host` 仍须精确匹配且不采用 `X-Forwarded-Host`。入口代理须覆盖客户端自带的 `X-Forwarded-For`、`X-Forwarded-Proto`，后续可信代理可追加真实地址链，且应用端口不应绕过代理对外暴露；不要把任意客户端网段设为可信代理。`run.py` 已关闭 Uvicorn 自动改写客户端地址，自行使用 Uvicorn 启动时同样传入 `--no-proxy-headers`，统一由应用校验代理链。
- 日志与审计：应用日志经队列异步输出为 JSON，包含 UTC 时间、级别、来源、Trace ID 和脱敏消息。每个请求接受合法的 `X-Trace-ID` 或生成新的 Trace ID，并通过响应头 `X-Trace-ID` 返回。终端管理员可在后台“系统日志”查看本进程最近 2000 条日志，或调用 `GET /api/admin/logs` 筛选日志级别、内容和 Trace ID。关键的商品修改、上下架、后台关闭订单、退款审核和优惠券修改会写入独立的 `audit_logs` 表，保存操作者、动作、对象、Trace ID 及前后 JSON 快照；后台“操作审计”与 `GET /api/admin/audit-logs` 仅终端管理员可访问。日志缓冲区和运行日志随进程生命周期存在，生产环境仍应将标准错误接入日志采集、轮转与集中检索系统。
- 演示商品可以在 `app/seed.py` 中调整；种子数据不会覆盖已有数据库内的商品。需要重建演示数据时，应先停止服务、备份数据库，再移走 `data/mall.db` 及同名 WAL / SHM 文件后重启。

这是学习和开发起点，支付只更新演示订单状态，不会发生真实扣款，物流信息由管理员手动填写。标准库服务器用于本地开发；正式上线应使用 FastAPI 与生产 ASGI 服务，并根据业务接入真实支付、退款和待支付订单超时释放库存。登录限流目前保存在单个服务进程内。
