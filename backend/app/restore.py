import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import structlog

from app.logging import configure_logging
from app.settings import get_settings

SQLITE_HEADER = b"SQLite format 3\x00"

logger = structlog.get_logger(__name__)


def reject(reason: str) -> SystemExit:
    logger.error("snapshot rejected", reason=reason)
    return SystemExit(1)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, sys.stderr)
    target = settings.database_path
    # SQLite would replay a leftover log or journal of the old database into the new one.
    for suffix in ("", "-wal", "-journal"):
        if (existing := Path(f"{target}{suffix}")).exists():
            logger.error(
                "refusing to restore over an existing database", path=str(existing)
            )
            raise SystemExit(1)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            shutil.copyfileobj(sys.stdin.buffer, tmp)
            tmp.flush()
            with staged.open("rb") as file:
                if file.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
                    raise reject("missing SQLite header")
            try:
                with closing(sqlite3.connect(staged)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    # A damaged snapshot opens without an error.
                    checked = db.execute("PRAGMA integrity_check").fetchall()
                    (page_count,) = db.execute("PRAGMA page_count").fetchone()
                    (page_size,) = db.execute("PRAGMA page_size").fetchone()
            except sqlite3.DatabaseError as error:
                raise reject(str(error)) from None
            if checked != [("ok",)]:
                raise reject(f"integrity check failed: {checked}")
            # SQLite zero-fills a short last page, which the integrity check accepts.
            if staged.stat().st_size < page_count * page_size:
                raise reject("truncated")
            staged.rename(target)
            logger.info("database restored", path=str(target))
        finally:
            staged.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
