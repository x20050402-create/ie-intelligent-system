"""Command-line entry points for scheduled backup, RECYCLE_PURGE and recovery."""

import argparse
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import backup_storage_dir, database_url, file_storage_dir
from app.modules.backup.service import create_backup, restore_backup
from app.modules.files.service import purge_expired_files
from app.modules.files.storage import gc_orphan_blobs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup", help="Back up the configured PostgreSQL database and file storage")
    commands.add_parser("purge", help="Purge expired recycle entries and collect orphan blobs")
    restore = commands.add_parser("restore", help="Restore a ready batch to an offline target database")
    restore.add_argument("batch_id")
    restore.add_argument("--target-db", required=True, help="Target database on the configured PostgreSQL server")
    restore.add_argument("--target-dir", required=True, type=Path, help="New or empty target file storage directory")
    args = parser.parse_args()

    url = database_url()
    if args.command == "restore":
        if args.target_db == url.database:
            parser.error("Restore requires a different target database")
        source_dir, target_dir = file_storage_dir(), args.target_dir.resolve()
        if target_dir.is_relative_to(source_dir) or source_dir.is_relative_to(target_dir):
            parser.error("Restore requires separate source and target storage directories")
        url = url.set(database=args.target_db)
    engine = create_engine(url, hide_parameters=True, pool_pre_ping=True)
    try:
        if args.command == "backup":
            print(create_backup(engine, file_storage_dir(), backup_storage_dir()))
        elif args.command == "restore":
            count = restore_backup(engine, args.target_dir, backup_storage_dir(), args.batch_id)
            print(f"Restored {args.batch_id}: {count} verified file versions")
        else:
            with Session(engine) as session:
                purged = purge_expired_files(session)
                orphans = gc_orphan_blobs(session)
            print(f"RECYCLE_PURGE: {purged} expired files, {orphans} orphan blobs")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
