# 架构、核心数据与权限

## 系统关系

下图表达生产模板及任务关系；当前日常8001使用开发Web，生产模板及演示在独立环境验证。TLS反向代理为后续真实部署位置，未发布公网。

```mermaid
flowchart LR
    B["浏览器：Django模板 / Bootstrap / JavaScript"] --> W["Web：Django / DRF"]
    P["可选：真实域名TLS反向代理，尚未配置"] -.-> W
    W --> DB[("PostgreSQL：业务 / SLA / 提醒")]
    W --> S["WhiteNoise：构建后的静态资源"]
    W --> A["Django附件权限检查"]
    A --> M[("私有媒体数据卷")]
    BEAT["Celery beat：周期扫描/派发"] --> R[("Redis：任务消息")]
    R --> WORKER["Celery worker"]
    WORKER --> DB
    WORKER --> E["邮件后端：当前console，可配SMTP"]
```

生产Web为Gunicorn2进程×2线程、DEBUG=False、UID10001；静态资源构建到镜像，上传内容不能作为公共静态目录直接服务。Redis不是主业务数据库。配置在[production_settings](../../demodesk/config/production_settings.py)和[Compose](../../devops/compose.production.yaml)。

## 核心ER关系

```mermaid
erDiagram
    AUTH_USER ||--o| EMPLOYEE_PROFILE : has_profile
    DEPARTMENT |o--o{ EMPLOYEE_PROFILE : current_department
    DEPARTMENT ||--o{ ASSET : manages
    AUTH_USER |o--o{ ASSET : assigned_to
    AUTH_USER |o--o{ TICKET : submitter
    AUTH_USER |o--o{ TICKET : created_by
    AUTH_USER |o--o{ TICKET : handler
    DEPARTMENT |o--o{ TICKET : requester_department_snapshot
    ASSET |o--o{ TICKET : reported_asset
    QUEUE ||--o{ TICKET : handles
    TICKET ||--o{ FOLLOWUP : updates
    FOLLOWUP ||--o{ TICKET_CHANGE : field_changes
    FOLLOWUP ||--o{ ATTACHMENT : files
    TICKET ||--o| TICKET_SLA : response_tracking
    TICKET_SLA ||--o{ SLA_CYCLE : resolution_rounds
    TICKET_SLA ||--o{ SLA_REMINDER : reminders
    SLA_CYCLE |o--o{ SLA_REMINDER : optional_resolution_cycle
    TICKET {
        int id PK
        int submitter_id FK
        int created_by_id FK
        int assigned_to_id FK
        int asset_id FK
        int requester_department_id FK
        int queue_id FK
        int status
        boolean on_hold
    }
    FOLLOWUP {
        int id PK
        int ticket_id FK
        boolean public
        text comment
    }
    SLA_CYCLE {
        int id PK
        int ticket_sla_id FK
        int number
        datetime resolution_due_at
        datetime completed_at
    }
```

SlaPolicy为按优先级的政策表，计时记录复制所用数值，不依赖政策外键回写历史。图仅画主要关系；可空历史关联、保护性删除和唯一约束以[业务模型](../../src/itservice/models.py)和[工单模型](../../src/helpdesk/models.py)为准。

## 一次状态更新

```mermaid
sequenceDiagram
    actor U as 操作者
    participant V as 表单或API入口
    participant C as update_ticket核心
    participant D as 数据库
    U->>V: POST评论 / 状态 / 旧值 / 原因 + CSRF
    V->>V: 身份与输入验证
    V->>C: 调用共用更新核心
    C->>D: 事务内锁定当前工单
    C->>C: 比对旧处理人/状态/时间，验证动作前提
    alt 过期或输入不合法
        C-->>V: 冲突/校验错误，回滚
        V-->>U: 原页集中提示并保留输入
    else 可执行
        C->>D: FollowUp / TicketChange / 当前工单 / SLA事实
        C->>C: 私有说明不复制到公开方案
        C-->>V: 更新结果
        V-->>U: 显示最新工单
    end
```

这不是所有邮件/历史入口都完全重写为同一严格状态机的声明；普通协作、直接关闭和部分原状态回退保留兼容行为。关键写操作使用POST/CSRF，不宣称全站历史GET副作用已全面清理。

## 当前角色权限

| 能力 | 超级管理员 | 工作人员 | 普通员工 | 邮件有效链接 |
|---|---|---|---|---|
| 管理部门/库存后台 | 可以 | is_staff本身不授予该权限 | 不可以 | 不可以 |
| 查看/处理工单 | 当前全部 | 当前全部，按队列授权未开启 | 本人请求的公开部分与受控回复 | 对应工单公开部分 |
| 报修设备 | 按实际请求人范围 | 本人范围或受控代报范围 | 本人设备＋本部门公用设备 | 不授予设备库访问 |
| 本人原因重开 | 本人身份满足时 | 本人身份满足时；另保留工作人员操作 | 本人已解决/关闭且填写原因 | 不授予账号专用重开 |
| 内部附件 | 按工单访问权 | 按工单访问权 | 不可以 | 不可以 |
| 服务运营报表 | 可以 | 仅可访问工单，当前为全量 | 不可以 | 不可以 |

部门=需求来源；队列=处理职责。不能因为同部门就共享别人工单。未来开启队列权限还要核查原有报表/API等全部出口，不能仅改开关就宣布全面隔离完成。

## 主要入口

| 请求 | 入口 | 说明 |
|---|---|---|
| GET | /business/assets/ | 当前账号可见设备 |
| GET | /business/assets/options/ | 按实际请求人联动，保存仍复核 |
| GET | /business/reports/service/ | 运营统计，当前权限及创建日期样本 |
| GET | /business/health/ready/ | 最小数据库就绪状态 |
| POST | /tickets/ID/reply/ | 本人公开回复 |
| POST | /tickets/ID/reopen/ | 本人原因重开 |
| POST | /tickets/ID/take/ | 领取/有原因接手 |
| POST | /tickets/ID/confirm-close/ | 本人确认关闭 |
| GET/HEAD | /media/路径 | 经过工单/公开性/知识库授权的下载 |
| REST | /api/tickets/ | DRF工单接口，保存复用业务校验 |

上游API说明见[api.rst](../api.rst)，实际路由以[urls.py](../../src/helpdesk/urls.py)为准。
