# 文件上传校验模块。
#
# 文件上传等内容的校验器。

from django.utils.translation import gettext as _

from helpdesk import settings as helpdesk_settings

# TODO：是否可改用 Django 内置校验器？参见下方链接。
# https://docs.djangoproject.com/en/4.0/ref/validators/#fileextensionvalidator


def validate_file_extension(value):
    import os

    from django.core.exceptions import ValidationError

    ext = os.path.splitext(value.name)[1]  # 下标 0 对应路径和文件名部分。
    # TODO：可进一步检查实际文件类型，而不仅检查扩展名。

    if not helpdesk_settings.HELPDESK_VALIDATE_ATTACHMENT_TYPES:
        return

    # TODO：补充无扩展名文件的判断，是否应始终允许此类文件？
    if ext.lower() not in helpdesk_settings.HELPDESK_VALID_EXTENSIONS and not (
        ext.lower() == "" or ext.lower() == "."
    ):
        raise ValidationError(_("Unsupported file extension: ") + ext.lower())
