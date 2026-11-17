# 上游功能、二次开发与证据对照

基于django-helpdesk，不把已有功能全算作本人从零实现。代码开发有AI协助；项目讲解应基于本人能理解、验证和演示的部分，不虚构企业落地或独立原创整套系统。

| 类型 | 内容 | 源码与证据 |
|---|---|---|
| 上游已有 | Django工单/队列、FollowUp/TicketChange、模板页面、知识库、邮件导入/通知、API、基础报表和看板 | [helpdesk应用](../../src/helpdesk)、[上游来源](https://github.com/django-helpdesk/django-helpdesk)、[许可证](../../LICENSE) |
| 修复/改造 | 私有评论不泄露到公开方案；普通评论不覆盖旧方案 | [update_ticket](../../src/helpdesk/update_ticket.py)、[历史保护测试](../../tests/test_resolution_history.py) |
| 修复/改造 | 提交人账号与联系邮箱分开，避免同邮箱越权 | [工单模型](../../src/helpdesk/models.py)、[提交人测试](../../tests/test_ticket_submitter.py)、[本人回复测试](../../tests/test_submitter_replies.py) |
| 新增业务 | 部门、员工资料、设备与实际请求人/创建者代报关系，设备保存前复核 | [itservice模型](../../src/itservice/models.py)、[services](../../src/itservice/services.py)、[业务测试](../../tests/test_business_workflows.py) |
| 流程改造 | 本人原因重开、直接接手原因与过期冲突、转队列/挂起、基本多入口校验 | [workflow](../../src/helpdesk/workflow.py)、[更新核心](../../src/helpdesk/update_ticket.py)、[动作测试](../../tests/test_workflow_actions.py)、[转组](../../tests/test_queue_transfer.py) |
| 新增SLA | 政策快照、首次人工公开响应、重开逐轮解决历史、超时固化 | [sla](../../src/itservice/sla.py)、[事件上下文](../../src/itservice/sla_events.py)、[SLA测试](../../tests/test_sla.py) |
| 新增异步 | 持久提醒唯一约束、事务/条件领取、有限重试、Redis/worker/beat和恢复边界 | [reminders](../../src/itservice/reminders.py)、[tasks](../../src/itservice/tasks.py)、[双连接测试](../../tests/test_postgres_reminder_claim.py) |
| 新增报表 | 基于可访问工单的运营统计，显示有效样本与分母，单项筛选与日期补齐 | [reports](../../src/itservice/reports.py)、[统计测试](../../tests/test_service_reports.py)、[统计口径](../service_reports.md) |
| 权限补强 | 受控附件下载、私有附件/密钥边界、媒体路径日志脱敏 | [media](../../src/itservice/media.py)、[测试](../../tests/test_protected_media.py) |
| 工程验证 | SQLite→PostgreSQL最终迁移、配套恢复、非root生产配置、真实HTTP初始基准 | [恢复工具](../../devops/verify_restore.py)、[生产配置](../production.md)、[性能证据](../performance/README.md) |
| 交付新增 | 隔离随机密码演示环境、拒绝主库及重复初始化、项目说明和讲解材料 | [环境生成](../../devops/create_demo_env.py)、[合成种子](../../src/itservice/management/commands/seed_enterprise_demo.py)、[启动验证](demo-validation-20261117.json) |

## 技术取舍应能解释

- 保留模板架构，不为简历堆砌Vue/FastAPI；原项目本身是Django/DRF。
- 部门与队列职责分开；当前支持人员跨部门服务，不以部门误限制运维。
- 事务行锁配合旧值校验，既防同时写入，也防旧页面覆盖新结果；不声称全部并发场景已无风险。
- ContextVar延后同一业务动作的多次save推断，保证首响/解决事件使用同一事实时刻。
- 数据库唯一性解决提醒重复建档，条件领取解决重复执行者；SMTP外部提交仍有不确定窗口，不承诺恰好一次送达。
- 普通员工能访问工单公开部分，不等于能访问所有附件或设备历史；匿名邮件能力也不是账号身份。

## 事实边界

最新已有全量809项：PostgreSQL807通过2跳过、SQLite803通过6跳过；新增演示功能另完成独立空库和真实HTTP集成验证。测试数为整个仓库累计数量，不是本次新增或本人独立编写的数量。

未发布公网、未接真实SMTP、没有真实企业用户规模。生产模板/本机HTTP验证、合成压测、真实企业上线是三件不同的事。基准是单次初始结果，不写“优化提升XX%”。
