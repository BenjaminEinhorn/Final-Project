"""Encrypt uploads that were stored before at-rest encryption existed.

Usage (from the repo root, with the same environment the app runs with):

    uv run python scripts/encrypt_existing_files.py --dry-run   # report only
    uv run python scripts/encrypt_existing_files.py             # encrypt + back up

Idempotent: files that are already encrypted are skipped, so it is safe to re-run.
By default every original is copied to data/backup_plaintext_<timestamp>/ before it is
replaced. That backup is PLAINTEXT — check a few downloads in the app, then delete it.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, encryption  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="count files, change nothing")
    parser.add_argument("--no-backup", action="store_true", help="skip the plaintext backup copy")
    args = parser.parse_args()

    source = "VR_MASTER_KEY" if os.getenv("VR_MASTER_KEY") else f"{config.DATA_DIR / 'master_key'} (dev fallback)"
    print(f"Master key source: {source}")
    users_dir = config.DATA_DIR / "users"
    backup = None if (args.no_backup or args.dry_run) else encryption.default_backup_dir()
    stats = encryption.migrate_plaintext_files(users_dir, backup_dir=backup, dry_run=args.dry_run)

    verb = "would encrypt" if args.dry_run else "encrypted"
    print(f"Users scanned: {stats['users']} | {verb}: {stats['encrypted']} | "
          f"already encrypted: {stats['already_encrypted']}")
    if backup is not None and stats["encrypted"]:
        print(f"Plaintext backup: {backup}  <- delete it once downloads are verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
