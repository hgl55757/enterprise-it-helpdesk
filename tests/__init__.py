# 导入目录中所有 test_*.py，供 Django 1.5 及更早版本自动发现测试。
# http://stackoverflow.com/a/15780326/1382740

import unittest


def suite():
    return unittest.TestLoader().discover("helpdesk.tests", pattern="test_*.py")
