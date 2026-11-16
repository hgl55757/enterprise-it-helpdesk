# 企业 IT 运维工单系统

基于 [django-helpdesk](https://github.com/django-helpdesk/django-helpdesk) 改造的 Python 学习与企业工单实践项目。

已完成账号提交人关联、私有评论保护、提交人回复、分派资格校验、附件错误清理及领取/关闭的 POST 保护。企业扩展 `itservice` 提供部门、员工资料、设备档案、设备报修选择、工作人员代报和按工单权限过滤的维修历史。

新功能不会替旧工单猜测设备、部门或创建者。现有工作人员协作与合法跨组分派继续保留；账号提交人直接重开、直接接手交接校验和基本状态/依赖校验已落地；剩余流程约束及 SLA 等仍按开发路线推进，不能将已有测试通过视为全部业务功能已完成。

## 本地运行

在项目根目录使用 PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
corepack.cmd yarn install
.\.venv\Scripts\python.exe build_static.py
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver localhost:8000
```

已有虚拟环境及数据库时，无需重复初始化。演示默认使用 SQLite，后续计划引入 PostgreSQL 等企业场景所需组件。

中文翻译维护说明见 `demodesk/locale/README.md`；原项目完整说明见 `README.rst`。

## 企业资料与设备

本仓库的 `INSTALLED_APPS` 必须同时注册 `helpdesk` 和 `itservice.apps.ITServiceConfig`；本地、测试及 Docker 示例已同步。企业模型独立于上游，用户界面继续沿用 Django 模板。

1. 使用系统管理员登录，从侧栏“设备与报修”进入维护入口，依次建立业务部门、员工资料和设备。
2. 员工创建工单时，可选本人设备、本部门公用设备；不选设备仍可报修。
3. 工作人员创建工单时，可明确选择“实际请求人（代报对象）”；系统记录该请求人、实际创建者及请求人部门快照。请单独核对通知邮箱。
4. 设备维修历史只显示当前账号有权访问的工单。设备部门与 IT 支持队列不等同，不能据此浏览他人报修记录。
5. 旧工单的新增字段为空，新迁移不创建演示资产、不回填未经核实的历史关系。管理员仅查看来源快照；现有工单的请求人/设备纠错暂不通过普通编辑或 API 开放。

业务扩展回归测试：

```powershell
.\.venv\Scripts\python.exe -X utf8 quicktest.py tests.test_business_models tests.test_business_workflows -v 2
```

## 工单动作

已解决或已关闭工单的账号提交人可填写原因直接重开。有效邮件密钥不授予这个账号专用动作；原查看和确认关闭能力保留。

工作人员直接接手他人负责的工单时，需提供交接原因及预期旧处理人。页面已携带旧值，API 使用只写参数 `handoff_reason` 和 `expected_owner`；已被别人修改的工单返回冲突提示。批量接手已经分派给他人的工单需改为逐张操作。普通转派和取消分派仍保留原能力，不声称所有分派变更都强制原因。

基本状态校验在核心、API、详情、批量关闭和看板中复用；不硬化全部页面 FLOW 选项。工作人员普通同状态评论不会覆盖旧解决方案。更多接口约定见 `docs/api.rst`。

动作回归测试：

```powershell
.\.venv\Scripts\python.exe -X utf8 quicktest.py tests.test_workflow_actions tests.test_workflow_entrypoints tests.test_workflow_races -v 2
```

## 版本控制

- `origin`：本项目的个人私有 GitHub 仓库。
- `upstream`：原始 django-helpdesk 仓库。
- 本地数据库、上传文件、虚拟环境、前端依赖及本地环境变量文件不提交。
- 修复问题时先建立分支，再提交独立修改，便于对照和回退。

## 来源与许可

本项目保留上游提交历史、版权声明与 `LICENSE`，核心功能来源于 django-helpdesk；个人贡献和后续业务改造通过新增提交记录。
