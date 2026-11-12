# 企业 IT 运维工单系统

基于 [django-helpdesk](https://github.com/django-helpdesk/django-helpdesk) 改造的 Python 学习与企业工单实践项目。

当前版本作为开始业务修复前的基线，已完成本地运行、中文界面补充、中文代码注释和 Windows 静态资源构建脚本。工单权限、提交人关联及私有评论可见性等问题仍需按开发路线逐项改进；此版本不表示这些问题已经修复。

## 本地运行

在项目根目录使用 PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
corepack.cmd yarn install
.\.venv\Scripts\python.exe build_static.py
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver 8080
```

已有虚拟环境及数据库时，无需重复初始化。演示默认使用 SQLite，后续计划引入 PostgreSQL 等企业场景所需组件。

中文翻译维护说明见 `demodesk/locale/README.md`；原项目完整说明见 `README.rst`。

## 版本控制

- `origin`：本项目的个人私有 GitHub 仓库。
- `upstream`：原始 django-helpdesk 仓库。
- 本地数据库、上传文件、虚拟环境、前端依赖及本地环境变量文件不提交。
- 修复问题时先建立分支，再提交独立修改，便于对照和回退。

## 来源与许可

本项目保留上游提交历史、版权声明与 `LICENSE`，核心功能来源于 django-helpdesk；个人贡献和后续业务改造通过新增提交记录。
