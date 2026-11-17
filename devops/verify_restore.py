"""将指定备份恢复到临时库和临时媒体卷，验证后仅清理本次临时资源。"""

import argparse
import os
import subprocess
import uuid
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--user", default="helpdesk")
    args = parser.parse_args()
    for path in (args.dump, args.manifest):
        if not path.is_file():
            parser.error(f"Missing backup file: {path}")
    if not args.media.is_dir():
        parser.error("--media must be the matching media backup directory")
    root = Path(__file__).resolve().parents[1]
    suffix = uuid.uuid4().hex[:16]
    database = "helpdesk_restore_" + suffix
    volume = "enterprise-it-helpdesk-restore-" + suffix
    compose = [
        args.docker,
        "compose",
        "--env-file",
        str(root / ".env.compose"),
        "-f",
        str(root / "devops/compose.yaml"),
    ]
    postgres = compose + ["exec", "-T", "postgres"]
    created_db = created_volume = False

    def run(command, **kwargs):
        return subprocess.run(command, cwd=root, check=True, **kwargs)

    try:
        run(postgres + ["createdb", "-U", args.user, database])
        created_db = True
        run([args.docker, "volume", "create", volume], stdout=subprocess.DEVNULL)
        created_volume = True
        with args.dump.open("rb") as source:
            run(
                postgres
                + [
                    "pg_restore",
                    "--exit-on-error",
                    "--no-owner",
                    "-U",
                    args.user,
                    "--dbname",
                    database,
                ],
                stdin=source,
            )
        oneoff = compose + [
            "run",
            "--rm",
            "-e",
            "POSTGRES_DB=" + database,
            "-e",
            "ITSERVICE_SLA_AUTOMATION_ENABLED=0",
            "--volume",
            volume + ":/data/media",
            "--volume",
            str(args.media.resolve()) + ":/restore-media:ro",
            "--volume",
            str(args.manifest.resolve()) + ":/restore-manifest.json:ro",
            "app",
            "python",
        ]
        run(
            oneoff
            + ["devops/snapshot.py", "verify", "--manifest", "/restore-manifest.json"]
        )
        run(oneoff + ["devops/check_media.py", "--source", "/restore-media"])
        print(
            "Restore rehearsal passed: independent PostgreSQL database, model digests and media references verified; primary database untouched."
        )
    finally:
        # 名称仅由本进程生成，不接受外部传入的目标库/卷，也不操作主库。
        if created_db:
            run(postgres + ["dropdb", "-U", args.user, database])
        if created_volume:
            run([args.docker, "volume", "rm", volume], stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    main()
