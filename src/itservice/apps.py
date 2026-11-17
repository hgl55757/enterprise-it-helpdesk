from django.apps import AppConfig


class ITServiceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "itservice"
    verbose_name = "企业资料与设备"

    def ready(self):
        from . import signals  # noqa: F401
