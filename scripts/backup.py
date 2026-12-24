"""Back up and restore SentinelML state: the PostgreSQL database and the artifact store.

    python scripts/backup.py backup                       # -> backups/sentinel-<UTC>/
    python scripts/backup.py restore backups/sentinel-<UTC> --target-db sentinel_restore_check
    python scripts/backup.py restore backups/sentinel-<UTC> --confirm-overwrite sentinel

pg_dump / pg_restore run inside the compose "db" container, so no PostgreSQL client is needed
on the host. A backup directory holds:
  db.dump         pg_dump custom format (all tables, sequences, alembic version)
  artifacts.tar   model / pipeline artifacts (host data/artifacts, or the compose volume)
  backup.json     what was captured, row counts per table, sha256 of both files

Restoring into a *new* database (--target-db) never touches existing data and is the way to
check a backup. Overwriting an existing database needs --confirm-overwrite <its name>; the
API and worker should be stopped first. Row counts are read right after the dump, so take a
backup while no replay is writing, or the restore check will report the difference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "infra" / "docker-compose.yml")]
DB_USER = os.environ.get("POSTGRES_USER", "sentinel")
DB_NAME = os.environ.get("POSTGRES_DB", "sentinel")


def _run(args: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(args, check=True, **kw)  # type: ignore[call-overload,no-any-return]


def _psql(db: str, sql: str) -> str:
    out = _run(
        [*COMPOSE, "exec", "-T", "db", "psql", "-U", DB_USER, "-d", db, "-At", "-c", sql], capture_output=True
    )
    return out.stdout.decode().strip()


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(db: str) -> dict[str, int]:
    tables = _psql(db, "select tablename from pg_tables where schemaname='public' order by 1").splitlines()
    return {t: int(_psql(db, f'select count(*) from "{t}"')) for t in tables if t}


def backup(args: argparse.Namespace) -> int:
    out = args.out / f"sentinel-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    out.mkdir(parents=True)
    dump = out / "db.dump"
    with dump.open("wb") as f:
        _run(
            [*COMPOSE, "exec", "-T", "db", "pg_dump", "-U", DB_USER, "-d", DB_NAME, "-Fc", "--no-owner"],
            stdout=f,
        )
    tar = out / "artifacts.tar"
    if args.artifacts_from == "compose":
        data = _run(
            [*COMPOSE, "exec", "-T", "api", "tar", "-C", "/data", "-cf", "-", "artifacts"],
            capture_output=True,
        )
        tar.write_bytes(data.stdout)
    else:
        src = args.artifacts_dir
        with tarfile.open(tar, "w") as t:
            if src.exists():
                t.add(src, arcname="artifacts")
    with tarfile.open(tar) as t:
        n_art = sum(1 for m in t.getmembers() if m.isfile())
    meta = {
        "created_at": datetime.now(UTC).isoformat(),
        "database": DB_NAME,
        "artifacts_from": args.artifacts_from,
        "artifact_files": n_art,
        "row_counts": _counts(DB_NAME),
        "alembic_version": _psql(DB_NAME, "select version_num from alembic_version"),
        "sha256": {"db.dump": _sha(dump), "artifacts.tar": _sha(tar)},
    }
    (out / "backup.json").write_text(json.dumps(meta, indent=2))
    print(f"backup written: {out}")
    print(
        f"  tables {len(meta['row_counts'])}, rows {sum(meta['row_counts'].values())}, artifact files {n_art}"
    )
    return 0


def restore(args: argparse.Namespace) -> int:
    src: Path = args.backup
    meta = json.loads((src / "backup.json").read_text())
    for name, digest in meta["sha256"].items():
        if _sha(src / name) != digest:
            print(f"refusing: {name} does not match the checksum recorded in backup.json", file=sys.stderr)
            return 1
    if args.target_db:
        target = args.target_db
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", target):
            print("refusing: --target-db must be a lower-case identifier", file=sys.stderr)
            return 1
        exists = _psql("postgres", f"select 1 from pg_database where datname='{target}'")
        if exists:
            print(
                f"refusing: database {target!r} exists; --target-db must name a new database", file=sys.stderr
            )
            return 1
        _psql("postgres", f'create database "{target}"')
    elif args.confirm_overwrite:
        target = args.confirm_overwrite
        if target != DB_NAME:
            print(
                f"refusing: --confirm-overwrite must repeat the database name ({DB_NAME!r})", file=sys.stderr
            )
            return 1
    else:
        print("choose --target-db NEW_DB (safe check) or --confirm-overwrite <db name>", file=sys.stderr)
        return 2
    with (src / "db.dump").open("rb") as f:
        _run(
            [
                *COMPOSE,
                "exec",
                "-T",
                "db",
                "pg_restore",
                "-U",
                DB_USER,
                "-d",
                target,
                "--no-owner",
                "--clean",
                "--if-exists",
                "--exit-on-error",
            ],
            stdin=f,
        )
    got = _counts(target)
    diff = {t: (n, got.get(t)) for t, n in meta["row_counts"].items() if got.get(t) != n}
    if diff:
        print(f"MISMATCH after restore (table: backup, restored): {diff}", file=sys.stderr)
        return 1
    print(
        f"restored into {target!r}: {len(got)} tables, {sum(got.values())} rows; row counts match backup.json"
    )
    if args.artifacts_dir and not args.target_db:
        with tarfile.open(src / "artifacts.tar") as t:
            t.extractall(args.artifacts_dir.parent, filter="data")
        print(f"artifacts extracted to {args.artifacts_dir}")
    elif args.target_db:
        with tarfile.open(src / "artifacts.tar") as t:
            print(
                f"artifacts.tar readable: {sum(1 for m in t.getmembers() if m.isfile())} files (not extracted for --target-db)"
            )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--out", type=Path, default=ROOT / "backups")
    b.add_argument("--artifacts-from", choices=["host", "compose"], default="host")
    b.add_argument("--artifacts-dir", type=Path, default=ROOT / "data" / "artifacts")
    r = sub.add_parser("restore")
    r.add_argument("backup", type=Path)
    g = r.add_mutually_exclusive_group()
    g.add_argument(
        "--target-db", help="restore into this NEW database (verification; nothing is overwritten)"
    )
    g.add_argument(
        "--confirm-overwrite", metavar="DB_NAME", help="overwrite the live database; repeat its name"
    )
    r.add_argument("--artifacts-dir", type=Path, default=ROOT / "data" / "artifacts")
    a = ap.parse_args()
    return backup(a) if a.cmd == "backup" else restore(a)


if __name__ == "__main__":
    sys.exit(main())
