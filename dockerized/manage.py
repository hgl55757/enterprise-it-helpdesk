#!/usr/bin/env python
import os
import sys


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dockerized.config.local_settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError:
        # 上述导入也可能因其他原因失败；再次确认确实缺少 Django，避免在 Python 2 中掩盖其他异常。
        try:
            import django  # noqa
        except ImportError:
            raise ImportError(
                "Couldn't import Django. Are you sure it's installed and "
                "available on your PYTHONPATH environment variable? Did you "
                "forget to activate a virtual environment?"
            )
        raise
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
