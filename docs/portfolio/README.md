# 企业版交付材料

本项目基于django-helpdesk二次开发，模拟企业内部IT支持。核心角色仍为超级管理员、工作人员、普通员工；技术栈为Django/DRF、模板前端、PostgreSQL、Redis/Celery和Docker。没有真实企业用户或公网落地经历。

| 材料 | 主要内容 |
|---|---|
| [启动与合成演示数据](demo-setup.md) | 新环境复现、随机演示密码、独立数据库/卷和安全限制 |
| [架构、数据与权限](architecture.md) | 系统图、ER图、处理链、关键接口及角色权限矩阵 |
| [改造与贡献对照](contributions.md) | 上游已有/修复/新增，附源码、测试及证据入口 |
| [3至5分钟演示脚本](demo-script.md) | 讲解顺序、预置工单、角色切换与异常说明 |
| [交付状态](delivery-status.md) | 实际完成、已知限制、后续部署资源与Git要求 |

详细配置沿用[生产说明](../production.md)、[报表口径](../service_reports.md)、[性能证据](../performance/README.md)、[迁移恢复说明](../../devops/README.md)。许可证保留在[LICENSE](../../LICENSE)，上游文档从[docs/index.rst](../index.rst)进入。

演示资料不包含真实数据库、密码哈希、工单访问密钥、私人邮箱或现有账号密码。所有演示账号以demo-开头、邮箱使用example.invalid，密码由本机生成后保存在忽略文件.env.demo内，不打印到日志或写入提交。
