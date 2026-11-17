# 独立演示启动与数据说明

## 与现有主入口的关系

- 日常真实数据仍在8001：使用.env.compose、devops/compose.yaml。
- 生产性能证明用的8002已停止，保留其独立合成数据。
- 本演示使用8003：项目名enterprise-it-helpdesk-demo，数据库helpdesk_demo_portfolio，独立PostgreSQL/Redis/媒体卷，不读取桌面数据库备份。

新电脑需Git、Python3.11+和可运行Linux容器的Docker/Compose。Node/Yarn在镜像构建阶段运行，不要求宿主另装。当前机器已完成下述流程，不要再次初始化现有演示库。

## 新克隆首次启动

在仓库根目录执行：

```powershell
python devops/create_demo_env.py
docker compose --env-file .env.demo -f devops/compose.production.yaml build app
docker compose --env-file .env.demo -f devops/compose.production.yaml run --rm app python manage.py migrate --noinput
docker compose --env-file .env.demo -f devops/compose.production.yaml run --rm app python manage.py seed_enterprise_demo
docker compose --env-file .env.demo -f devops/compose.production.yaml up -d --wait app worker
```

访问 http://localhost:8003/ 。Docker不在PATH时用Docker Desktop资源目录内docker.exe绝对路径。create_demo_env拒绝覆盖已有.env.demo；已存在时跳过生成步骤，不能为重启重新生成密码。初始化命令拒绝已有账号/工单，避免重置已完成的演示进度；日常启动只执行最后一条up命令。

.env.demo的ITSERVICE_ENV_FILE指向此私有配置，Compose应用和数据库均使用同一份演示参数。文件已被Git及Docker构建上下文排除，不提交或截图其中密码。

## 账号与样本

| 账号 | 角色 | 作用 |
|---|---|---|
| demo-admin | 超级管理员 | 维护部门/设备，作为已有处理人用于交接演示 |
| demo-agent | 工作人员 | 跨部门处理、内部诊断、公开解决和报表 |
| demo-employee | 普通员工甲 | 本人设备报修、确认/重开及公开附件 |
| demo-colleague | 普通员工乙 | 同部门也不能共享工单或选择他人个人设备 |

四个账号的本机演示密码读取.env.demo中的ITSERVICE_DEMO_PASSWORD。它是新生成的随机值，与真实项目账号密码无关；只用于这套隔离演示。

预置两个部门、两个服务队列、三台设备、六张工单：未领取的笔记本故障、同事公用设备工单、已解决待确认、已关闭可重开、他人负责可接手、明确标注的SLA超时样本。已解决工单有公开处理说明和内部诊断附件各一份。SLA样本在隔离库预设过去时点，不能表述为真实历史。

## 初始化保护和通知

只有显式设置ITSERVICE_DEMO_ENABLED=1且连接PostgreSQL的helpdesk_demo_*库才允许初始化；主库即使误开标记也因名称不匹配被拒绝。要求新迁移空库，无外部Webhook；种子过程临时使用dummy邮件后端，不发送任何真实邮件。正常演示邮件为console，SLA自动调度默认关闭。

如要展示异步调度，先在私有演示配置改ITSERVICE_SLA_AUTOMATION_ENABLED=1，再执行：

```powershell
docker compose --env-file .env.demo -f devops/compose.production.yaml --profile automation up -d app worker beat
```

这样worker与beat使用同一配置及Redis。可等待扫描/派发并从日志/管理员提醒页查看；只运行一个beat，控制台成功不等于真实收件箱送达。默认关闭时的手动process_sla_reminders命令是同步演示，不能称作Celery异步执行。

## 停止与重建

```powershell
docker compose --env-file .env.demo -f devops/compose.production.yaml --profile automation stop
```

停止保留数据卷；不要用清空卷作为重启。演示修改数据会保留，初始化不是重置按钮；需要全新数据时另建独立配置/项目/库并核对目标，而不是操作8001。

## 实际验证

已按新空库完成镜像构建、迁移、种子和真实HTTP登录：管理员后台、工作人员报表可用；普通员工报表403、本人公开附件200、内部附件404。重复种子不改原数据，私有配置拒绝覆盖，误指主库拒绝。结果见[验证记录](demo-validation-20261117.json)。


在刚初始化且尚未改动预置样本的演示环境，可执行可移植HTTP角色验证：

```powershell
docker compose --env-file .env.demo -f devops/compose.production.yaml exec -T app python devops/verify_demo.py
```

验证只用于隔离demo库，不是主库健康检查；正常登录会更新演示账号登录时间，不创建新工单。已经手动改动预置标题/状态后，应结合实际演示进度判断结果，不反复初始化以掩盖差异。
