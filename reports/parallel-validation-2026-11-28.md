# 图片修复与登录测试、审查集成验收

本文为登录问题修复前的集成快照；后续登录修复与最新全量结果见[登录修复记录](login-fixes-2026-11-29.md)。

日期：2026-11-28。三个既有子代理分别完成图片审查问题修复、登录独立测试、登录只读代码审查；主代理检查改动并运行合并后的全项目回归。

## 结果

| 范围 | 结果 | 状态 |
| --- | --- | --- |
| 图片修复 | 原 1 项 P1、4 项 P2 及透明背景一致性建议已处理；补充旧目录快照不可覆盖新索引的版本保护 | 已修复，需重建 v3 索引后部署 |
| 图片专项 | 126 passed、101 subtests passed；其中新增 21 项回归、10 个子测试 | 专项通过 |
| 登录新增测试 | 35 项 Python 用例：32 passed、3 strict xfailed、70 subtests passed；完整脚本正常场景 8 个，已包含在 Python 结果内 | 两项已知问题仍未修复 |
| 主代理认证组合复核 | 65 passed、3 xfailed、76 subtests passed | 与独立测试及审查一致 |
| 主代理全项目回归 | 426 passed、28 skipped、3 xfailed、202 subtests passed；58.12 秒 | 无非预期失败，不能据此宣称登录安全验收通过 |

全项目命令：

```bash
MYSQL_TESTS=0 MYSQL_ASYNC_TESTS=0 MYSQL_AUTH_TESTS=0 MONGODB_TESTS=0 SEARCH_INTEGRATION_TESTS=0 PRODUCT_SERVICES_TESTS=0 REDIS_TEST_URL= .venv/bin/python -m pytest -q
```

28 项跳过包括按开关关闭的外部服务集成场景，不计为通过。本次没有重复执行真实 MySQL、MongoDB、Redis 或搜索服务联调。唯一警告为既有 Starlette TestClient/httpx 弃用提示。另通过 `git diff --check`、认证前端与新增 Node 测试脚本语法检查；Python 图片目标文件编译检查由图片修复代理完成。

## 登录待修复项

- AUTH-P1-001：未验证手机号的密码预注册账号会被首次短信登录自动复用，预注册者的旧 legacy 会话与已知密码仍有效。WSGI 和 FastAPI 两后端的安全期望测试分别严格标记 xfail；取消标记复现时均在最终安全断言失败，前置注册、短信验证及图形验证码步骤成功。
- AUTH-P2-002：受保护请求 401 后，refresh 网络拒绝跳过前端用户、购物车等旧状态清理。完整页面脚本 harness 保留对应严格预期失败；普通 refresh HTTP 失败清理用例通过。此问题不代表服务端继续授权。

本轮登录任务为测试与代码审查，未修改认证运行代码；`docs/LOGIN_MVP.md` 已同步当前风险。三个 xfail 对应上述两项缺陷，未计入 passed；后续修复后应移除对应标记并让安全断言通过。

## 图片部署与验证边界

透明背景特征改为白底一致处理，manifest 升级至 v3，算法标识 `pHash-color-layout-edge-white-v2`。部署时必须成功执行：

```bash
.venv/bin/python scripts/rebuild_visual_index.py
```

旧 v2 索引不会被新代码当作兼容索引使用。本轮仅用临时索引验证重建、缺图恢复、原子发布失败保留及版本竞争，未重建真实索引、迁移真实商城库或重启商城服务。

全部认证新测试使用隔离 SQLite 和受控供应商；未验证真实短信投递、微信扫码、浏览器原生 Cookie/渲染或生产 HTTPS。图片功能仍为手工特征相似检索，未进行真实照片语义准确率验收；并发容量为进程内上限。

## 分项交付

- [图片修复与回归报告](photo-search-fixes-2026-11-28.md)
- [登录独立测试报告](login-independent-test-2026-11-28.md)
- [登录代码审查报告](login-code-review-2026-11-28.md)
