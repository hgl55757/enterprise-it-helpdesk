企业 IT 服务台与运维工单系统
============================================================

基于 django-helpdesk 二次开发，模拟企业内部 IT 支持：员工设备报修、工作人员代报、处理与交接、服务时限、提醒、运营统计和受控附件下载。
保留原项目的模板架构、知识库、邮件和 API 能力；不是全部从零实现，也没有真实企业落地或公网用户规模。

文档入口
------------------------------------------------------------

* `交付材料总览 <docs/portfolio/README.md>`_：启动、架构/ER、权限、贡献、演示和简历准备。
* `独立演示启动 <docs/portfolio/demo-setup.md>`_：全新合成数据，不使用真实数据库备份。
* `上游与改造对照 <docs/portfolio/contributions.md>`_、`3至5分钟演示 <docs/portfolio/demo-script.md>`_。
* `报表口径 <docs/service_reports.md>`_、`生产配置 <docs/production.md>`_、`性能证据 <docs/performance/README.md>`_。
* `开发配置与迁移恢复 <devops/README.md>`_、`上游通用文档 <docs/index.rst>`_。

主要功能与边界
------------------------------------------------------------

* 提交人账号、创建者、处理人与通知邮箱分离，避免相同邮箱取得别人工单。
* 部门/员工资料/设备与受控代报：本人个人设备加本部门公用设备，代报以实际请求人范围校验。
* 原因重开、直接接手冲突校验、转队列/挂起、解决说明与历史字段保护。
* 首响及逐轮解决 SLA、政策快照、持久提醒去重/条件领取/有限重试，Redis/Celery 周期执行。
* 服务运营报表显示有效样本和超时分母，附件下载检查工单访问权与处理记录公开性。
* PostgreSQL 迁移及配套恢复、Gunicorn/WhiteNoise 独立生产模板、真实 HTTP 初始基准。

角色为超级管理员、工作人员、普通员工。部门记录需求来源，队列划分处理职责；当前工作人员按全公司支持配置运行，未启用按队列授权。普通员工不因同部门看到别人的工单。

技术栈
------------------------------------------------------------

Python / Django / Django REST framework / Django 模板与 Bootstrap、JavaScript /
PostgreSQL / Redis / Celery / Docker Compose / Gunicorn / WhiteNoise。

镜像固定 Django 5.2.18，前端按 yarn.lock 构建；本机验证不要求安装 Node。默认日常 8001 为开发环境，生产模板验证不等于已发布公网。

新环境快速演示
------------------------------------------------------------

需要 Python 3.11+ 和可运行 Linux 容器的 Docker/Compose。在仓库根目录执行：

.. code-block:: powershell

   python devops/create_demo_env.py
   docker compose --env-file .env.demo -f devops/compose.production.yaml build app
   docker compose --env-file .env.demo -f devops/compose.production.yaml run --rm app python manage.py migrate --noinput
   docker compose --env-file .env.demo -f devops/compose.production.yaml run --rm app python manage.py seed_enterprise_demo
   docker compose --env-file .env.demo -f devops/compose.production.yaml up -d --wait app worker

访问 http://localhost:8003/ 。账号为 demo-admin、demo-agent、demo-employee、demo-colleague；随机演示密码在本机忽略文件 .env.demo 的 ITSERVICE_DEMO_PASSWORD 中，不打印、不提交。
现有 .env.demo 不覆盖，已有演示库不重复初始化；再次启动仅执行最后一条 up 命令。只在独立新空库造数，拒绝主库或已有账号/工单，完整说明见演示文档。

本机已有真实项目仍使用 .env.compose 和 8001。不要以演示数据或旧 SQLite 覆盖现有 PostgreSQL。数据库、备份、媒体、密码哈希、工单访问密钥及私有配置不上传到 Git。

验证证据
------------------------------------------------------------

既有全量回归共 809 项：PostgreSQL 807 通过、2 跳过；SQLite 803 通过、6 跳过。
独立演示另完成真实空库和 HTTP 集成验证，检查登录、报表/附件权限、拒绝重复初始化及主库保护。

性能初始基准为 5000 张合成工单、10000 条处理记录、4 并发，每接口 40 次正式采样，四接口均无错误；报表 P95 约 34ms。
仅为本机 Docker 内网的特定条件，不是优化提升百分比或线上容量。原始结果和硬件条件在性能文档中。

公网 TLS、真实 SMTP 和定期备份运行计划尚未接入。当前邮件默认控制台，不代表收件箱送达。
最新远程 CI 请查看 `本仓库 Actions <https://github.com/hgl55757/enterprise-it-helpdesk/actions>`_，本地通过不等于新提交已在远程通过。

来源与许可证
------------------------------------------------------------

上游：`django-helpdesk <https://github.com/django-helpdesk/django-helpdesk>`_。
本项目保留原源码版权及 BSD-3-Clause 许可证，详见 `LICENSE <LICENSE>`_；上游作者不因此为本二次开发背书。

Copyright 2009-2026 Ross Poulton and django-helpdesk contributors. All Rights Reserved.
See LICENSE for details.
