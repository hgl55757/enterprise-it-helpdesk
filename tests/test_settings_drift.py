"""
静态检查源码、两份示例配置及文档中的设置名称是否一致。HELPDESK_PUBLIC_ENABLED 曾存在于配置和文档却从未被代码读取，参见 #1416。检查是防止配置废弃的警报而非完整证明，注释提到名称也算使用。仅源码仓库布局可用，安装发行包测试时跳过。
"""

import ast
import re
import unittest
from pathlib import Path

from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE = REPO_ROOT / "src" / "helpdesk"
EXAMPLE_CONFIGS = (
    REPO_ROOT / "dockerized" / "config" / "settings.py",
    REPO_ROOT / "demodesk" / "config" / "settings.py",
)
DOCKERIZED_CONFIG = EXAMPLE_CONFIGS[0]
DOCKERIZED_DOCS = REPO_ROOT / "docs" / "dockerized.rst"

HELPDESK_SETTING = re.compile(r"^(HELPDESK|QUEUE)_")

requires_checkout = unittest.skipUnless(
    PACKAGE.is_dir() and all(p.is_file() for p in EXAMPLE_CONFIGS),
    "needs the repository layout, not an installed distribution",
)


def _assigned_settings(path):
    """
    提取配置文件在模块级赋值的 HELPDESK_ 或 QUEUE_ 名称。
    """
    tree = ast.parse(path.read_text())
    return {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and HELPDESK_SETTING.match(target.id)
    }


def _default_user_settings_keys(path):
    """
    提取配置文件 HELPDESK_DEFAULT_SETTINGS 字典中的键。
    """
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "HELPDESK_DEFAULT_SETTINGS"
            for t in node.targets
        ):
            return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
    return set()


def _environment_variables_read(path):
    """
    提取配置文件从 os.environ 读取的名称。
    """
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        # os.environ.get("NAME", default)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "environ"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            names.add(node.args[0].value)
        # os.environ["NAME"]
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "environ"
            and isinstance(node.slice, ast.Constant)
        ):
            names.add(node.slice.value)
    return names


def _package_sources():
    for pattern in ("*.py", "*.html"):
        yield from PACKAGE.rglob(pattern)


class SettingsDriftTests(SimpleTestCase):
    """
    各配置层对于可用设置名称应保持一致。
    """

    @requires_checkout
    def test_example_configurations_only_set_settings_that_are_read(self):
        """
        示例配置设置的名称必须确实被包读取；HELPDESK_PUBLIC_ENABLED 曾未通过此检查。
        """
        package_text = "\n".join(
            p.read_text(errors="replace") for p in _package_sources()
        )

        orphans = {}
        for config in EXAMPLE_CONFIGS:
            for name in _assigned_settings(config):
                if not re.search(rf"\b{re.escape(name)}\b", package_text):
                    orphans.setdefault(name, []).append(
                        config.relative_to(REPO_ROOT).as_posix()
                    )

        self.assertEqual(
            orphans,
            {},
            "these settings are assigned by an example configuration but no code "
            "in src/helpdesk reads them, so setting them does nothing",
        )

    @requires_checkout
    def test_documented_dockerized_variables_are_read_by_the_image(self):
        """
        独立部署文档承诺的每个环境变量必须由配置读取。HELPDESK_KANBAN_ENABLED 曾仅写在功能开关表中，配置却未读取环境变量。
        """
        documented = set(
            re.findall(r"^   ``(\w+)``,", DOCKERIZED_DOCS.read_text(), re.MULTILINE)
        )
        self.assertTrue(documented, "no variables found in the dockerized tables")

        # 必须检查实际从环境读取，而非仅搜索文本；配置中硬编码同名字符串仍可能忽略 docker.env。
        from_environment = _environment_variables_read(DOCKERIZED_CONFIG)
        unread = sorted(documented - from_environment)

        self.assertEqual(
            unread,
            [],
            "docs/dockerized.rst documents these environment variables but "
            "dockerized/config/settings.py never reads them",
        )

    @requires_checkout
    def test_default_user_settings_keys_are_user_settings_fields(self):
        """
        HELPDESK_DEFAULT_SETTINGS 仅允许 UserSettings 已有键；DEFAULT_USER_SETTINGS.update() 会静默吸收未知键，造成配置不生效。
        """
        from helpdesk.models import UserSettings

        fields = {f.name for f in UserSettings._meta.get_fields()}

        unknown = {}
        for config in EXAMPLE_CONFIGS:
            for key in _default_user_settings_keys(config) - fields:
                unknown.setdefault(key, []).append(
                    config.relative_to(REPO_ROOT).as_posix()
                )

        self.assertEqual(
            unknown,
            {},
            "these HELPDESK_DEFAULT_SETTINGS keys are not fields on the "
            "UserSettings model, so nothing ever reads them",
        )
