import sys

"""复制并逐文件核对演练附件，不修改原媒体目录。"""

import argparse
import hashlib
import os
import shutil
from pathlib import Path

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "demodesk.config.runtime_settings")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
django.setup()
from django.conf import settings

from helpdesk.models import FollowUpAttachment

parser = argparse.ArgumentParser(
    description="复制并校验媒体备份，默认保留原迁移演练用法。"
)
parser.add_argument("--source", type=Path, default=Path("/app/demodesk/media"))
args = parser.parse_args()
source = args.source
target = Path(settings.MEDIA_ROOT)
assert target == Path("/data/media")
shutil.copytree(source, target, dirs_exist_ok=True)
count = 0
for path in source.rglob("*"):
    if path.is_file():
        copied = target / path.relative_to(source)
        assert (
            hashlib.sha256(path.read_bytes()).digest()
            == hashlib.sha256(copied.read_bytes()).digest()
        )
        count += 1
for attachment in FollowUpAttachment.objects.all():
    assert attachment.file.storage.exists(attachment.file.name), (
        "Missing attachment file"
    )
print(f"Copied and verified {count} media files; all attachment references exist.")
