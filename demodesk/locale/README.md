# 项目中文翻译

`zh_Hans/LC_MESSAGES/django.po` 是可编辑的中文词条，`django.mo` 是运行时使用的编译结果。
此目录已通过 `LOCALE_PATHS` 配置，优先于上游语言包；没有覆盖的词条仍使用上游译文。
修改 PO 后需要重新编译 MO 并重启 Django 服务。Windows 可以使用 Git 自带的 msgfmt：

```powershell
& "D:/Program Files/Git/usr/bin/msgfmt.exe" --check --check-format -o demodesk/locale/zh_Hans/LC_MESSAGES/django.mo demodesk/locale/zh_Hans/LC_MESSAGES/django.po
```

浏览器已保存的语言选择会优先于默认语言。如需中文，请在页面语言菜单选择简体中文。
知识库、工单标题和用户回复属于数据库内容，不会被界面语言包自动翻译。
