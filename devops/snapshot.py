"""开发迁移演练：从备份导出，保留业务PK，以自然键恢复权限并核对摘要。"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("export", "verify"))
parser.add_argument("--sqlite")
parser.add_argument("--manifest", required=True)
parser.add_argument("--output")
args = parser.parse_args()
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "demodesk.config.settings")
import django

django.setup()
from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management import call_command

if args.sqlite:
    settings.DATABASES["default"]["NAME"] = args.sqlite


def manifest():
    result = {}
    for model in apps.get_models():
        label = model._meta.label_lower
        if label in ("contenttypes.contenttype", "auth.permission", "sessions.session"):
            continue
        rows = model._base_manager.order_by("pk")
        text = serializers.serialize(
            "json", rows, use_natural_foreign_keys=True, sort_keys=True
        )
        result[label] = {
            "count": rows.count(),
            "sha256": hashlib.sha256(text.encode("utf8")).hexdigest(),
        }
    return result


if args.mode == "export":
    if not args.output:
        parser.error("export requires --output")
    call_command(
        "dumpdata",
        exclude=("contenttypes", "sessions"),
        use_natural_foreign_keys=True,
        use_natural_primary_keys=False,
        use_base_manager=True,
        output=args.output,
        verbosity=0,
    )
    path = Path(args.output)
    data = json.loads(path.read_text(encoding="utf8"))
    for item in data:
        # 默认权限的内部ID会因数据库初始化顺序改变，按自然键定位；业务PK保留。
        if item["model"] == "auth.permission":
            item.pop("pk", None)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    Path(args.manifest).write_text(json.dumps(manifest(), indent=2), encoding="utf8")
    print(
        "Snapshot exported; sensitive data is not printed. Keep export outside Git/image."
    )
else:
    expected = json.loads(Path(args.manifest).read_text(encoding="utf8"))
    actual = manifest()
    mismatch = [key for key in expected if actual.get(key) != expected[key]]
    if mismatch:
        print("Snapshot mismatches:", mismatch)
        raise SystemExit(1)
    print(
        json.dumps(
            {
                "verified_models": len(actual),
                "counts": {key: value["count"] for key, value in actual.items()},
            },
            ensure_ascii=False,
        )
    )
