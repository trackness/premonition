import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import structlog

from app.logging import configure_logging
from app.settings import get_settings

logger = structlog.get_logger(__name__)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, sys.stderr)
    source_uri = f"{settings.database_path.resolve().as_uri()}?mode=ro"
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "snapshot.db"
        try:
            with (
                closing(sqlite3.connect(source_uri, uri=True)) as source,
                closing(sqlite3.connect(snapshot)) as target,
            ):
                source.execute("PRAGMA trusted_schema=OFF")
                target.execute("PRAGMA trusted_schema=OFF")
                source.backup(target)
                # A damaged database copies without an error.
                checked = target.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.Error:
            logger.exception("backup failed")
            raise SystemExit(1) from None
        if checked != [("ok",)]:
            logger.error("backup failed integrity check", result=checked)
            raise SystemExit(1)
        with snapshot.open("rb") as file:
            shutil.copyfileobj(file, sys.stdout.buffer)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
