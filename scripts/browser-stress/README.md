# 浏览器手工压测素材

frontend_stability_5000.html 与 .js 从生产 app/static/ 移入此目录。正常启动的两个 HTTP 后端都不再通过 /static/frontend_stability_5000.* 提供它们。

这些文件仅保留为本地实验素材：请求路径相对于当前页面来源，需在明确配置的隔离测试站点上人工部署同源页面后使用；直接从 file:// 打开或放在另一个端口不会自动获得商城的同源权限。不要重新复制到生产静态目录。

自动化验收优先使用 scripts/test_javascript.py --browser；负载验证使用 README 中使用临时数据库的正式压测脚本。
