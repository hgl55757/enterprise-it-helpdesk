"""
用 Bootstrap 5 标记渲染表单，替代 django-bootstrap4-form。旧包生成 form-group、control-label、has-error、checkbox 等 Bootstrap 3 类，与项目的 Bootstrap 5 不兼容，导致间距和复选框、单选框样式丢失。
模板用法：
{% load bootstrap5_form %}
{% bootstrap5_form form %}
"""

from django import forms
from django.template import Library

register = Library()

# Bootstrap 5 的不同控件需要不同类。模板通过 {{ field }} 渲染时属性已解析，因此应在这里预先设置。
SELECT_CLASS = "form-select"
CHECK_CLASS = "form-check-input"
CONTROL_CLASS = "form-control"

# 控件类型类只能保留一个：form-control 的 width:100% 会把复选框拉宽。根据实际控件类型替换其他类型类，避免 forms.py 中错误的类进入 HTML。
FAMILY_CLASSES = frozenset({SELECT_CLASS, CHECK_CLASS, CONTROL_CLASS})

# 这是 Bootstrap 4 的类名，在 Bootstrap 5 中无效；文件输入使用普通 form-control。
OBSOLETE_CLASSES = {"form-control-file"}


def widget_class(widget):
    """
    返回该控件类型所需的 Bootstrap 5 类；无需更改时返回 None。
    """
    if isinstance(widget, (forms.HiddenInput, forms.MultipleHiddenInput)):
        return None
    if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
        return CHECK_CLASS
    if isinstance(widget, forms.CheckboxSelectMultiple):
        return CHECK_CLASS
    if isinstance(widget, forms.Select):
        return SELECT_CLASS
    return CONTROL_CLASS


def apply_classes(form):
    """
    为各控件配置对应的 Bootstrap 5 类型类。保留 forms.py 中的尺寸及 date-field 等行为类；互斥的控件类型类则替换，不累加。对同一表单重复执行是安全的。
    """
    for name, field in form.fields.items():
        wanted = widget_class(field.widget)
        if wanted is None:
            continue
        classes = [
            c
            for c in field.widget.attrs.get("class", "").split()
            if c not in OBSOLETE_CLASSES
            and c not in FAMILY_CLASSES
            and c != "is-invalid"
        ]
        classes.insert(0, wanted)
        if form.is_bound and form[name].errors:
            classes.append("is-invalid")
        field.widget.attrs["class"] = " ".join(classes)


@register.filter
def is_checkbox(field):
    return isinstance(field.field.widget, forms.CheckboxInput)


@register.filter
def is_choice_group(field):
    """
    单选按钮和多选复选框会为每个选项生成一个 input。
    """
    return isinstance(
        field.field.widget, (forms.RadioSelect, forms.CheckboxSelectMultiple)
    )


@register.inclusion_tag("helpdesk/include/form.html")
def bootstrap5_form(form):
    apply_classes(form)
    return {"form": form}
