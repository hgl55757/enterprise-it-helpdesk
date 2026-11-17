# Docker 开发环境与迁移演练

**本机状态（2026-11-17）：已在暂停旧入口写入后完成最终迁移，8001现为PostgreSQL主入口，自动化开关已启用。旧SQLite保留但不再写入。示例默认关闭自动化，供新环境安全初始化。**

当前是本机开发配置，不是生产部署。默认 `manage.py runserver` 仍使用 SQLite；Compose 显式选择 `demodesk.config.runtime_settings`，使用独立 PostgreSQL。正式切换前，暂停旧入口写入、重新备份并导入新的空库，不把旧快照当作最新数据。

| 服务 | 本机入口 | 用途 |
|---|---|---|
| app | http://localhost:8001/ | PostgreSQL 网页（本机已切换为主入口） |
| postgres | 127.0.0.1:15432 | 工单及业务数据 |
| redis | 127.0.0.1:16379 | Celery 消息与临时结果 |
| worker | 无网页 | 执行异步任务 |
| beat | 无网页，默认不启动 | 定期发送扫描/派发任务 |

旧项目的 Redis 6379 不参与此配置。容器内部数据库/Redis 仍用 5432/6379，通过服务名通信。数据库、Redis、媒体和调度状态分别保存到命名卷；普通停止/重启保留数据，不要执行 `down -v` 清除这些卷。

## 首次准备与启动

在项目根目录执行。已有 `.env.compose` 时不要覆盖；本机已经生成私有随机配置。新电脑先复制示例，再将两个占位密码改成独立随机值，不提交此文件：

```powershell
Copy-Item devops/compose.env.example .env.compose
```

```powershell
docker compose --env-file .env.compose -f devops/compose.yaml build app
docker compose --env-file .env.compose -f devops/compose.yaml up -d postgres redis
docker compose --env-file .env.compose -f devops/compose.yaml run --rm app python manage.py migrate --noinput
docker compose --env-file .env.compose -f devops/compose.yaml --profile runtime up -d app worker
```

首次空库可执行 `run --rm app python manage.py createsuperuser` 创建账号；导入旧库时保留旧账号，不重新创建。网页端口 8001，演练与原 SQLite 的登录 cookie 分开。源代码只读挂载，附件使用 `/data/media` 卷。改 Python 代码后需要重启 app/worker；更改依赖后需 build 并重新 up。

```powershell
docker compose --env-file .env.compose -f devops/compose.yaml ps
docker compose --env-file .env.compose -f devops/compose.yaml logs --tail 50 app worker
docker compose --env-file .env.compose -f devops/compose.yaml stop
```

## SQLite 快照迁移

先暂停源库写入，用 Python sqlite3.Connection.backup 获取一致性备份，保留原文件。将备份路径传给工具，而非运行中的原库：

```powershell
.\.venv\Scripts\python.exe -X utf8 devops/snapshot.py export --sqlite <备份文件绝对路径> --manifest devops/migration-data/manifest.json --output devops/migration-data/snapshot.json
```

`migration-data` 目录需事先创建。导出含密码哈希、邮箱和访问密钥，已在 Git/Docker 排除，不分享、不提交。目标必须是新的空业务库，先 migrate，再导入；不要在已有业务库中反复导入：

```powershell
docker compose --env-file .env.compose -f devops/compose.yaml run --rm app python manage.py loaddata devops/migration-data/snapshot.json
docker compose --env-file .env.compose -f devops/compose.yaml run --rm app python devops/snapshot.py verify --manifest devops/migration-data/manifest.json
docker compose --env-file .env.compose -f devops/compose.yaml run --rm app python devops/check_media.py
```

校验比较各模型行数与内容摘要；默认权限按自然键恢复，会话不迁移，需重新登录。媒体工具复制并核对原 `demodesk/media` 内容和数据库附件关联。演练副本写入不会同步回 SQLite，正式切换需要重新获取最终备份。

## 异步任务与开关

`.env.compose` 默认 `ITSERVICE_SLA_AUTOMATION_ENABLED=0`，worker 可启动，但业务定时扫描不运行。确认只有一个有效业务库后，才改为 `1`，可选填写逗号分隔的 `ITSERVICE_SLA_MANAGER_EMAILS`，重新创建运行服务并启动一个 beat：

```powershell
docker compose --env-file .env.compose -f devops/compose.yaml --profile runtime --profile automation up -d app worker beat
```

beat 每 60 秒调度扫描、每 30 秒调度派发，worker 执行。当前邮箱后端固定为控制台，接受发送仅表示输出日志，不能称真实邮件送达。SLA 去重、领取和有限重试仍由数据库记录保证；SMTP 接受后进程崩溃的模糊结果仍须人工核查，不承诺邮件恰好送达一次。

## 验证与已完成证据

```powershell
docker compose --env-file .env.compose -f devops/compose.yaml run --rm app python -m django test tests --settings=devops.postgres_test_settings --verbosity=1
```

测试使用独立 `test_helpdesk`，不是业务库。新增真实 PostgreSQL 双线程领取测试，覆盖只能一个派发者领取同条提醒。原邮件 EML 夹具含固定编号，测试显式恢复相关序列前提，不改变生产编号规则。

`verify_async.py` 仅允许 `helpdesk_async_proof` 独立库和 `helpdesk-proof` 队列，在其新空库完成迁移后运行；需同配置 worker。已实际验证真实 Redis 传输、worker 消费、重复扫描/派发去重、缺收件人失败后修复重试，以及 beat 周期触发。此脚本会创建演练数据，不能在业务库运行或直接重复运行。

2026-11-17：SQLite 一致性备份已导入 PostgreSQL 演练库，32 个模型摘要一致、3 个媒体文件校验通过。随后经用户允许暂停写入，已以最终备份迁入新库并将本机主入口切换为8001；启用worker及一个beat。原SQLite和演练库保留，新数据不反向同步。已生成新库首份pg_dump并检查目录可读，完整恢复演练仍待执行。生产 WSGI/ASGI、DEBUG=0、媒体授权、真实 SMTP、备份恢复演练和报表仍在后续阶段。


## 切换后的实际提醒记录

首次周期扫描找到11号工单超时，但其尚未分派处理人，负责人提醒邮箱配置也为空，因此提醒按设计记录为失败并有限重试。这是已知数据/收件人配置问题，数据库迁移和任务执行正常；没有擅自修改处理人或填写负责人邮箱。后续给工单分派具备有效邮箱的工作人员，或明确配置负责人收件人；若已用尽自动重试，管理员核对后手动重新排队。当前邮件后端仍为控制台。


## 隔离恢复演练（已实际执行）

新增 `devops/verify_restore.py`。从主机使用项目Python运行，要求传入同一备份时刻的pg_dump、媒体目录和模型摘要文件：

```powershell
.\.venv\Scripts\python.exe -X utf8 devops/verify_restore.py --dump "<备份.dump的绝对路径>" --media "<配套媒体目录绝对路径>" --manifest "<配套manifest.json绝对路径>"
```

Docker不在PATH时用 `--docker "<docker.exe绝对路径>"`。本机安装位置为用户目录 `AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe`。

工具仅创建随机名称的 `helpdesk_restore_*` 临时库与独立媒体卷，用pg_restore真实恢复，禁用该次进程的业务自动任务，再验证模型内容摘要与全部附件引用。最后清理本次创建的临时资源，不修改主库、不挂载主媒体卷作为恢复目标。输入是可信的本人备份，不把任意来源SQL导入本机。

已使用切换时的配套备份完整演练：32类模型摘要及3个媒体文件一致，临时库/卷已清理。此结果证明该份备份可恢复；未来新增数据须重新制作配套备份。自动定期备份、持续恢复演练、生产配置与性能测试尚未完成。

## 服务运营报表

工作人员侧栏“服务运营报表”，地址 `/business/reports/service/`；原有“报表”页面也有入口。默认最近30个自然日，按工单创建时间选样本，日期含起止日。详细口径见 `docs/service_reports.md`。页面只读，无新增数据库迁移。


## 独立生产配置与性能验证

新增docs/production.md、Dockerfile.production、compose.production.yaml和production.env.example。生产镜像无宿主源码挂载，自动构建前端静态资源，使用Gunicorn/WhiteNoise与受控媒体下载；仍保留开发入口8001。独立验证项目使用8002和专用合成库，现已停止，未改动主业务记录。性能初始基准及条件见docs/performance/README.md。真实域名/TLS、SMTP和定期备份策略须在真实部署时配置，不能将本机验证表述为公网已上线。
