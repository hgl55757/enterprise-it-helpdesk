# HTTP性能初始基准

证据：baseline-20261117.json，2026-11-17 07:40 UTC（北京时间15:40）。这些是实际测量结果，不是目标值。

## 条件

- CPU：Intel Core i7-13650HX，容器可见20个逻辑CPU；WSL2 Linux可见内存7934532kB，约7.57GiB。容器未单独设置CPU/内存配额，同机仍有其他开发服务，非独占硬件。
- Python3.11.18、Django5.2.18、PostgreSQL17.12；Gunicorn 2进程，每进程2线程；DEBUG=False，非root UID10001。
- 独立合成库：初始5000张工单、10000条处理记录、5000条首响记录、5000个解决轮次、4队列，创建日期分布约90天。没有使用真实业务记录。
- 4个并发HTTP客户端，每接口先预热3次，再记录40次，共160次计入测量；顺序测四类接口。P95取排序后第ceil(n*0.95)个样本。
- 创建接口实际执行正常业务创建，每次生成工单及处理记录；含预热共增加43张，结束5043张工单、10043条处理记录。后续重跑会改变样本量，脚本记录真实起止数量。
- Docker容器内网HTTP；包含HTTP、会话、权限、模板/序列化和数据库时间，不包含WAN、浏览器渲染、用户终端或TLS握手延迟。

HTTP报表使用默认最近30天的创建日期窗口，因此只统计90天合成数据中的对应部分；单独的SQL查询次数验证对全部可访问工单运行，不能与HTTP采样范围混为一项。

## 实测

| 接口 | 方法 | P50毫秒 | P95毫秒 | 请求/秒 | 错误 |
|---|---|---:|---:|---:|---:|
| 工单列表数据（25条） | GET | 116.02 | 230.44 | 26.73 | 0 |
| 工单详情 | GET | 64.4 | 101.24 | 53.55 | 0 |
| 服务运营报表 | GET | 29.65 | 33.95 | 129.86 | 0 |
| 创建工单API | POST | 47.95 | 94.92 | 67.08 | 0 |

报表统计服务6次聚合/分组查询；本次单独捕获含一次获取用户的查询，共7次。固定查询数不等于恒定执行时间。列表数据请求真实返回25条JSON，不能以空HTML外壳的耗时代替列表性能。

## 复现

按docs/production.md启动独立生产配置，专用空库名必须以helpdesk_benchmark_开头，并在私有配置中显式设置ITSERVICE_BENCHMARK_ENABLED=1、关闭SLA自动调度。普通业务库会被脚本拒绝。

```powershell
docker compose --env-file .env.production -f devops/compose.production.yaml exec -T app python devops/benchmark.py seed --tickets 5000
docker compose --env-file .env.production -f devops/compose.production.yaml exec -T app python devops/benchmark.py run --tickets 5000 --requests 40 --concurrency 4
```

seed仅允许新迁移的空库；不能在已有样本上重复造数。临时基准账号随机密码仅写容器/tmp、权限600，不打印、不提交。run只允许本机/容器内目标，既测读请求，也会在基准库创建新工单，不能对主库执行。JSON结果保存在容器/tmp/benchmark-result.json。

这是单次初始基准，没有优化前后对照，不声明最大并发、线上SLA或企业真实使用规模。可以在简历讲述测试方法和条件，不脱离5000样本/4并发条件引用吞吐数字。本机验证项目现已停止，保留卷供复现，不占用主入口8001。
