# 故障兜底、备份与恢复

兜底的目标是让故障可发现、可限制、可恢复，同时保持权限和订单事实正确。公开只读商品信息可以显示有时效的降级快照；认证、授权、订单、库存、支付和退款必须以权威数据库及事务结果为准。禁止 MySQL 故障时自动切旧 SQLite、免认证放行或用新幂等键重复下单。当前支付仅为演示；真实支付还需要渠道幂等、回调验签和主动对账。

## 应用内降级与运行状态

- FastAPI 的公开目录快照仅来自**本进程最近成功的读取**，默认最长 300 秒，可通过 CATALOG_SNAPSHOT_SECONDS 调整。进程冷启动或快照过期后，依赖仍不可用就返回 503，不伪造商品数据。降级响应带 _fallback、库存显示为 0，界面进入只读状态；成交价、真实库存与权限仍由数据库验证。
- CATALOG_READ_CONCURRENCY 默认 8，CATALOG_READ_QUEUE_SECONDS 默认 0.2 秒，用于限制公开目录回源压力，避免挤占全部数据库资源。
- /livez 确认应用进程和事件循环能响应；/readyz 用独立的 1.5 秒预算检查数据库可用性。负载均衡应据就绪状态摘除/恢复流量，不能因依赖短时不可用就反复重启进程。
- GET /api/admin/diagnostics 仅超级管理员可访问，返回 workers、backlog、alerts 等受限诊断。不要将它作为公开探针暴露。后台每 30 秒采样并输出结构化告警日志，**尚不代表已接入外部告警通知**。
- 以上快照与独立探针是 FastAPI 实现；旧 WSGI 后端只有有限诊断，不具备同等快照及探针能力。
- 新上传图片保留本地副本，旧图成功读取时缓存到本地，并支持恢复后的补传。历史远端独有且尚未缓存的图片仍需预热或备份，不能保证远端完全故障时首次访问也可见。
- 请求响应携带请求 ID，服务端记录脱敏日志。日志不能包含密码、Cookie、令牌、原始请求体或带参数的 SQL 错误。
- 下单网络超时可能发生在提交之后，应保留原幂等键并查询原订单；禁止直接换新键重下。前端跨标签协调依赖 Web Locks，指纹依赖 crypto.subtle，部署应使用 HTTPS 或浏览器认可的安全 localhost 环境。
- 单工作进程约束保持，不能通过增加 worker 绕过进程内认证和请求准入限制。修复依赖后还应检查订单回收、索引积压和图片补传是否恢复，不能只观察 HTTP 200。

## 搜索同步与索引重建

搜索事件在商品事务内写入 outbox。中继等待持久消息的明确发布确认后，只删除本批已发布事件的 seq 集合；发布失败、退回、超时或取消均保留事件，确认后删除失败允许重复投递。消费者重新读取 SQL 当前值后写 ES，成功后确认消费。该流程提供至少一次投递与最终一致性。

同步任务为每个数据库声明主队列 `heima.product.sync.<hash>` 和持久隔离队列 `heima.product.sync.<hash>.invalid`。运行账号需要能声明这两条队列、向两者发布并消费主队列。消息应为 UTF-8 JSON 对象，字段名唯一，`product_ids` 是非空正整数数组，编号上限为 2⁶³−1。重复编号合并后分批处理。

格式错误时，消费者将原始字节持久化到隔离队列，收到发布确认后才确认主队列消息。发布超时、退回或未获确认时，主队列保留原消息重试。数据库或 ES 写入失败也在主队列重试。若隔离发布成功后、原消息确认前断连，隔离队列可能出现重复副本。

发现“商品同步消息已隔离”日志时，按队列名核对数据库和上游发布方，检查隔离队列积压。日志仅记录队列名和错误类别。修复发布方后，按 SQL 当前状态核对受影响商品，必要时执行下方索引重建。确认索引数据正确后再清理已核对的隔离消息，避免原样重投格式错误的内容。

消费任务意外结束时，中继在下一轮检查时关闭旧连接并退避重连。可在管理员诊断中查看 `search_consumer` 和 `search_sync` 的故障时间，结合主队列积压和新商品检索结果确认恢复。

启动和周期对账会先比较商品数和版本总和，再按商品编号升序核对 ES 文档编号、商品编号和版本。每轮以开始时的 SQL 最大商品编号为上限，每个中继周期最多核对 1,000 件，批次之间释放别名锁。`SEARCH_RECONCILE_SECONDS` 控制全局统计的检查间隔。大目录可能跨多个间隔才能完成一轮，期间新增的更大编号由增量同步处理并在下一轮核对。工作进程重连后从头开始。

后台遇到差异会等至少 1 秒再复核，给消息消费和索引刷新留出时间。日志中 `reason=totals` 表示商品数和版本总和的差值持续异常，`reason=versions` 表示同一组商品编号或版本差异持续存在。ES 搜索超时、提前终止或分片失败时，后台重试当前批次。对账依赖商品变更时递增版本。若直接修改了商品内容且版本相同，可手动重建。

增量消费和全量重建逐项核对 ES 批量响应的动作、文档编号和状态码。批量结果缺项、错序或报告错误时，消费者将消息重新入队。重复删除已移除的商品时，ES 返回的 `404` 和 `not_found` 组合视为已完成。

手动重建执行 `python scripts/reindex_search.py`，读取已初始化的数据库，不会自动建表、重建触发器或清空 outbox。需要现有数据库连接与 ELASTICSEARCH_URL；SQLite 模式还需安装 aiosqlite。新索引全部批次写入成功且所有分片刷新成功后才请求切换别名。切换未获确认或返回部分操作错误时，工具保留新旧索引并返回失败。确认切换后旧索引清理失败只记录警告，不删除新索引。

`scripts/docker_services.sh reindex` 和 Python 命令共用入口。手动重建、后台对账和增量消费都按 ES 别名获取本机文件锁。锁被占用时，手动命令提示“稍后重试”并以状态码 1 退出。后台对账等锁释放后重新检查是否需要重建，消费者等锁释放后才重读 SQL、写入 ES 并确认消息。重建耗时较长时，需关注消息积压和恢复后的消费进度。

在支持 `flock` 的本地文件系统上，以同一账号从同一项目目录运行应用和维护命令，确保 `.local/search-reindex-locks/` 可写。进程退出时系统释放锁，磁盘上的 `.lock` 文件会保留。运行中删除锁文件会导致后续进程锁住另一份文件。跨主机或各自使用独立锁目录时，仍需统一安排写入和重建窗口。

遇到超时、任务取消或清理失败时，先用 ES 别名查询确认当前索引，再核对残留索引是否无引用并安排清理。不要仅凭命令失败就删除刚创建的索引。节点实现与故障验收见 [优化计划](optimization-roadmap.md)。

## 备份工具与安全范围

工具位于 scripts/backup_recovery.py，需要 Python 3.12+，以及与当前 MySQL 8.x 兼容的 mysql、mysqldump 客户端。OSS 已配置时还需要项目的 minio 可选依赖。工具不会安装依赖、创建定时任务、切换生产连接或覆盖生产数据库。`connect-timeout=5` 只写入 `[mysql]` 段供 `mysql` 客户端使用，因为真实 `mysqldump` 会拒绝该选项；`mysqldump` 连接与导出过程依赖底层 TCP 超时和工具进程整体超时兜底。以上已在隔离容器中用 MySQL 8.4 原生客户端验证。工具未在任何生产或现有业务库上执行恢复。

backup 子命令通过现有 app.config.load_environment() 读取配置，不覆盖已导出的环境变量。使用现有 MYSQL_HOST、MYSQL_PORT、MYSQL_DATABASE、MYSQL_USER、MYSQL_PASSWORD、MYSQL_UNIX_SOCKET 和 OSS_* 配置，仅允许 DATABASE_BACKEND=mysql。不会启动应用、初始化 schema 或连接旧 SQLite。

长期运行应配置专用备份账号，由运维按客户端版本授予一致性导出、查看实例标识、触发器、事件及存储过程所需的最小权限；不要默认使用 root。数据库密码只写入临时 MySQL options 文件：目录 0700、文件 0600，结束后清理。子进程只读取该 options 文件并禁用登录路径配置；密码和 OSS 凭据不进入客户端参数或子进程环境，原始客户端 stderr 不写入日志。成功输出不含业务行与凭据的 JSON，退出码 0；失败输出固定类别提示，退出码 1。

备份包含用户、地址、订单、密码哈希及会话等敏感数据。0700/0600 **不是加密**；需要另行配置加密存储、受保护的传输、访问审计与密钥保管。不得提交 Git，或放入静态资源、媒体服务及其他可下载目录。

## 创建备份与校验

以下均为部署示例，路径、账号和目录需要运维按实际环境配置：

~~~sh
cd /opt/heima-mall
.venv/bin/python scripts/backup_recovery.py backup \
  --destination /srv/heima-private-backups \
  --media-root /opt/heima-mall/data/uploads \
  --keep 14
~~~

媒体源目录必须存在；确实没有本地媒体时也应明确创建空目录，避免把拼错路径误认为完整备份。目标与媒体源不得重叠，目标路径不能含符号链接或上级跳转。macOS 应使用规范路径，例如 /private/tmp，而不是符号链接 /tmp。

备份先写入 .partial-* 私有暂存目录。SQL 使用 InnoDB 单事务流式导出，包含触发器、事件和存储过程，不导出数据库级建库命令或 GTID 设置；存在非 InnoDB 表时拒绝声明一致性。导出前后核对实例 UUID。SQL、媒体和清单均为 0600，目录 0700；SHA-256 与长度校验通过后才原子发布 backup-时间-随机标识 目录，失败暂存目录清理，不当作成功备份。

覆盖范围：

- **MySQL**：当前业务数据库的表数据、触发器、事件、存储过程。不含 MySQL 账号、权限、服务器参数及其他库。
- **本地媒体**：media-root 下全部普通文件。链接、设备等特殊文件使任务失败。
- **OSS/MinIO**：OSS_ENDPOINT、OSS_ACCESS_KEY、OSS_SECRET_KEY 完整配置时，默认只读复制 OSS_BUCKET 当前可列出的全部对象，不修改源 bucket。连接或读取失败会使任务失败，不会悄悄降级为“完整媒体备份”。
- 对象历史版本、删除标记、ACL、bucket 策略、对象锁、加密密钥及其他 bucket 不包含。曾更换 bucket 或端点的历史图片需另行备份。
- --local-media-only 显式排除 OSS，并在结果和清单标记 excluded-by-operator；这不是完整 OSS 备份。OSS 未配置则标记 not-configured。
- MongoDB 补充参数库、静态资源、代码、环境文件、JWT 签名密钥及其他外部密钥不包含。代码另外归档，密钥交秘密管理系统，启用的 MongoDB 单独备份。ES 可从数据库重建；Redis/MQ 不能代替业务库。

单事务 SQL 与文件/对象复制**不是跨存储原子快照**。完整恢复点备份窗口内，运维应暂停媒体新增、替换、删除及 schema DDL；订单写入可依赖 InnoDB 快照。工具不会自动进入维护模式，也不能证明业务已停写。无法冻结媒体变更时应使用对象版本化/存储快照及恢复点编排，不能宣称本工具具有跨系统一致性保证。

离线校验不读取 .env，也不连接数据库：

~~~sh
.venv/bin/python scripts/backup_recovery.py verify \
  --backup /srv/heima-private-backups/backup-YYYYMMDDTHHMMSSZ-012345abcdef
~~~

校验会核对源实例 UUID 和库名的格式、带时区的完成时间、本地媒体标记、对象存储覆盖范围及对象数量，并拒绝缺失、变更、未登记文件及不安全路径。恢复工具在连接目标 MySQL 前执行同一套校验。SHA-256 用于发现损坏，拥有备份写权限的人也能改清单，应另用权限、不可变存储或外部签名保护。

--keep 按备份完成时间保留指定数量，按“源 UUID + 数据库名”分别计算。只在新备份及可选副本完成后清理；损坏、未知、其他来源及暂存目录不自动删除，应人工检查并监控容量。保留数量不等于时间点恢复；更短数据丢失窗口需要 binlog 归档与经过演练的恢复流程。

## 异机副本

~~~sh
.venv/bin/python scripts/backup_recovery.py backup \
  --destination /srv/heima-private-backups \
  --media-root /opt/heima-mall/data/uploads \
  --keep 14 \
  --replica-mount /mnt/heima-backup-replica
~~~

replica-mount 必须是已存在的实际挂载点。工具在开始备份、复制前和副本发布前检查挂载。副本先写私有暂存目录，重新校验文件并比对主副本清单后原子发布，使用相同保留策略。副本失败返回非零，保留本次本地主备份和既有备份，跳过主目录清理。

挂载点可能是本机磁盘、NFS、SSHFS 等。工具只能确认挂载和复制校验，不能证明它属于异机、异地域或独立故障域。远端存储、可靠挂载、加密、独立凭据和访问权限由运维部署；实际完成远端配置与恢复演练后，才能声称具备异地备份。

## 商品上传图片清理

商品相册和图片登记分别存放在 `product_images`、`media_assets`。现有库需先完成建表升级；设置 `MYSQL_INITIALIZE_SCHEMA=0` 的部署需由具备 DDL 权限的迁移流程执行 `app/mysql_schema.sql` 中这两张表的定义。上线前备份与恢复范围应包含这两张表及整个上传目录。SQLite 转 MySQL 工具会复制新表，旧 SQLite 源缺少新表时将其视为空表。

默认仅预览，不连接对象存储、不删除文件。下例检查至少 7 天未重新上传的登记图片，最多列出 100 张；省略 `--database` 时使用环境配置的数据库。

~~~sh
.venv/bin/python scripts/cleanup_product_media.py --days 7 --limit 100
# 显式指定本地 SQLite：
.venv/bin/python scripts/cleanup_product_media.py --database /path/to/mall.db --days 7
# 核对预览后执行，仍会逐张重新确认引用：
.venv/bin/python scripts/cleanup_product_media.py --days 7 --limit 100 --apply
~~~

只处理登记过的上传，保留期至少 24 小时。商品主图、相册、详情图、详情 HTML 的图片属性和历史订单快照引用均受保护，包括下架商品；未登记的旧上传不会自动清理。重复上传相同内容会重新计算保留期。工具读取现有数据库，不初始化、导入种子数据或升级表结构。

执行时先在与商品保存协调的事务中标记 `deleting`，后续保存拒绝使用该图片；随后删除缩略图、详情规格和原图，完成后登记为 `deleted`。中途失败保留标记，下次 `--apply` 重试；取消同样保留已提交的标记。对象存储暂时不可达时，底层存储保留持久删除记录，后台恢复后继续同步，因此输出的 `deleted` 表示应用已禁止读取并完成本地删除或持久化删除意图，不代表远端物理对象已全部移除。

输出 JSON 包含 `mode`、`candidates`、`deleted`、`failed`。存在删除失败时退出码为 1；数据库或配置异常也会失败。清理后的同一内容哈希不能再次上传，需使用新的图片内容；历史订单引用的原图不会进入清理候选。工具不会安装定时任务。

## 最新备份离线巡检

将 `SOURCE_UUID` 设为运维记录的 MySQL 实例 UUID，按实际情况替换库名和目录。下例要求完成时间距今最多 26 小时，主副本各至少保留 10 GiB 可用空间，并包含对象存储快照。

~~~sh
.venv/bin/python scripts/backup_recovery.py check-latest \
  --destination /srv/heima-private-backups \
  --source-uuid "$SOURCE_UUID" --source-database heima_mall \
  --max-age-seconds 93600 --min-free-bytes 10737418240 \
  --replica-mount /mnt/heima-backup-replica --require-object-store
~~~

仅检查主备份时省略 `--replica-mount`。允许仅备份本地媒体时省略 `--require-object-store`。巡检离线读取已发布清单，按实例与库名选取完成时间最新的一份，核对全部文件及可选的同名副本。最新快照损坏、时间超前、超龄、空间不足或指定副本异常均会失败。巡检期间若有新快照发布，按提示重试。

成功时标准输出 JSON 的 `status` 为 `backup-healthy`，含快照名、年龄、可用字节数、媒体覆盖范围和副本校验结果。巡检失败时退出码为 1，标准错误输出含 `detail` 的 JSON。调度系统可据此触发告警。年龄从清单的 `created_at` 计算，评估恢复点时还需计入 SQL 导出与媒体复制耗时。

## 隔离恢复验证

restore-check **只供验证，不是生产恢复或切换命令**。准备全新独立 MySQL 8.x 实例，保持与生产网络隔离，关闭 event_scheduler，不携带生产应用凭据或访问生产服务权限。恢复账号应能看到全部 schema 并执行建库与导入，不能用隐藏业务库的受限账号绕过空实例检查。

工具离线核验文件后，检查目标 UUID 不等于源实例、事件调度关闭且目标没有业务库，才创建全新 heima_restore_* 数据库。名称不得等于当前生产配置或备份源数据库名；没有 DROP、覆盖、重用已有数据库的选项。SQL 可能包含原 definer 和事件定义，必须使用独立无外部业务权限的沙箱，必要时仅在沙箱匹配 definer 权限。

通过受限环境文件或秘密管理系统预设 RESTORE_MYSQL_PASSWORD，不要将密码写入 shell 参数、示例或定时任务文本：

~~~sh
.venv/bin/python scripts/backup_recovery.py restore-check \
  --backup /srv/heima-private-backups/backup-YYYYMMDDTHHMMSSZ-012345abcdef \
  --target-host 127.0.0.1 \
  --target-port 33307 \
  --target-user restore_operator \
  --target-database heima_restore_drill \
  --media-destination /srv/heima-recovery-drill/media-unique-run \
  --confirm-isolated-target
~~~

媒体目标须为项目和备份目录之外的全新目录。本地与对象副本分别复制到 local/、object_store/ 并重新校验；不会上传生产 OSS。导入后检查核心表、非负库存和订单关联的部分基本约束。隔离库及媒体保留供验收，失败也不会自动删除数据库；后续清理由运维核实沙箱身份后执行。

成功只表示本次隔离导入及这些检查通过，不等于全部业务验收。还应启动隔离应用验证代表性订单、权限、库存、图片与索引重建，记录耗时和问题。用户可接受的数据丢失窗口（RPO）和恢复时长（RTO）需要约定、测量及定期演练。

## 本机可重复的真实隔离演练

本机有 Docker 且已拉取 `mysql:8.4` 镜像时可运行（宿主机无需安装 mysql/mysqldump）：

~~~sh
.venv/bin/python scripts/isolated_recovery_drill.py
~~~

脚本用 `--pull=never` 启动带本次专属标签的隔离网络、全新源/目标容器和随机映射端口。源库含合成用户、会话、地址、已支付订单/明细、库存扣减和 9 个触发器；目标启动时零业务库、独立 `server_uuid` 且 `event_scheduler=OFF`。演练依次运行 `backup`、`verify`、`check-latest` 和 `restore-check`，核对巡检返回的快照名、文件数、恢复行数、金额、触发器与媒体哈希。默认含 OSS 当前对象只读快照，`--local-media-only` 可关闭。源容器内原生 mysql/mysqldump 客户端使用权限为 0600 的临时凭据文件，每次调用后删除。演练结束时检查专属标签容器、网络和临时工作目录均已删除。

要在恢复库上验收业务，先安装 `requirements-dev.txt`，并在本机备好 `mysql:8.4`、`elasticsearch:7.17.4`、`rabbitmq:4-management` 和 `bitnamilegacy/minio:latest` 镜像。执行以下命令，可选用 `--json-output` 保存结果。

~~~sh
.venv/bin/python scripts/isolated_recovery_drill.py --with-app
~~~

`--with-app` 使用五个一次性容器和随机回环端口，源桶与目标桶位于本次演练的 MinIO 实例。脚本从源桶备份合成商品图，恢复到目标桶，再以 `MYSQL_INITIALIZE_SCHEMA=0` 启动进程内 FastAPI 应用。此模式与 `--local-media-only` 互斥。

脚本通过 ASGI 接口完成买家和店长验证码登录、历史订单读取、图片哈希核对、描述关键词搜索、下单、演示支付和退款审批。支付和退款后分别等待 ES 搜索结果的版本及销量与商城一致，并检查 outbox 清空。成功时 JSON 包含 `application` 结果和 `cleanup_completed: true`。启动中途报错时，清理流程也按本次标签查找已创建的容器和网络，核对名称及标签后删除。小样本耗时与实测范围见 [优化计划](optimization-roadmap.md)。

## 定时与进程守护示例

这些示例**未自动安装**。替换路径、用户、日志及挂载点；备份和日志目录不可被 HTTP 下载。Linux cron 示例：

~~~cron
15 2 * * * umask 077; cd /opt/heima-mall && /opt/heima-mall/.venv/bin/python scripts/backup_recovery.py backup --destination /srv/heima-private-backups --media-root /opt/heima-mall/data/uploads --keep 14 --replica-mount /mnt/heima-backup-replica >> /var/log/heima-backup.log 2>&1
~~~

运行用户须拥有目标目录，并能安全读取配置及媒体。日志预设为 0600 并轮转。cron 不保证告警送达，须将非零退出、主/副本新鲜度和剩余容量接入实际告警渠道。文件锁会阻止同一目标的并发备份。

宿主机应用可由受限服务托管，不依赖终端窗口。以下 systemd 示例需运维另外部署，macOS 可按同样要求使用 launchd：

~~~ini
[Unit]
Description=Heima Mall application
After=network-online.target docker.service
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=heima
WorkingDirectory=/opt/heima-mall
EnvironmentFile=/etc/heima-mall/runtime.env
ExecStart=/opt/heima-mall/.venv/bin/python run.py --host 127.0.0.1 --port 8000 --workers 1
Restart=on-failure
RestartSec=5
TimeoutStopSec=45
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
~~~

环境文件由运维创建、设为 0600、不进 Git。保持 workers=1；进程守护只能处理异常退出，依赖降级与业务积压仍需探针及监控。外部待启用事项：备份账号、加密存储、异机挂载、定时任务、日志轮转、通知渠道、隔离恢复环境、业务验收及 RPO/RTO 约定。
