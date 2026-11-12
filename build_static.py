"""
将已安装的前端资源复制到 Django 的 vendor 目录，适用于各操作系统。
在项目目录运行：.venv/Scripts/python.exe build_static.py
请先执行 corepack.cmd yarn install 安装前端依赖。
"""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "src" / "helpdesk" / "static" / "helpdesk" / "vendor"


def copy_contents(source, destination):
    # 仅合并生成的资源，不删除项目自带的 timeline3 文件。
    destination = destination.resolve()
    destination.relative_to(VENDOR.resolve())
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        target = destination / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def verify():
    pattern = re.compile(r"{%\s*static\s+['\"]helpdesk/vendor/([^'\"]+)['\"]")
    required = set()
    for template in (ROOT / "src" / "helpdesk" / "templates").rglob("*.html"):
        required.update(pattern.findall(template.read_text(encoding="utf-8")))
    missing = sorted(name for name in required if not (VENDOR / name).is_file())
    if missing:
        raise RuntimeError("Missing template assets:\n" + "\n".join(missing))
    print(f"OK: all {len(required)} vendor assets referenced by templates exist.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Verify assets without copying"
    )
    args = parser.parse_args()
    if args.check:
        verify()
        return

    dependencies = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))[
        "dependencies"
    ]
    modules = ROOT / "node_modules"
    missing = [name for name in dependencies if not (modules / name).is_dir()]
    if missing:
        raise RuntimeError(
            "Run corepack.cmd yarn install first. Missing: " + ", ".join(missing)
        )

    # 写入资源前，先准备并校验完整复制计划。
    plan = []
    for name in dependencies:
        source = modules / name
        destination = VENDOR / name
        if name.startswith("datatables"):
            for folder in ("js", "css", "images"):
                if (source / folder).is_dir():
                    plan.append((source / folder, VENDOR / "datatables" / folder))
        elif name == "jquery-ui":
            plan.extend(
                [
                    (source / "dist" / "themes" / "base", destination),
                    (source / "dist", destination),
                ]
            )
        elif (source / "dist").is_dir():
            plan.append((source / "dist", destination))
        elif (source / "css").is_dir():
            for folder in ("css", "js", "webfonts"):
                if (source / folder).is_dir():
                    plan.append((source / folder, destination / folder))
        else:
            raise RuntimeError("Unsupported asset layout: " + name)
    for source, destination in plan:
        if not source.is_dir():
            raise RuntimeError("Missing asset directory: " + str(source))
        destination.resolve().relative_to(VENDOR.resolve())
    for source, destination in plan:
        copy_contents(source, destination)
        print("Copied: " + str(destination.relative_to(ROOT)))
    verify()
    print("Static assets ready. Refresh the browser with Ctrl+F5.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        sys.exit(1)
