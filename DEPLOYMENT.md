# 黑马商城部署与运行

本文适用于 Linux、macOS 和 Windows 的 WSL2。推荐使用 **Python 3.12+ 在宿主机运行应用，Docker Compose v2 运行 MySQL 和 Redis**。项目自带网页，无需安装 Node.js 或单独构建前端。

## 1. 一键部署并运行

先安装 Python 3.12 或更高版本、Git、Docker 及 Docker Compose v2，并启动 Docker。Linux 需要安装 Python 的 `venv` 支持，并确保当前账号可以访问 Docker。

```bash
git clone https://github.com/kjk00/heima-mall.git
cd heima-mall
python3 scripts/deploy.py
```

如果系统的 `python3` 版本偏低，改用已安装的 `python3.12`、`python3.13` 等解释器执行最后一行。首次运行需要联网下载 Python 依赖和 Docker 镜像。

脚本依次完成：

1. 没有 `.env` 时，从 `.env.example` 创建权限为 `600` 的配置，生成随机 MySQL 密码和 JWT 密钥；已有 `.env` 原样保留。
2. 检查 Docker，创建或复用 `.venv`，安装 `requirements.txt`。
3. 启动 MySQL、Redis，等待健康检查通过，最长等待 180 秒。
4. 检查 MySQL 连接。`MYSQL_INITIALIZE_SCHEMA=1` 时创建数据库、表、触发器及演示数据；设为 `0` 时仅检查连接，启动应用也沿用已有表结构。
5. 在前台启动 FastAPI，默认监听 `127.0.0.1:8000`，固定使用一个 worker。

终端出现 `Application startup complete` 后访问：

| 用途 | 地址 |
| --- | --- |
| 商城 | <http://127.0.0.1:8000> |
| 店铺管理员登录 | <http://127.0.0.1:8000/admin/login> |
| 超级管理员登录 | <http://127.0.0.1:8000/admin/super-login> |
| 接口文档 | <http://127.0.0.1:8000/docs> |
| 存活探针 | <http://127.0.0.1:8000/livez> |
| 就绪探针 | <http://127.0.0.1:8000/readyz> |

保持终端打开，按 `Ctrl+C` 停止应用。MySQL、Redis 容器继续运行，数据保存在 `docker-data/`。一键部署默认提供商品、购物车、订单、后台管理、数据库搜索及本地图片存储；可选搜索、消息队列、MongoDB、对象存储见第 6 节。

### 已有项目或已有数据库

已有 `.env` 时，脚本使用其原配置；已导出的环境变量优先于 `.env`。本机 Docker 模式要求 `DATABASE_BACKEND=mysql`、`MYSQL_HOST=127.0.0.1` 或 `localhost`、`MYSQL_PORT=3306`、`MYSQL_USER=root`，并填写 MySQL 的实际密码。

连接已有 MySQL 或云数据库时，先配置 `.env`，再运行：

```bash
cp -n .env.example .env
chmod 600 .env
# 编辑 .env，填写已有 MySQL、Redis 等服务的真实连接信息
python3 scripts/deploy.py --existing-services
```

`--existing-services` 不操作 Docker，适用于已启动的依赖服务。已初始化的 MySQL 数据目录使用原有数据库密码，修改 `.env` 不会修改数据库账号密码；不要通过删除数据目录解决认证问题。已有数据会保留，数据库初始化可能升级表结构，升级前应先备份。

### 常用参数

```bash
python3 scripts/deploy.py --help
python3 scripts/deploy.py --port 8001
python3 scripts/deploy.py --prepare-only
python3 scripts/deploy.py --existing-services --prepare-only
```

`--prepare-only` 完成环境准备和数据库检查后退出，供进程守护程序接管启动。`--host 0.0.0.0` 可用于受控局域网访问，浏览器应填写服务器实际 IP；正式服务器使用本机监听地址并通过 HTTPS 反向代理访问。

## 2. 日常启动、停止和检查

部署完成后，日常运行可跳过安装步骤：

```bash
docker compose up -d --wait --wait-timeout 180 mysql redis
.venv/bin/python run.py --host 127.0.0.1 --port 8000 --workers 1
```

已有外部依赖服务时，只需运行第二行。macOS 也可双击根目录的 `start.command` 启动应用；该入口不会安装依赖或启动数据库容器。

在另一个终端检查：

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/livez
curl -fsS http://127.0.0.1:8000/readyz
```

`/livez` 检查应用进程响应，`/readyz` 检查数据库可访问性；它们不等于所有可选服务和交易流程均验收通过。后台“系统诊断”提供更详细的运行信息。

停止应用用 `Ctrl+C`。需要同时停止本机基础依赖时执行：

```bash
docker compose stop mysql redis
```

## 3. 创建管理员

首次运行没有预设管理员密码。先在商城注册普通账号，再在另一个终端授予权限，将示例手机号换成已注册的真实手机号：

```bash
.venv/bin/python manage_admin.py --phone 13800138000 --super-admin
```

随后访问 `/admin/super-login`，使用该账号原密码和图形验证码登录。授权会撤销已有会话，需要重新登录。

绑定店铺管理员时，使用实际店铺 ID：

```bash
.venv/bin/python manage_admin.py --phone 13800138000 --store-id 2
```

店铺管理员使用 `/admin/login`。管理员授权命令必须与运行中的应用使用相同数据库配置。

## 4. 手动部署

如需逐步安装和排错，可使用与一键脚本相同的流程。先准备好 MySQL，再执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
chmod 600 .env
```

编辑 `.env`，填写数据库连接，设置持久随机的 `AUTH_JWT_SECRET`。可使用以下命令生成密钥，再将结果保存到 `.env`：

```bash
python3 -c 'import secrets; print(secrets.token_hex(48))'
```

首次初始化及启动：

```bash
.venv/bin/python scripts/check_mysql_async.py --initialize
.venv/bin/python run.py --workers 1
```

初始化账号需要建库、建表及创建触发器等权限。正式运行可切换为具备业务表读写权限的专用账号，并在 `.env` 设置 `MYSQL_INITIALIZE_SCHEMA=0`；升级需要变更表结构时，再由管理账号执行初始化流程。

仅做本地体验也可使用 SQLite：在 `.env` 设置 `DATABASE_BACKEND=sqlite`、`DATABASE_PATH=data/mall.db`，并清空 `REDIS_URL` 和 `SESSION_REDIS_URL`，然后直接执行 `.venv/bin/python run.py`。SQLite 路径首次启动时自动初始化；MySQL 一键脚本不处理 SQLite。

## 5. 部署到正式服务器

建议先以普通服务账号将项目放到固定目录，例如 `/opt/heima-mall`，完成第 1 节的 `--prepare-only`。按实际环境配置：

```dotenv
APP_ENV=production
COOKIE_SECURE=1
TRUSTED_PROXY_NETWORKS=127.0.0.1/32,::1/128
MYSQL_INITIALIZE_SCHEMA=0
```

上面的代理地址只适用于同机反向代理。将真实域名的 HTTPS 请求转发到 `127.0.0.1:8000`，保留原始 `Host`，覆盖客户端传来的 `X-Forwarded-For` 和 `X-Forwarded-Proto`，仅信任实际代理来源。生产模式需要 HTTPS；通过 HTTP 访问时，带 Secure 标志的登录 Cookie 无法正常使用。

使用 systemd 等进程管理工具启动 `.venv/bin/python run.py --host 127.0.0.1 --port 8000 --workers 1`，设置项目工作目录、运行账号、异常退出重启和日志采集。可直接参考[故障恢复操作说明中的 systemd 配置](docs/resilience.md)。当前认证及请求限流包含进程内状态，必须保持一个 worker。

部署后检查 `/livez`、`/readyz`，并完成注册登录、商品详情、上传图片、下单、演示支付及后台退款的业务检查。短信和微信登录需要单独配置真实服务；当前支付是演示状态变更，不会发生真实扣款。

## 6. 可选服务与图片搜索

基础一键部署仅启动 MySQL、Redis。需要完整依赖栈时，先在 `.env` 设置自己的 `OSS_ACCESS_KEY`、`OSS_SECRET_KEY`，再启动已有 Compose 中的其他服务：

```bash
docker compose up -d --wait --wait-timeout 300 elasticsearch rabbitmq mongodb minio
```

按需在 `.env` 添加以下配置，其中对象存储凭据替换为前面设置的实际值：

```dotenv
ELASTICSEARCH_URL=http://127.0.0.1:9200
RABBITMQ_URL=amqp://guest:guest@127.0.0.1:5672/
MONGODB_URL=mongodb://127.0.0.1:27017
OSS_ENDPOINT=127.0.0.1:9000
OSS_ACCESS_KEY=替换为实际访问账号
OSS_SECRET_KEY=替换为实际访问密钥
OSS_BUCKET=heima-mall
OSS_SECURE=0
```

完成基础数据库初始化后，重建 Elasticsearch 索引，然后重启商城加载配置：

```bash
.venv/bin/python scripts/reindex_search.py
```

这些服务使用仓库当前镜像版本与本机回环端口配置。Linux 的 bind mount 目录需让各镜像实际运行用户可写；按镜像用户设置对应目录权限，避免对整个数据目录开放任意用户写入。已有 MinIO 数据目录使用原凭据，首次部署也应确认所用镜像可从镜像仓库拉取。

本地以图搜图需先构建图片特征索引：

```bash
.venv/bin/python scripts/rebuild_visual_index.py
```

商品图包含 SVG 时，还需安装 `CairoSVG` 与系统 Cairo 库，具体命令和环境配置见 [README 的以图搜图说明](README.md)。随后访问 `/api/search/photo/status` 确认识别模式。图片搜索不要求配置外部模型密钥。

## 7. 数据、升级与备份

| 路径 | 内容 |
| --- | --- |
| `.env` | 连接信息、持久密钥和服务配置 |
| `docker-data/` | 本机容器数据库及其他服务的持久数据 |
| `data/uploads/` | MySQL 模式下本地商品图片及对象存储恢复副本 |
| `data/private/` | 私有备份、迁移记录或账号清单 |
| `data/visual-search/` | 可重建的图片特征索引 |
| `.local/search-reindex-locks/` | 搜索维护任务互斥锁，运行中保留 |

升级前备份 MySQL、媒体文件和必要的配置，再停止应用、更新代码和依赖；按版本要求升级表结构，最后重启并检查。不要删除 `docker-data/` 或覆盖 `.env` 来“重新部署”。

数据库正在运行时，仅复制其原始数据目录不能替代一致性备份。项目提供 `scripts/backup_recovery.py` 的备份、校验、恢复演练和最新备份检查，完整流程见[备份与恢复文档](docs/resilience.md)。

## 8. 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 找不到 Docker 或无法连接守护进程 | 安装并启动 Docker，Linux 检查当前账号访问权限；已有服务使用 `--existing-services` |
| Compose 不支持 `--wait` 或 `--wait-timeout` | 更新 Docker Compose v2，或使用第 4 节手动部署并自行等待数据库就绪 |
| 创建虚拟环境失败 | 安装当前 Python 对应的 venv 支持，确认 Python 版本至少为 3.12 |
| 已有 .venv 的 Python 版本偏低或环境损坏 | 停止应用，将旧 .venv 移到项目外备份，再使用 Python 3.12+ 重跑脚本创建环境 |
| 镜像或 Python 包下载失败 | 检查网络及镜像源，然后重跑脚本；已有配置和业务数据会保留 |
| MySQL 1045 认证失败 | 检查实际账号密码、授权及环境变量；已有数据目录不会因修改 `.env` 自动更新密码 |
| 容器健康检查超时 | 运行 `docker compose ps`、`docker compose logs --tail=100 mysql redis`，检查端口、磁盘、目录权限及初始化日志 |
| 3306 或 6379 被占用 | 使用现有数据库并加 `--existing-services`，或先处理冲突服务 |
| 8000 被占用 | 使用 `python3 scripts/deploy.py --port 8001` |
| 网页打不开 | 等待应用启动完成；远程浏览器的 `127.0.0.1` 指浏览器本机，服务器应通过正确 IP 或 HTTPS 域名访问 |
| 登录后没有管理员权限 | 在同一数据库注册账号并执行第 3 节授权，然后重新登录 |
| 生产环境登录状态无法保持 | 检查 HTTPS、Secure Cookie、代理头和 `TRUSTED_PROXY_NETWORKS` 配置 |

发布前自动回归需要安装 `requirements-dev.txt`，然后运行 `.venv/bin/python scripts/release_check.py`。这一步用于验证代码；它不会替代部署后的实际服务与业务验收。
