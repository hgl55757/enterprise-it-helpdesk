# 生产运行配置与本机验证

## 当前状态

日常入口仍是 http://localhost:8001/ ，使用原开发Compose和真实项目数据库。本轮在独立Docker项目enterprise-it-helpdesk-proof完成Gunicorn生产配置验证与合成性能测试，使用独立数据库、Redis、媒体卷和8002端口；验证后已停止。不要将8002的模拟工单当作你的真实数据。

“生产配置验证通过”指DEBUG=False、Gunicorn、静态资源、非root、受控媒体、任务消费、探针及HTTP请求已实际运行；不表示已发布公网。当前没有服务器、真实域名证书或SMTP账户。日常开发主入口仍用开发服务器，源码修改后重启即可；生产镜像不挂载宿主源码，修改后必须重新构建。

## 新环境启动

已有.env.production时不要覆盖；本机此文件是隔离演练专用。新环境复制devops/production.env.example为.env.production，配置独立随机数据库密码、至少50字符随机Django密钥、明确的ALLOWED_HOSTS。示例占位密钥被拒绝。私有配置已排除Git和Docker镜像。

```powershell
docker compose --env-file .env.production -f devops/compose.production.yaml build app
docker compose --env-file .env.production -f devops/compose.production.yaml run --rm app python manage.py migrate --noinput
docker compose --env-file .env.production -f devops/compose.production.yaml run --rm app python manage.py createsuperuser
docker compose --env-file .env.production -f devops/compose.production.yaml up -d --wait app worker
```

这是新库初始化，不是把旧SQLite再次导入主库。迁移既有数据使用devops/README.md中的备份/校验流程，不能对有新业务数据的库反复loaddata。容器可执行文件不在PATH时使用Docker Desktop资源目录下docker.exe的绝对路径。

- 镜像构建阶段根据yarn.lock安装前端依赖并生成vendor资源，再运行collectstatic。即便宿主没有node_modules或编译后的vendor，也能构建；运行镜像不包含Node、私有环境、SQLite、迁移快照或Git目录。
- Gunicorn默认2个gthread工作进程、每进程2线程，超时60秒、优雅退出30秒、定期回收进程。可用WEB_WORKERS/WEB_THREADS调整，先测量再扩大。
- 应用与worker以UID10001运行，初始化服务只处理本项目数据卷目录属主。数据库/Redis不映射宿主端口，Web仅映射127.0.0.1，提供给受控反向代理。
- /business/health/ready/仅返回ready布尔值，数据库失败时503，不暴露连接细节；此最小探针免HTTPS重定向。ALLOWED_HOSTS应保留127.0.0.1供本机探针使用。

## 静态资源与附件

WhiteNoise只提供构建后的静态资源，用户附件由Django按工单权限下载，不能另外用Nginx公开alias整个/media/目录。[WhiteNoise说明](https://whitenoise.readthedocs.io/en/stable/django.html)、[Django部署清单](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)。

- 有工单访问权的工作人员可下载其内部/公开附件；普通请求人只能下载本人工单公开记录的附件。
- 有效邮件邮箱+密钥仍可免登录下载该工单公开附件，不能查看私有附件；公开页面自动保留现有凭据，不生成额外权限。
- 知识库附件沿用分类访问和文章启用规则；未登记文件、猜路径、越权、缺失文件统一404。
- 下载用FileResponse流式返回，强制附件/octet-stream、nosniff、private/no-store，避免将上传内容作为可执行HTML直接打开。原HTML清理预览仍为独立工作人员入口。
- 访问日志不记录查询串和Cookie，媒体存储路径中也含旧工单密钥，因此统一记录为/media/[protected]。已通过真实Gunicorn请求验证，不只是检查日志格式字符串。
- 当前8001运行配置同样启用媒体权限检查，原默认SQLite配置保持旧开发行为，不再作为主入口。

## HTTPS与邮件

正式域名由受控反向代理终止TLS，覆盖客户端提供的X-Forwarded-Proto，只转发到loopback Web端口。配置DJANGO_ALLOWED_HOSTS（域名和127.0.0.1）、DJANGO_CSRF_TRUSTED_ORIGINS及DJANGO_HTTPS=1。默认安全Cookie和HTTPS重定向已开启；只有本机HTTP演练才显式使用DJANGO_HTTPS=0。

当前本机HTTP演练运行check --deploy会有4条提示（HSTS、HTTPS重定向、两种安全Cookie）。仅以HTTPS=1验证配置时剩HSTS一条。HSTS须待真实域名/TLS及子域名范围确认后设置，不为通过检查擅自启用preload。[Django部署建议](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)。

邮件默认控制台，未发送真实邮件。需要真实SMTP时设置DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend及SMTP_HOST/PORT/USER/PASSWORD、DJANGO_FROM_EMAIL。TLS与SSL不能同时开启。负责人收件人显式填写ITSERVICE_SLA_MANAGER_EMAILS，不能把提交人邮箱自动当升级负责人。

确认一个有效业务库后启用SLA开关、仅运行一个beat：

```powershell
docker compose --env-file .env.production -f devops/compose.production.yaml --profile automation up -d app worker beat
```

## 运维与验证

```powershell
docker compose --env-file .env.production -f devops/compose.production.yaml ps
docker compose --env-file .env.production -f devops/compose.production.yaml logs --tail 50 app worker
docker compose --env-file .env.production -f devops/compose.production.yaml exec -T app python manage.py check --deploy
docker compose --env-file .env.production -f devops/compose.production.yaml --profile automation stop
```

停止保留卷；不要用down -v当作重启。备份数据库与媒体须配套，恢复到独立库核对后再安排主库切换，见devops/verify_restore.py。当前已实际完成32模型/3附件的隔离恢复。HTTPS、外部邮件和定期备份运行计划仍须按真实部署资源确认，不宣称已在线验证。

本轮验证：15项新增媒体/探针/日志回归；全量809项，PostgreSQL807通过2跳过、SQLite803通过6跳过。生产镜像构建、独立空库迁移、非root、真实worker消费、健康探针、静态资源、登录、公开密钥边界、私有下载和四接口HTTP基准已验证。性能详见docs/performance/README.md。
