"""SQLite access and versioned migrations. One connection per use; no shared cursors."""
import contextlib
import pathlib
import sqlite3
from datetime import datetime, timezone

MIGRATIONS = pathlib.Path(__file__).parent / "migrations"


def now():
    return datetime.now(timezone.utc).isoformat()


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = FULL")  # "saved" must survive a power cut
    db.execute("PRAGMA secure_delete = ON")  # deleted memories are overwritten in the file
    return db


def migrate(path):
    """Apply numbered scripts newer than the database. Safe to run on every start."""
    pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    try:
        current = db.execute("PRAGMA user_version").fetchone()[0]
        for script in sorted(MIGRATIONS.glob("*.sql")):
            version = int(script.name.split("_")[0])
            if version > current:
                db.executescript(f"BEGIN;\n{script.read_text('utf-8')}\nPRAGMA user_version = {version};\nCOMMIT;")
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


@contextlib.contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
